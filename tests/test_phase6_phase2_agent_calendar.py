"""Phase 2 TDD tests: Scenario B (NL schedule+memory, conflict detection, unified confirmation),
External Calendar MCP graceful degradation, and automatic LLM provider resolution.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time as dt_time

import httpx
import pytest

from cham.llm_adapters import (
    DeterministicFallbackProvider,
    NvidiaNimProvider,
    OllamaLocalProvider,
    resolve_llm_provider,
)
from cham.mcp_stdio import HostConfirmationAuthority
from cham.memory_mcp_core import ChamMemoryMcpCore, _canonical_hash
from cham.models import Principal, ScheduleInput
from cham.phase2_schedule_agent import (
    ChamSupervisorAgent,
    ExternalCalendarEvent,
    ExternalCalendarMcpClient,
    detect_schedule_conflicts,
)


def test_resolve_llm_provider_priority(monkeypatch):
    # 1. NVIDIA_API_KEY takes top priority
    monkeypatch.setenv('NVIDIA_API_KEY', 'nvapi-test-priority')
    p1 = resolve_llm_provider()
    assert isinstance(p1, NvidiaNimProvider)
    assert p1.provider_mode == 'nvidia_nim'

    # 2. Without NVIDIA_API_KEY, reachable local Ollama is selected
    monkeypatch.delenv('NVIDIA_API_KEY', raising=False)

    def _mock_tags_ok(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/api/tags':
            return httpx.Response(200, json={'models': [{'name': 'qwen2.5:3b'}]})
        return httpx.Response(404)

    p2 = resolve_llm_provider(ollama_transport=httpx.MockTransport(_mock_tags_ok))
    assert isinstance(p2, OllamaLocalProvider)
    assert p2.model == 'qwen2.5:3b'

    # 3. Without NVIDIA_API_KEY or reachable Ollama, falls back explicitly
    def _mock_tags_down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError('connection refused')

    p3 = resolve_llm_provider(ollama_transport=httpx.MockTransport(_mock_tags_down))
    assert isinstance(p3, DeterministicFallbackProvider)
    assert p3.provider_mode == 'deterministic_fallback'


def test_deterministic_schedule_conflict_detection(tmp_path):
    db_path = tmp_path / 'cham_p2_conflict.sqlite3'
    now = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)  # Fri 2026-12-11 10:00 KST
    core = ChamMemoryMcpCore(db_path=db_path, clock=lambda: now)
    user = Principal(user_id='user-a')

    # Existing schedule: next Friday 2026-12-18 19:30 KST
    core.schedule_service.create_schedule(
        user,
        ScheduleInput(
            title='동아리 모임',
            scheduled_date=date(2026, 12, 18),
            start_time=dt_time(19, 30),
            people=[],
        ),
        'req-existing-1',
    )

    # Proposed schedule: 2026-12-18 19:00 KST (overlaps 19:30 within default 60m window)
    conflicts = detect_schedule_conflicts(
        core=core,
        principal=user,
        scheduled_date=date(2026, 12, 18),
        start_time=dt_time(19, 0),
        external_events=[
            ExternalCalendarEvent(
                external_id='gcal-1',
                title='외부 팀 콜',
                scheduled_date=date(2026, 12, 18),
                start_time=dt_time(19, 15),
                people=[],
            )
        ],
    )
    assert len(conflicts) == 2
    titles = {c['title'] for c in conflicts}
    assert titles == {'동아리 모임', '외부 팀 콜'}


def test_scenario_b_unified_proposal_conflict_existing_memory_and_commit(tmp_path):
    db_path = tmp_path / 'cham_p2_scenario_b.sqlite3'
    # Base time: Friday 2026-12-11 10:00 KST -> "다음 주 금요일" = 2026-12-18
    now = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)
    clock = lambda: now
    authority = HostConfirmationAuthority('phase2-test-secret-key')
    core = ChamMemoryMcpCore(db_path=db_path, clock=clock, confirmation_authority=authority)
    user = Principal(user_id='user-a')

    # Pre-existing memory for 민지: 우산 돌려주기
    save_payload = core.canonical_create_payload(
        action='우산 돌려주기', person_id='민지', prep_items=['우산'], deadline=None
    )
    existing_mem = core.create_memory(
        user,
        action='우산 돌려주기',
        person_id='민지',
        prep_items=['우산'],
        request_id='req-pre-mem',
        confirmation_token=authority.issue_save_token('user-a', _canonical_hash(save_payload)),
    )

    # Pre-existing conflicting schedule on 2026-12-18 19:00 KST
    core.schedule_service.create_schedule(
        user,
        ScheduleInput(
            title='기존 저녁 약속',
            scheduled_date=date(2026, 12, 18),
            start_time=dt_time(19, 0),
            people=[],
        ),
        'req-pre-sched',
    )

    # Unavailable external calendar MCP must degrade gracefully (not crash!)
    ext_cal = ExternalCalendarMcpClient(command=['nonexistent-mcp-binary-xyz'])
    agent = ChamSupervisorAgent(
        core=core,
        provider=DeterministicFallbackProvider(),
        external_calendar=ext_cal,
    )

    utterance = '다음 주 금요일 저녁 7시에 민지랑 강남에서 밥 먹기로 했어. 빌린 책도 돌려줘야 해.'
    turn = agent.analyze_turn(user, utterance)

    # Nothing written before explicit user confirmation!
    assert len(core.memory_service.list_memories(user, status='pending')) == 1
    assert turn['schedule_draft'] is not None
    assert turn['schedule_draft']['scheduled_date'] == '2026-12-18'
    assert turn['schedule_draft']['start_time'] == '19:00'
    assert turn['schedule_draft']['people'] == ['민지']
    assert turn['schedule_draft']['place'] == '강남'

    # Deterministic conflict detected + existing memory discovered + new memory drafted
    assert len(turn['conflicts']) == 1
    assert turn['conflicts'][0]['title'] == '기존 저녁 약속'
    assert turn['new_memory_draft']['action'] == '빌린 책 돌려주기'
    assert turn['new_memory_draft']['person_id'] == '민지'
    assert any(m['id'] == existing_mem['memory_id'] for m in turn['existing_related_memories'])
    assert turn['external_calendar_status'] == 'external_mcp_unavailable'
    assert turn['confirmation_token']

    # Unconfirmed / forged token commit must fail with 0 writes
    with pytest.raises(Exception) as exc:
        agent.confirm_unified_turn(
            user,
            proposal=turn['proposal_payload'],
            confirmation_token='forged-token',
            request_id='req-bad-confirm',
        )
    assert getattr(exc.value, 'code', None) == 'confirmation_required'

    # Confirmed commit creates schedule + new memory + links both new and existing memories
    committed = agent.confirm_unified_turn(
        user,
        proposal=turn['proposal_payload'],
        confirmation_token=turn['confirmation_token'],
        request_id='req-confirm-b-1',
    )
    assert committed['schedule_id']
    assert committed['new_memory_id']
    assert len(committed['linked_memory_ids']) == 2
    assert existing_mem['memory_id'] in committed['linked_memory_ids']

    # PII-free trace recorded
    traces = core.list_traces(user)
    assert len(traces) >= 1
    assert '민지' not in json.dumps(traces[0], ensure_ascii=False)


def test_agent_web_http_endpoints_and_developer_traces(tmp_path):
    import asyncio
    from cham.agent_web import create_cham_agent_app

    db_path = tmp_path / 'cham_web_agent.sqlite3'
    now = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)
    app = create_cham_agent_app(
        db_path=db_path,
        clock=lambda: now,
        provider=DeterministicFallbackProvider(),
    )

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
            home = await client.get('/')
            assert home.status_code == 200
            assert 'CHAM Agent' in home.text

            turn_resp = await client.post(
                '/api/agent/turn',
                json={'utterance': '다음 주 금요일 저녁 7시에 민지랑 강남에서 밥 먹기로 했어. 빌린 책도 돌려줘야 해.'},
            )
            assert turn_resp.status_code == 200
            turn = turn_resp.json()
            assert turn['schedule_draft']['scheduled_date'] == '2026-12-18'

            # Forged confirmation token rejected with 403
            bad_confirm = await client.post(
                '/api/agent/confirm',
                json={
                    'proposal': turn['proposal_payload'],
                    'confirmation_token': 'bad',
                    'request_id': 'req-web-bad',
                },
            )
            assert bad_confirm.status_code == 403

            # Valid confirmation commits
            ok_confirm = await client.post(
                '/api/agent/confirm',
                json={
                    'proposal': turn['proposal_payload'],
                    'confirmation_token': turn['confirmation_token'],
                    'request_id': 'req-web-ok',
                },
            )
            assert ok_confirm.status_code == 200
            assert ok_confirm.json()['schedule_id']

            traces_resp = await client.get('/api/agent/traces')
            assert traces_resp.status_code == 200
            assert traces_resp.json()['provider_mode'] == 'deterministic_fallback'
            assert len(traces_resp.json()['traces']) >= 1

    asyncio.run(_run())

