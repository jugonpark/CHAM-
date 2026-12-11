"""Offline regression evidence for the live-model contract failures (synthetic DBs only)."""
import json
import sqlite3
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import ValidationError

from cham.agent_decider import AgentDecision, AgentOrchestrator, ScriptedFakeModelProvider
from cham.llm_adapters import DeterministicFallbackProvider, OllamaLocalProvider
from cham.memory_mcp_core import ChamMemoryMcpCore
from cham.models import ChamError, Principal
from cham.phase2_schedule_agent import ChamSupervisorAgent, parse_korean_scenario_b

NOW = datetime(2026, 12, 11, 11, 45, tzinfo=UTC)
USER = Principal(user_id='synthetic-contract-user')
SCENARIO = '내일 오후 3시에 민수랑 도서관에서 만나기로 했어. 빌린 책도 돌려줘야 해.'


def _business_counts(core):
    result = {}
    for db, tables in [(core.db_path, ('memories', 'context_events', 'memory_history', 'request_results', 'inapp_notices')),
                       (core.ext_db_path, ('memory_event_links', 'memory_deferrals', 'ext_request_results'))]:
        with sqlite3.connect(db) as con:
            result.update({name: con.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0] for name in tables})
    return result


@pytest.fixture
def core(tmp_path):
    return ChamMemoryMcpCore(db_path=tmp_path / 'synthetic.sqlite3', clock=lambda: NOW)


def test_local_provider_requests_bounded_canonical_json_instead_of_unbounded_json_mode():
    def local_model_stub(request):
        body = json.loads(request.content)
        schema = body['format']
        assert isinstance(schema, dict)
        assert schema['additionalProperties'] is False
        assert schema['required'] == ['kind']
        assert 'call_tool' in schema['properties']['kind']['enum']
        assert body['options'] == {'temperature': 0, 'num_predict': 256}
        return httpx.Response(200, json={'message': {'content': '{"kind":"wait","message":"조회 완료"}'}})
    raw = OllamaLocalProvider(transport=httpx.MockTransport(local_model_stub)).decide({}, ['get_pending_memories'])
    assert AgentDecision.model_validate(raw).kind == 'wait'


def test_real_adapter_contract_reaches_internal_read_dispatch_without_business_writes(core, monkeypatch):
    calls = []
    original = core.get_pending_memories

    def read(principal):
        calls.append(principal.user_id)
        return original(principal)

    monkeypatch.setattr(core, 'get_pending_memories', read)
    responses = iter([
        {'kind': 'call_tool', 'tool_name': 'get_pending_memories', 'tool_args': {}},
        {'kind': 'wait', 'message': '저장하기 전에 확인해 주세요.'},
    ])

    def local_model_stub(request):
        body = json.loads(request.content)
        assert body['model'] == 'qwen2.5:3b'
        system = body['messages'][0]['content']
        assert '"kind":"call_tool"' in system
        assert '"tool_args"' in system and '"decision"' not in system
        assert 'propose_save' not in system
        allowed = json.loads(body['messages'][1]['content'])['allowed_tools']
        assert 'get_pending_memories' in allowed
        assert 'create_memory' not in allowed and 'propose_memory' not in allowed
        return httpx.Response(200, json={'message': {'content': json.dumps(next(responses))}})

    provider = OllamaLocalProvider(model='qwen2.5:3b', transport=httpx.MockTransport(local_model_stub))
    agent = ChamSupervisorAgent(core=core, provider=provider)
    before = _business_counts(core)
    turn = agent.analyze_turn(USER, SCENARIO)
    assert calls == [USER.user_id]
    assert turn['provider_mode'] == 'local_ollama'
    assert turn['llm_note'] == '저장하기 전에 확인해 주세요.'
    assert turn['schedule_draft']['start_time'] == '15:00'
    assert _business_counts(core) == before
    assert all(value == 0 for value in before.values())
    traces = core.list_traces(USER)
    assert any(step['tool'] == 'get_pending_memories' for step in traces[0]['steps'])
    with pytest.raises(ChamError, match='confirmation_required'):
        agent.confirm_unified_turn(USER, proposal=turn['proposal_payload'],
                                  confirmation_token='forged', request_id='unapproved')
    assert _business_counts(core) == before


@pytest.mark.parametrize('raw,kind,args', [
    ({'decision': 'call_tool', 'tool_name': 'get_pending_memories', 'arguments': {}}, 'call_tool', {}),
    ({'decision': 'respond', 'message': '확인했습니다.'}, 'wait', {}),
    ({'kind': 'call_tool', 'tool_name': 'get_pending_memories', 'tool_args': {}}, 'call_tool', {}),
])
def test_shared_boundary_accepts_only_known_legacy_read_response_shapes(raw, kind, args):
    decision = AgentDecision.model_validate(raw)
    assert decision.kind == kind and decision.tool_args == args


