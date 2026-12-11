from datetime import date, datetime, time

import pytest

from cham.models import Principal, ScheduleInput
from cham.schedule_service import ScheduleService
from cham.service import MemoryService
from cham.korean_extractor import KST


REF_NOW = datetime(2026, 12, 11, 10, 0, tzinfo=KST)
TEST_SECRET = 'test-local-host-secret-only'


def _seed_schedule(db_path, user_id: str, title: str, scheduled_date: date, start_time: time | None, person: str, req_id: str):
    svc = MemoryService(db_path, clock=lambda: REF_NOW)
    sched = ScheduleService(svc)
    return sched.create_schedule(
        Principal(user_id=user_id),
        ScheduleInput(title=title, scheduled_date=scheduled_date, start_time=start_time, people=[person] if person else []),
        req_id,
    )


def test_real_stdio_mcp_handshake_lifecycle_guards_and_sanitized_stderr(tmp_path):
    from cham.agent_decider import McpStdioClient
    from cham.mcp_stdio import HostConfirmationAuthority

    db_path = tmp_path / 'mcp_phase4.sqlite3'
    authority = HostConfirmationAuthority(TEST_SECRET)
    user_a = Principal(user_id='user-a')

    # Start real subprocess MCP server over stdio
    with McpStdioClient(
        db_path=db_path,
        user_id='user-a',
        fixed_now=REF_NOW.isoformat(),
        confirm_secret=TEST_SECRET,
    ) as client:
        # 1. MCP Spec 2025-11-25 handshake: initialize -> initialized -> tools/list
        init_res = client.initialize()
        assert init_res['protocolVersion'] == '2025-11-25'
        assert 'tools' in init_res['capabilities']

        tools = client.list_tools()
        tool_names = {t['name'] for t in tools}
        assert {
            'propose_memory',
            'find_schedule_candidates',
            'prepare_memory_save',
            'commit_confirmed_memory',
            'list_memories',
            'inspect_opportunities',
            'commit_memory_completion',
        } <= tool_names
        # Ensure user_id is NEVER exposed in any tool schema
        for t in tools:
            props = t.get('inputSchema', {}).get('properties', {})
            assert 'user_id' not in props

        # 2. Propose utterance -> 0 DB writes
        prop = client.call_tool('propose_memory', {'utterance': '민지 만나면 우산 돌려줘야지'})
        assert prop['abstained'] is False
        assert prop['proposals'][0]['draft']['trigger']['person_id'] == '민지'
        assert prop['proposals'][0]['draft']['confirmed'] is False
        assert client.call_tool('list_memories', {'status': 'pending'})['memories'] == []

        # 3. 0 schedule candidates -> decision_hint == 'wait'
        c0 = client.call_tool('find_schedule_candidates', {'person_id': '민지'})
        assert c0['candidate_count'] == 0
        assert c0['decision_hint'] == 'wait'
        assert '식별' in c0['disambiguation_note']

        # 4. Add 1 민지 schedule -> decision_hint == 'propose_single'
        s1 = _seed_schedule(db_path, 'user-a', '민지 점심 약속', date(2026, 12, 12), time(15, 0), '민지', 'seed-s1')
        c1 = client.call_tool('find_schedule_candidates', {'person_id': '민지'})
        assert c1['candidate_count'] == 1
        assert c1['decision_hint'] == 'propose_single'
        assert c1['candidates'][0]['schedule_id'] == s1.id

        # 5. Prepare memory save (read-only proposal, 0 DB writes)
        prep = client.call_tool(
            'prepare_memory_save',
            {
                'action': '우산 돌려주기',
                'person_id': '민지',
                'prep_items': ['우산'],
                'target_schedule_id': s1.id,
                'target_schedule_revision': s1.revision,
            },
        )
        assert prep['status'] == 'awaiting_host_confirmation'
        assert client.call_tool('list_memories', {'status': 'pending'})['memories'] == []

        # 6. Calling commit WITHOUT valid host confirmation token -> rejected (0 writes)
        forged = client.call_tool_raw(
            'commit_confirmed_memory',
            {
                'proposal_hash': prep['proposal_hash'],
                'action': '우산 돌려주기',
                'person_id': '민지',
                'prep_items': ['우산'],
                'target_schedule_id': s1.id,
                'target_schedule_revision': s1.revision,
                'confirmation_token': 'model-forged-token',
                'request_id': 'mcp-save-forged',
            },
        )
        assert forged['isError'] is True
        assert 'confirmation_required' in forged['error_code']
        assert client.call_tool('list_memories', {'status': 'pending'})['memories'] == []

        # 7. Cancel s1 BEFORE commit -> stale candidate rejected even with valid token (0 writes)
        token_for_s1 = authority.issue_save_token('user-a', prep['proposal_hash'])
        svc = MemoryService(db_path, clock=lambda: REF_NOW)
        ScheduleService(svc).cancel_schedule(user_a, s1.id, s1.revision, 'cancel-s1')

        stale = client.call_tool_raw(
            'commit_confirmed_memory',
            {
                'proposal_hash': prep['proposal_hash'],
                'action': '우산 돌려주기',
                'person_id': '민지',
                'prep_items': ['우산'],
                'target_schedule_id': s1.id,
                'target_schedule_revision': s1.revision,
                'confirmation_token': token_for_s1,
                'request_id': 'mcp-save-stale',
            },
        )
        assert stale['isError'] is True
        assert stale['error_code'] == 'stale_schedule_candidate'
        assert client.call_tool('list_memories', {'status': 'pending'})['memories'] == []

        # 8. Add new 민지 schedule s2 -> prepare + valid host token -> saved & matched
        s2 = _seed_schedule(db_path, 'user-a', '민지 저녁 약속', date(2026, 12, 13), time(18, 0), '민지', 'seed-s2')
        prep2 = client.call_tool(
            'prepare_memory_save',
            {
                'action': '우산 돌려주기',
                'person_id': '민지',
                'prep_items': ['우산'],
                'target_schedule_id': s2.id,
                'target_schedule_revision': s2.revision,
            },
        )
        token2 = authority.issue_save_token('user-a', prep2['proposal_hash'])
        commit_args = {
            'proposal_hash': prep2['proposal_hash'],
            'action': '우산 돌려주기',
            'person_id': '민지',
            'prep_items': ['우산'],
            'target_schedule_id': s2.id,
            'target_schedule_revision': s2.revision,
            'confirmation_token': token2,
            'request_id': 'mcp-save-ok-1',
        }
        saved1 = client.call_tool('commit_confirmed_memory', commit_args)
        saved2 = client.call_tool('commit_confirmed_memory', commit_args)  # idempotent replay
        assert saved1['memory']['id'] == saved2['memory']['id']
        mem_id = saved1['memory']['id']
        mem_rev = saved1['memory']['revision']
        assert len(client.call_tool('list_memories', {'status': 'pending'})['memories']) == 1

        # 9. Cancel s2 -> memory stays pending -> add s3 -> re-matches SAME memory
        ScheduleService(svc).cancel_schedule(user_a, s2.id, s2.revision, 'cancel-s2')
        assert len(client.call_tool('list_memories', {'status': 'pending'})['memories']) == 1
        s3 = _seed_schedule(db_path, 'user-a', '민지 커피 약속', date(2026, 12, 14), time(14, 0), '민지', 'seed-s3')
        opps3 = client.call_tool('inspect_opportunities', {'schedule_id': s3.id})
        assert [c['memory_id'] for c in opps3['candidates']] == [mem_id]

        # 10. Complete memory with host token -> never re-appears on s3 or new s4
        done_token = authority.issue_completion_token('user-a', mem_id, mem_rev)
        done = client.call_tool(
            'commit_memory_completion',
            {
                'memory_id': mem_id,
                'expected_revision': mem_rev,
                'reason': '사용자 확인 완료',
                'confirmation_token': done_token,
                'request_id': 'mcp-done-1',
            },
        )
        assert done['memory']['status'] == 'completed'
        s4 = _seed_schedule(db_path, 'user-a', '민지 또 다른 약속', date(2026, 12, 15), time(11, 0), '민지', 'seed-s4')
        assert client.call_tool('inspect_opportunities', {'schedule_id': s4.id})['candidates'] == []

        stderr_logs = client.read_stderr_so_far()
        # No plaintext personal info in stderr logs
        for forbidden in ('민지', '우산', '점심', '저녁', TEST_SECRET):
            assert forbidden not in stderr_logs


