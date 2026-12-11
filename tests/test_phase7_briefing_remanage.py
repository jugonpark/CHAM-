"""Phase 3 vertical slice TDD tests: Local KST Daily Briefing & Unfinished Memory Re-management."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time as dt_time

import httpx
import pytest

from cham.mcp_stdio import HostConfirmationAuthority
from cham.memory_mcp_core import ChamMemoryMcpCore, _canonical_hash
from cham.models import Principal, ScheduleInput
from cham.phase3_briefing import Phase3BriefingService, create_phase3_briefing_app


def _seed_memory(core: ChamMemoryMcpCore, authority: HostConfirmationAuthority, user: Principal, *, action: str, person: str, prep: list[str], req_id: str) -> dict:
    payload = core.canonical_create_payload(action=action, person_id=person, prep_items=prep, deadline=None)
    token = authority.issue_save_token(user.user_id, _canonical_hash(payload))
    return core.create_memory(
        user,
        action=action,
        person_id=person,
        prep_items=prep,
        request_id=req_id,
        confirmation_token=token,
    )


def test_kst_briefing_time_tbd_canceled_completed_dedup_and_no_auto_complete(tmp_path):
    db_path = tmp_path / 'p3_briefing.sqlite3'
    # Fake clock: 2026-12-11 14:00 KST (05:00 UTC)
    current = [datetime(2026, 12, 11, 5, 0, tzinfo=UTC)]
    authority = HostConfirmationAuthority('phase3-briefing-secret')
    core = ChamMemoryMcpCore(db_path=db_path, clock=lambda: current[0], confirmation_authority=authority)
    svc = Phase3BriefingService(core=core)
    user_a = Principal(user_id='user-a')
    user_b = Principal(user_id='user-b')

    # 1. Past-start schedule (11:00 KST) with 민지 -> start passed, MUST NOT auto-complete!
    s_past = core.schedule_service.create_schedule(
        user_a,
        ScheduleInput(title='민지 오전 미팅', scheduled_date=date(2026, 12, 11), start_time=dt_time(11, 0), people=['민지']),
        'req-s-past',
    )
    # 2. Upcoming today schedule with NO start time -> must display '시간 미정'
    s_tbd = core.schedule_service.create_schedule(
        user_a,
        ScheduleInput(title='지수 저녁 약속', scheduled_date=date(2026, 12, 11), start_time=None, people=['지수']),
        'req-s-tbd',
    )
    # 3. Canceled schedule today -> must be excluded
    s_cancel = core.schedule_service.create_schedule(
        user_a,
        ScheduleInput(title='취소된 민지 약속', scheduled_date=date(2026, 12, 11), start_time=dt_time(16, 0), people=['민지']),
        'req-s-cancel',
    )
    core.schedule_service.cancel_schedule(user_a, s_cancel.id, s_cancel.revision, 'req-s-cancel-do')

    # Memories: 민지(pending), 지수(pending), 영희(unscheduled pending), 완료된 기억(completed)
    m_minji = _seed_memory(core, authority, user_a, action='우산 돌려주기', person='민지', prep=['우산'], req_id='req-m1')
    m_jisu = _seed_memory(core, authority, user_a, action='책 전달하기', person='지수', prep=['책'], req_id='req-m2')
    m_wait = _seed_memory(core, authority, user_a, action='충전기 챙기기', person='영희', prep=['충전기'], req_id='req-m3')
    m_done = _seed_memory(core, authority, user_a, action='이미 끝난 일', person='민지', prep=[], req_id='req-m4')
    done_tok = authority.issue_completion_token('user-a', m_done['memory_id'], 1)
    core.complete_memory(user_a, memory_id=m_done['memory_id'], expected_revision=1, request_id='req-m4-done', confirmation_token=done_tok)

    briefing = svc.build_briefing(user_a)
    assert briefing['date'] == '2026-12-11'
    assert briefing['timezone'] == 'Asia/Seoul'

    # Past-start check-in shows 민지 schedule + unfinished memory, NEVER auto-completed
    assert len(briefing['past_start_checkins']) == 1
    checkin = briefing['past_start_checkins'][0]
    assert checkin['schedule_id'] == s_past.id
    assert checkin['time_label'] == '11:00'
    assert '종료' in checkin['timing_note']
    assert [m['memory_id'] for m in checkin['memories']] == [m_minji['memory_id']]

    # Today schedules excludes canceled and past_start_checkins (no duplicate schedules!)
    assert [s['schedule_id'] for s in briefing['today_schedules']] == [s_tbd.id]
    assert briefing['today_schedules'][0]['time_label'] == '시간 미정'
    assert [m['memory_id'] for m in briefing['today_schedules'][0]['memories']] == [m_jisu['memory_id']]

    # Unscheduled waiting excludes already-displayed memories & completed memories (zero duplicates!)
    assert [m['memory_id'] for m in briefing['unscheduled_memories']] == [m_wait['memory_id']]

    # Verify zero duplicate memory IDs across all sections
    all_mem_ids = (
        [m['memory_id'] for c in briefing['past_start_checkins'] for m in c['memories']]
        + [m['memory_id'] for s in briefing['today_schedules'] for m in s['memories']]
        + [m['memory_id'] for m in briefing['due_memories']]
        + [m['memory_id'] for m in briefing['unscheduled_memories']]
    )
    assert len(all_mem_ids) == len(set(all_mem_ids))
    assert m_done['memory_id'] not in all_mem_ids

    # User-B isolation: sees nothing from user-a
    b_brief = svc.build_briefing(user_b)
    assert b_brief['past_start_checkins'] == []
    assert b_brief['today_schedules'] == []
    assert b_brief['unscheduled_memories'] == []


def test_explicit_confirm_defer_expiry_reappears_and_complete_never_reappears(tmp_path):
    db_path = tmp_path / 'p3_remanage.sqlite3'
    current = [datetime(2026, 12, 11, 5, 0, tzinfo=UTC)]  # 14:00 KST
    authority = HostConfirmationAuthority('phase3-remanage-secret')
    core = ChamMemoryMcpCore(db_path=db_path, clock=lambda: current[0], confirmation_authority=authority)
    svc = Phase3BriefingService(core=core)
    user_a = Principal(user_id='user-a')
    user_b = Principal(user_id='user-b')

    core.schedule_service.create_schedule(
        user_a,
        ScheduleInput(title='민지 점심', scheduled_date=date(2026, 12, 11), start_time=dt_time(12, 0), people=['민지']),
        'req-s1',
    )
    mem = _seed_memory(core, authority, user_a, action='우산 돌려주기', person='민지', prep=['우산'], req_id='req-m1')
    mem_id = mem['memory_id']

    # 1. Forged confirmation token must fail with 0 state changes
    with pytest.raises(Exception) as exc:
        svc.confirm_action(
            user_a,
            action='defer',
            memory_id=mem_id,
            expected_revision=1,
            defer_until='2026-12-11T08:00:00+00:00',
            reason='나중에 다시 알림',
            request_id='req-bad-defer',
            confirmation_token='forged',
        )
    assert getattr(exc.value, 'code', None) == 'confirmation_required'

    # 2. Cross-user prepare must fail with not_found
    with pytest.raises(Exception) as exc_b:
        svc.prepare_action(user_b, action='complete', memory_id=mem_id, expected_revision=1)
    assert getattr(exc_b.value, 'code', None) == 'not_found'

    # 3. Prepare + explicit confirm DEFER until 17:00 KST (08:00 UTC)
    prep_defer = svc.prepare_action(
        user_a,
        action='defer',
        memory_id=mem_id,
        expected_revision=1,
        defer_until='2026-12-11T08:00:00+00:00',
        reason='다음에 다시 알림',
    )
    res_defer = svc.confirm_action(
        user_a,
        action='defer',
        memory_id=mem_id,
        expected_revision=1,
        defer_until='2026-12-11T08:00:00+00:00',
        reason='다음에 다시 알림',
        request_id='req-ok-defer',
        confirmation_token=prep_defer['confirmation_token'],
    )
    assert res_defer['status'] == 'pending'

    # While deferred (14:00 KST < 17:00 KST), hidden from active check-in
    b_hidden = svc.build_briefing(user_a)
    assert b_hidden['past_start_checkins'] == []
    assert b_hidden['deferred_count'] == 1

    # Advance fake clock past defer_until (17:05 KST = 08:05 UTC) -> REAPPEARS!
    current[0] = datetime(2026, 12, 11, 8, 5, tzinfo=UTC)
    b_reappeared = svc.build_briefing(user_a)
    assert len(b_reappeared['past_start_checkins']) == 1
    assert b_reappeared['past_start_checkins'][0]['memories'][0]['memory_id'] == mem_id

    # 4. Prepare + explicit confirm COMPLETE -> NEVER reappears even later
    prep_comp = svc.prepare_action(
        user_a,
        action='complete',
        memory_id=mem_id,
        expected_revision=1,
        reason='우산 전달 완료',
    )
    res_comp = svc.confirm_action(
        user_a,
        action='complete',
        memory_id=mem_id,
        expected_revision=1,
        reason='우산 전달 완료',
        request_id='req-ok-comp',
        confirmation_token=prep_comp['confirmation_token'],
    )
    assert res_comp['status'] == 'completed'

    current[0] = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
    b_after = svc.build_briefing(user_a)
    assert b_after['past_start_checkins'] == []
    assert b_after['unscheduled_memories'] == []


def test_phase3_briefing_http_entrypoint(tmp_path):
    db_path = tmp_path / 'p3_http.sqlite3'
    now = datetime(2026, 12, 11, 5, 0, tzinfo=UTC)
    authority = HostConfirmationAuthority('phase3-http-secret')
    core = ChamMemoryMcpCore(db_path=db_path, clock=lambda: now, confirmation_authority=authority)
    user = Principal(user_id='local-user')

    core.schedule_service.create_schedule(
        user,
        ScheduleInput(title='민지 카페', scheduled_date=date(2026, 12, 11), start_time=dt_time(11, 0), people=['민지']),
        'req-http-s1',
    )
    mem = _seed_memory(core, authority, user, action='우산 돌려주기', person='민지', prep=['우산'], req_id='req-http-m1')

    app = create_phase3_briefing_app(core=core, user_id='local-user')

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
            home = await client.get('/')
            assert home.status_code == 200
            assert '오늘의 브리핑' in home.text

            br = await client.get('/api/briefing')
            assert br.status_code == 200
            data = br.json()
            assert len(data['past_start_checkins']) == 1

            # Forged confirm -> 403
            bad = await client.post(
                '/api/briefing/confirm-action',
                json={
                    'action': 'complete',
                    'memory_id': mem['memory_id'],
                    'expected_revision': 1,
                    'reason': '완료',
                    'request_id': 'req-http-bad',
                    'confirmation_token': 'bad',
                },
            )
            assert bad.status_code == 403

            # Prepare + confirm complete -> 200
            prep = await client.post(
                '/api/briefing/prepare-action',
                json={
                    'action': 'complete',
                    'memory_id': mem['memory_id'],
                    'expected_revision': 1,
                    'reason': '완료',
                },
            )
            assert prep.status_code == 200
            tok = prep.json()['confirmation_token']

            ok = await client.post(
                '/api/briefing/confirm-action',
                json={
                    'action': 'complete',
                    'memory_id': mem['memory_id'],
                    'expected_revision': 1,
                    'reason': '완료',
                    'request_id': 'req-http-ok',
                    'confirmation_token': tok,
                },
            )
            assert ok.status_code == 200
            assert ok.json()['status'] == 'completed'

            br2 = await client.get('/api/briefing')
            assert br2.json()['past_start_checkins'] == []

    asyncio.run(_run())