@pytest.mark.parametrize('raw', [
    {'kind': 'wait', 'decision': 'respond'},
    {'decision': 'call_tool', 'tool_name': 'get_pending_memories', 'arguments': {}, 'tool_args': {}},
    {'decision': 'call_tool', 'tool_name': 'get_pending_memories', 'arguments': {}, 'user_id': 'victim'},
    {'decision': 'call_tool', 'tool_name': 'get_pending_memories', 'arguments': 'not-a-dict'},
    {'decision': 'propose_save', 'action': 'untrusted', 'person_id': 'victim'},
    {'kind': 'wait', 'message': ''},
])
def test_boundary_still_rejects_mixed_unknown_and_malformed_fields(raw):
    with pytest.raises(ValidationError):
        AgentDecision.model_validate(raw)


@pytest.mark.parametrize('text', ['기다리는 메모를 조회해 주세요.', '민수를 만나면 책 돌려주지 않아도 돼', '그 사람 만나면 책 돌려줘야지'])
def test_read_or_ambiguous_korean_input_does_not_invent_a_draft(text):
    parsed = parse_korean_scenario_b(text, NOW)
    assert parsed['schedule_draft'] is None and parsed['new_memory_draft'] is None


def test_single_grounded_memory_uses_public_extractor_api():
    parsed = parse_korean_scenario_b('민수 만나면 책 돌려줘야지', NOW)
    assert parsed['schedule_draft'] is None
    assert parsed['new_memory_draft']['person_id'] == '민수'
    assert parsed['new_memory_draft']['deadline'] is None
    assert '책' in parsed['new_memory_draft']['action']
    assert parsed['person_id'] == '민수'


@pytest.mark.parametrize('legacy', [False, True])
def test_canonical_and_legacy_read_loop_use_same_allowlist(core, legacy):
    reads = [
        {'decision': 'call_tool', 'tool_name': 'get_pending_memories', 'arguments': {}},
        {'decision': 'respond', 'message': '조회 완료'},
    ] if legacy else [
        {'kind': 'call_tool', 'tool_name': 'get_pending_memories', 'tool_args': {}},
        {'kind': 'wait', 'message': '조회 완료'},
    ]
    agent = ChamSupervisorAgent(core=core, provider=ScriptedFakeModelProvider(reads))
    result = agent.analyze_turn(USER, '기다리는 메모를 조회해 주세요.')
    assert result['llm_note'] == '조회 완료'
    assert all(value == 0 for value in _business_counts(core).values())


@pytest.mark.parametrize('name', ['create_memory', 'commit_confirmed_memory', 'drop_database', 'propose_memory'])
@pytest.mark.parametrize('legacy', [False, True])
def test_supervisor_never_executes_model_selected_write_or_unknown_tool(core, name, legacy, monkeypatch):
    raw = {'decision': 'call_tool', 'tool_name': name, 'arguments': {}} if legacy else {'kind': 'call_tool', 'tool_name': name, 'tool_args': {}}
    agent = ChamSupervisorAgent(core=core, provider=ScriptedFakeModelProvider([raw]))
    def forbidden(*args):
        pytest.fail('forbidden model tool was dispatched')
    monkeypatch.setattr(agent, '_exec_read_tool', forbidden)
    with pytest.raises(ChamError, match='write_tool_forbidden_for_model'):
        agent.analyze_turn(USER, SCENARIO)
    assert all(value == 0 for value in _business_counts(core).values())


def test_invalid_model_decision_is_a_domain_error_and_never_dispatched(core, monkeypatch):
    agent = ChamSupervisorAgent(core=core, provider=ScriptedFakeModelProvider([{'kind': 'call_tool', 'user_id': 'victim'}]))
    def forbidden(*args):
        pytest.fail('invalid model output was dispatched')
    monkeypatch.setattr(agent, '_exec_read_tool', forbidden)
    with pytest.raises(ChamError, match='invalid_model_decision'):
        agent.analyze_turn(USER, SCENARIO)
    assert all(value == 0 for value in _business_counts(core).values())


def test_rule_mode_remains_explicit_and_does_not_call_model(core, monkeypatch):
    provider = DeterministicFallbackProvider()
    def forbidden(*args):
        pytest.fail('rule mode unexpectedly called a model')
    monkeypatch.setattr(provider, 'decide', forbidden)
    agent = ChamSupervisorAgent(core=core, provider=provider)
    turn = agent.analyze_turn(USER, '기다리는 메모를 조회해 주세요.')
    assert turn['provider_mode'] == 'deterministic_fallback' and turn['llm_note'] is None
    assert turn['schedule_draft'] is None and turn['new_memory_draft'] is None
    assert all(value == 0 for value in _business_counts(core).values())


def test_legacy_write_attempt_is_blocked_by_original_orchestrator():
    class NoCalls:
        def call_tool_raw(self, *args):
            pytest.fail('write was sent to MCP')
    provider = ScriptedFakeModelProvider([{'decision': 'call_tool', 'tool_name': 'commit_confirmed_memory', 'arguments': {}}])
    result = AgentOrchestrator(NoCalls(), provider).run('합성 입력')
    assert result.error_code == 'write_tool_forbidden_for_model'