def test_stdio_mcp_user_isolation_and_multi_candidate_disambiguation(tmp_path):
    from cham.agent_decider import McpStdioClient

    db_path = tmp_path / 'mcp_iso.sqlite3'
    s_a1 = _seed_schedule(db_path, 'user-a', '민지 점심', date(2026, 12, 12), time(12, 0), '민지', 'iso-s1')
    _seed_schedule(db_path, 'user-a', '민지 저녁', date(2026, 12, 13), time(18, 0), '민지', 'iso-s2')

    # user-a sees 2 candidates -> ask_disambiguation
    with McpStdioClient(db_path=db_path, user_id='user-a', fixed_now=REF_NOW.isoformat(), confirm_secret=TEST_SECRET) as ca:
        ca.initialize()
        c_multi = ca.call_tool('find_schedule_candidates', {'person_id': '민지'})
        assert c_multi['candidate_count'] == 2
        assert c_multi['decision_hint'] == 'ask_disambiguation'

    # user-b sees 0 candidates and gets not_found on user-a's schedule_id; passing user_id is rejected
    with McpStdioClient(db_path=db_path, user_id='user-b', fixed_now=REF_NOW.isoformat(), confirm_secret=TEST_SECRET) as cb:
        cb.initialize()
        assert cb.call_tool('find_schedule_candidates', {'person_id': '민지'})['candidate_count'] == 0
        cross = cb.call_tool_raw('inspect_opportunities', {'schedule_id': s_a1.id})
        assert cross['isError'] is True
        assert cross['error_code'] == 'not_found'
        injected = cb.call_tool_raw('list_memories', {'status': 'pending', 'user_id': 'user-a'})
        assert injected['isError'] is True
        assert injected['error_code'] == 'validation_error'


