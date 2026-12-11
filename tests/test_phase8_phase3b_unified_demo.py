"""Phase 3B TDD tests: Unified isolated Agent + Briefing local demo on same user & same SQLite DB.

Strictly offline (no network, no API keys, no Ollama calls): uses synthetic SQLite DB,
fake KST clock, and explicit `DeterministicFallbackProvider`.
"""

from __future__ import annotations

import socket
import threading
import time
from datetime import UTC, date, datetime, time as dt_time

import httpx
import uvicorn

from cham.llm_adapters import DeterministicFallbackProvider
from cham.mcp_stdio import HostConfirmationAuthority
from cham.memory_mcp_core import ChamMemoryMcpCore
from cham.models import Principal, ScheduleInput
from cham.phase3b_demo import create_phase3b_demo_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def _start_uvicorn(app, port: int):
    config = uvicorn.Config(app, host='127.0.0.1', port=port, log_level='error')
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, 'uvicorn server failed to start'
    return server, thread


def test_phase3b_unified_loopback_e2e_flow_and_regressions(tmp_path):
    db_path = tmp_path / 'phase3b_e2e.sqlite3'
    # Fake clock: 2026-12-11 14:00 KST (05:00 UTC)
    current = [datetime(2026, 12, 11, 5, 0, tzinfo=UTC)]
    authority = HostConfirmationAuthority('phase3b-demo-secret-key')
    core = ChamMemoryMcpCore(
        db_path=db_path,
        clock=lambda: current[0],
        confirmation_authority=authority,
    )
    user_a = Principal(user_id='user-a')

    # Seed one time-TBD schedule & one canceled schedule for today
    core.schedule_service.create_schedule(
        user_a,
        ScheduleInput(title='지수 커피', scheduled_date=date(2026, 12, 11), start_time=None, people=['지수']),
        'seed-tbd',
    )
    s_cancel = core.schedule_service.create_schedule(
        user_a,
        ScheduleInput(title='취소된 미팅', scheduled_date=date(2026, 12, 11), start_time=dt_time(16, 0), people=['민지']),
        'seed-cancel',
    )
    core.schedule_service.cancel_schedule(user_a, s_cancel.id, s_cancel.revision, 'seed-cancel-do')

    app = create_phase3b_demo_app(
        core=core,
        provider=DeterministicFallbackProvider(),
        token_to_user={'tok-a': 'user-a', 'tok-b': 'user-b'},
    )
    port = _free_port()
    server, thread = _start_uvicorn(app, port)
    base = f'http://127.0.0.1:{port}'
    headers_a = {'Authorization': 'Bearer tok-a'}
    headers_b = {'Authorization': 'Bearer tok-b'}

    try:
        # 1. HTML home loads & clearly distinguishes deterministic fallback mode
        home = httpx.get(f'{base}/')
        assert home.status_code == 200
        assert 'CHAM' in home.text

        # Unauthenticated API call rejected with 401
        unauth = httpx.get(f'{base}/api/demo/briefing')
        assert unauth.status_code == 401

        # 2. NL turn -> draft only (0 writes before confirm)
        turn_resp = httpx.post(
            f'{base}/api/demo/turn',
            headers=headers_a,
            json={'utterance': '오늘 저녁 7시에 민지랑 강남에서 밥 먹기로 했어. 빌린 책도 돌려줘야 해.'},
        )
        assert turn_resp.status_code == 200
        turn = turn_resp.json()
        assert turn['provider_mode'] == 'deterministic_fallback'
        assert turn['is_live_llm'] is False
        assert turn['schedule_draft']['scheduled_date'] == '2026-12-11'
        assert turn['schedule_draft']['start_time'] == '19:00'
        assert turn['new_memory_draft']['action'] == '빌린 책 돌려주기'

        # Forged confirmation token -> 403 (0 writes)
        bad_confirm = httpx.post(
            f'{base}/api/demo/confirm',
            headers=headers_a,
            json={
                'proposal': turn['proposal_payload'],
                'confirmation_token': 'forged-token',
                'request_id': 'req-3b-bad',
            },
        )
        assert bad_confirm.status_code == 403

        # 3. Valid confirm -> saves schedule + memory + link; duplicate retry is idempotent!
        c1 = httpx.post(
            f'{base}/api/demo/confirm',
            headers=headers_a,
            json={
                'proposal': turn['proposal_payload'],
                'confirmation_token': turn['confirmation_token'],
                'request_id': 'req-3b-save-1',
            },
        )
        assert c1.status_code == 200
        c1_data = c1.json()
        mem_id = c1_data['new_memory_id']
        sched_id = c1_data['schedule_id']
        assert mem_id and sched_id

        c2 = httpx.post(
            f'{base}/api/demo/confirm',
            headers=headers_a,
            json={
                'proposal': turn['proposal_payload'],
                'confirmation_token': turn['confirmation_token'],
                'request_id': 'req-3b-save-1',
            },
        )
        assert c2.status_code == 200
        assert c2.json()['schedule_id'] == sched_id
        assert c2.json()['new_memory_id'] == mem_id

        # 4. Briefing on SAME user & SAME DB reflects new schedule + memory, time-TBD, excludes canceled
        br1 = httpx.get(f'{base}/api/demo/briefing', headers=headers_a).json()
        assert br1['date'] == '2026-12-11'
        sched_map = {s['schedule_id']: s for s in br1['today_schedules']}
        assert sched_id in sched_map
        assert sched_map[sched_id]['time_label'] == '19:00'
        assert [m['memory_id'] for m in sched_map[sched_id]['memories']] == [mem_id]
        tbd_items = [s for s in br1['today_schedules'] if s['time_label'] == '시간 미정']
        assert len(tbd_items) == 1
        assert s_cancel.id not in sched_map

        # 5. User-B scope isolation on SAME DB
        br_b = httpx.get(f'{base}/api/demo/briefing', headers=headers_b).json()
        assert br_b['today_schedules'] == []
        assert br_b['unscheduled_memories'] == []
        prep_b = httpx.post(
            f'{base}/api/demo/briefing/prepare-action',
            headers=headers_b,
            json={'action': 'complete', 'memory_id': mem_id, 'expected_revision': 1, 'reason': 'x'},
        )
        assert prep_b.status_code == 404

        # 6. Explicit DEFER -> hidden until defer_until, then reappears after expiry!
        defer_until = '2026-12-11T08:00:00+00:00'  # 17:00 KST
        prep_def = httpx.post(
            f'{base}/api/demo/briefing/prepare-action',
            headers=headers_a,
            json={
                'action': 'defer',
                'memory_id': mem_id,
                'expected_revision': 1,
                'defer_until': defer_until,
                'reason': '나중에 다시 알림',
            },
        ).json()

        # Bad token -> 403
        bad_def = httpx.post(
            f'{base}/api/demo/briefing/confirm-action',
            headers=headers_a,
            json={
                'action': 'defer',
                'memory_id': mem_id,
                'expected_revision': 1,
                'defer_until': defer_until,
                'reason': '나중에 다시 알림',
                'request_id': 'req-def-bad',
                'confirmation_token': 'bad',
            },
        )
        assert bad_def.status_code == 403

        ok_def = httpx.post(
            f'{base}/api/demo/briefing/confirm-action',
            headers=headers_a,
            json={
                'action': 'defer',
                'memory_id': mem_id,
                'expected_revision': 1,
                'defer_until': defer_until,
                'reason': '나중에 다시 알림',
                'request_id': 'req-def-1',
                'confirmation_token': prep_def['confirmation_token'],
            },
        )
        assert ok_def.status_code == 200
        assert ok_def.json()['status'] == 'pending'

        br_deferred = httpx.get(f'{base}/api/demo/briefing', headers=headers_a).json()
        assert br_deferred['deferred_count'] == 1
        assert all(m['memory_id'] != mem_id for s in br_deferred['today_schedules'] for m in s['memories'])

        # Advance fake clock to 19:30 KST (10:30 UTC): defer expired AND schedule start (19:00) passed -> check-in!
        current[0] = datetime(2026, 12, 11, 10, 30, tzinfo=UTC)
        br_expired = httpx.get(f'{base}/api/demo/briefing', headers=headers_a).json()
        assert br_expired['deferred_count'] == 0
        assert len(br_expired['past_start_checkins']) == 1
        assert br_expired['past_start_checkins'][0]['memories'][0]['memory_id'] == mem_id

        # 7. Explicit COMPLETE -> permanently excluded on refresh
        prep_comp = httpx.post(
            f'{base}/api/demo/briefing/prepare-action',
            headers=headers_a,
            json={'action': 'complete', 'memory_id': mem_id, 'expected_revision': 1, 'reason': '전달 완료'},
        ).json()
        ok_comp = httpx.post(
            f'{base}/api/demo/briefing/confirm-action',
            headers=headers_a,
            json={
                'action': 'complete',
                'memory_id': mem_id,
                'expected_revision': 1,
                'reason': '전달 완료',
                'request_id': 'req-comp-1',
                'confirmation_token': prep_comp['confirmation_token'],
            },
        )
        assert ok_comp.status_code == 200
        assert ok_comp.json()['status'] == 'completed'

        br_done = httpx.get(f'{base}/api/demo/briefing', headers=headers_a).json()
        assert br_done['past_start_checkins'] == []
        assert all(m['memory_id'] != mem_id for s in br_done['today_schedules'] for m in s['memories'])
        assert all(m['memory_id'] != mem_id for m in br_done['unscheduled_memories'])

        # 8. KST midnight boundary: 2026-12-11 15:30 UTC == 2026-12-12 00:30 KST
        current[0] = datetime(2026, 12, 11, 15, 30, tzinfo=UTC)
        br_next_kst = httpx.get(f'{base}/api/demo/briefing', headers=headers_a).json()
        assert br_next_kst['date'] == '2026-12-12'
        assert br_next_kst['today_schedules'] == []
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_phase3b_minji_umbrella_cancel_rematch_complete_and_restart_persistence(tmp_path):
    db_path = tmp_path / 'phase3b_core_restart.sqlite3'
    now = datetime(2026, 12, 11, 5, 0, tzinfo=UTC)  # 2026-12-11 14:00 KST
    clock = lambda: now
    authority = HostConfirmationAuthority('phase3b-restart-secret-key')
    token_map = {'tok-a': 'user-a', 'tok-b': 'user-b'}
    headers_a = {'Authorization': 'Bearer tok-a'}
    headers_b = {'Authorization': 'Bearer tok-b'}

    core1 = ChamMemoryMcpCore(db_path=db_path, clock=clock, confirmation_authority=authority)
    app1 = create_phase3b_demo_app(core=core1, provider=DeterministicFallbackProvider(), token_to_user=token_map)
    port1 = _free_port()
    srv1, th1 = _start_uvicorn(app1, port1)
    base1 = f'http://127.0.0.1:{port1}'

    try:
        # 1. Favicon returns 204 (no 404 console noise) and UI has Korean disconnect/retry guard
        assert httpx.get(f'{base1}/favicon.ico').status_code == 204
        html = httpx.get(f'{base1}/').text
        assert '서버와 연결할 수 없습니다' in html
        assert 'pendingConfirmRequestId' in html

        # 2. Save core memory: "민지 만나면 우산 돌려줘야지" -> waiting
        t_mem = httpx.post(
            f'{base1}/api/demo/turn',
            headers=headers_a,
            json={'utterance': '민지 만나면 우산 돌려줘야지'},
        ).json()
        assert t_mem['new_memory_draft']['action'] == '우산 돌려주기'
        c_mem = httpx.post(
            f'{base1}/api/demo/confirm',
            headers=headers_a,
            json={
                'proposal': t_mem['proposal_payload'],
                'confirmation_token': t_mem['confirmation_token'],
                'request_id': 'req-core-mem',
            },
        ).json()
        mem_id = c_mem['new_memory_id']
        br_wait = httpx.get(f'{base1}/api/demo/briefing', headers=headers_a).json()
        assert [m['memory_id'] for m in br_wait['unscheduled_memories']] == [mem_id]

        # 3. Add first 민지 schedule -> umbrella matches ONCE (not duplicated in waiting)
        t_s1 = httpx.post(
            f'{base1}/api/demo/turn',
            headers=headers_a,
            json={'utterance': '오늘 저녁 7시에 민지랑 강남에서 밥 먹기로 했어'},
        ).json()
        c_s1 = httpx.post(
            f'{base1}/api/demo/confirm',
            headers=headers_a,
            json={
                'proposal': t_s1['proposal_payload'],
                'confirmation_token': t_s1['confirmation_token'],
                'request_id': 'req-core-s1',
            },
        ).json()
        s1_id = c_s1['schedule_id']

        br_s1 = httpx.get(f'{base1}/api/demo/briefing', headers=headers_a).json()
        assert len(br_s1['today_schedules']) == 1
        assert [m['memory_id'] for m in br_s1['today_schedules'][0]['memories']] == [mem_id]
        assert br_s1['unscheduled_memories'] == []

        # 4. Cross-user cancel blocked (404), then user-a cancels s1 -> memory returns to waiting!
        bad_cancel_b = httpx.post(
            f'{base1}/api/demo/schedules/cancel',
            headers=headers_b,
            json={'schedule_id': s1_id, 'expected_revision': 1, 'request_id': 'req-cancel-b'},
        )
        assert bad_cancel_b.status_code == 404

        ok_cancel = httpx.post(
            f'{base1}/api/demo/schedules/cancel',
            headers=headers_a,
            json={'schedule_id': s1_id, 'expected_revision': 1, 'request_id': 'req-cancel-s1'},
        )
        assert ok_cancel.status_code == 200
        assert ok_cancel.json()['status'] == 'canceled'

        br_after_cancel = httpx.get(f'{base1}/api/demo/briefing', headers=headers_a).json()
        assert br_after_cancel['today_schedules'] == []
        assert [m['memory_id'] for m in br_after_cancel['unscheduled_memories']] == [mem_id]

        # 5. Add NEW 민지 schedule -> same memory rematches ONCE!
        t_s2 = httpx.post(
            f'{base1}/api/demo/turn',
            headers=headers_a,
            json={'utterance': '오늘 저녁 8시에 민지랑 카페에서 만나기로 했어'},
        ).json()
        c_s2 = httpx.post(
            f'{base1}/api/demo/confirm',
            headers=headers_a,
            json={
                'proposal': t_s2['proposal_payload'],
                'confirmation_token': t_s2['confirmation_token'],
                'request_id': 'req-core-s2',
            },
        ).json()
        s2_id = c_s2['schedule_id']

        br_s2 = httpx.get(f'{base1}/api/demo/briefing', headers=headers_a).json()
        assert [s['schedule_id'] for s in br_s2['today_schedules']] == [s2_id]
        assert [m['memory_id'] for m in br_s2['today_schedules'][0]['memories']] == [mem_id]
        assert br_s2['unscheduled_memories'] == []

        # 6. Complete memory -> never reappears even on a 3rd 민지 schedule
        prep_comp = httpx.post(
            f'{base1}/api/demo/briefing/prepare-action',
            headers=headers_a,
            json={'action': 'complete', 'memory_id': mem_id, 'expected_revision': 1, 'reason': '전달 완료'},
        ).json()
        comp = httpx.post(
            f'{base1}/api/demo/briefing/confirm-action',
            headers=headers_a,
            json={
                'action': 'complete',
                'memory_id': mem_id,
                'expected_revision': 1,
                'reason': '전달 완료',
                'request_id': 'req-core-comp',
                'confirmation_token': prep_comp['confirmation_token'],
            },
        )
        assert comp.status_code == 200
        assert comp.json()['status'] == 'completed'
    finally:
        srv1.should_exit = True
        th1.join(timeout=5)

    # 7. Restart fresh server on the SAME temp SQLite DB -> state persists, completed memory stays suppressed!
    core2 = ChamMemoryMcpCore(db_path=db_path, clock=clock, confirmation_authority=authority)
    app2 = create_phase3b_demo_app(core=core2, provider=DeterministicFallbackProvider(), token_to_user=token_map)
    port2 = _free_port()
    srv2, th2 = _start_uvicorn(app2, port2)
    base2 = f'http://127.0.0.1:{port2}'
    try:
        br_restarted = httpx.get(f'{base2}/api/demo/briefing', headers=headers_a).json()
        assert [s['schedule_id'] for s in br_restarted['today_schedules']] == [s2_id]
        assert br_restarted['today_schedules'][0]['memories'] == []
        assert br_restarted['unscheduled_memories'] == []
    finally:
        srv2.should_exit = True
        th2.join(timeout=5)