def test_provider_agnostic_agent_boundary_blocks_untrusted_writes_unknown_tools_and_loops(tmp_path):
    from cham.agent_decider import AgentOrchestrator, McpStdioClient, ScriptedFakeModelProvider

    db_path = tmp_path / 'mcp_agent.sqlite3'
    _seed_schedule(db_path, 'user-a', '민지 점심 약속', date(2026, 12, 12), time(15, 0), '민지', 'ag-s1')

    with McpStdioClient(db_path=db_path, user_id='user-a', fixed_now=REF_NOW.isoformat(), confirm_secret=TEST_SECRET) as client:
        client.initialize()

        # 1. Untrusted model tries to call write tool directly -> blocked
        bad_write = ScriptedFakeModelProvider([
            {'kind': 'call_tool', 'tool_name': 'commit_confirmed_memory', 'tool_args': {'request_id': 'hack'}}
        ])
        res_bad = AgentOrchestrator(client, bad_write, max_steps=4).run('민지 만나면 우산 돌려줘야지')
        assert res_bad.status == 'blocked'
        assert res_bad.error_code == 'write_tool_forbidden_for_model'

        # 2. Untrusted model tries unknown tool -> blocked
        bad_tool = ScriptedFakeModelProvider([
            {'kind': 'call_tool', 'tool_name': 'drop_database', 'tool_args': {}}
        ])
        res_unknown = AgentOrchestrator(client, bad_tool, max_steps=4).run('민지 만나면 우산 돌려줘야지')
        assert res_unknown.status == 'blocked'
        assert res_unknown.error_code == 'tool_not_allowed'

        # 3. Infinite loop model -> stopped at max_steps
        looper = ScriptedFakeModelProvider([
            {'kind': 'call_tool', 'tool_name': 'list_memories', 'tool_args': {'status': 'pending'}},
            {'kind': 'call_tool', 'tool_name': 'list_memories', 'tool_args': {'status': 'pending'}},
            {'kind': 'call_tool', 'tool_name': 'list_memories', 'tool_args': {'status': 'pending'}},
        ])
        res_loop = AgentOrchestrator(client, looper, max_steps=2).run('민지 만나면 우산 돌려줘야지')
        assert res_loop.status == 'blocked'
        assert res_loop.error_code == 'loop_limit_exceeded'

        # 4. Valid scripted fake model: propose -> find_candidates -> propose_to_user (0 writes!)
        valid_fake = ScriptedFakeModelProvider([
            {'kind': 'call_tool', 'tool_name': 'propose_memory', 'tool_args': {'utterance': '민지 만나면 우산 돌려줘야지'}},
            {'kind': 'call_tool', 'tool_name': 'find_schedule_candidates', 'tool_args': {'person_id': '민지'}},
            {'kind': 'propose_to_user', 'message': '민지 점심 약속에 우산 돌려주기 기억을 연결할까요?'},
        ])
        res_ok = AgentOrchestrator(client, valid_fake, max_steps=4).run('민지 만나면 우산 돌려줘야지')
        assert res_ok.status == 'propose_to_user'
        assert res_ok.steps_taken == 3
        assert client.call_tool('list_memories', {'status': 'pending'})['memories'] == []
