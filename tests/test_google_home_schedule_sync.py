"""Socket-free unit & controller regression tests for manual schedule registration,
memory reconnection, completion suppression, Pydantic strict validation, UI output,
and synthetic A/B account isolation in Google account memo home.

Runs in environments where loopback sockets (asyncio socketpair / TestClient) are disabled.
For full HTTP/middleware/cookie roundtrip tests, run `tests/test_google_home_schedule.py`
in a standard local shell.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from cham.google_account import Config, MockProvider, create_app, principal_for
from cham.google_home import (
    CancelScheduleInput,
    CompleteMemoryInput,
    CreateScheduleInput,
    UpdateScheduleInput,
    render_home,
)
from cham.models import ChamError
from cham.web_mvp import WebMvpController

KST = ZoneInfo('Asia/Seoul')


def _controller(db_path, synthetic_sub, now):
    return WebMvpController(
        db_path,
        user_id=principal_for(synthetic_sub).user_id,
        clock=lambda: now,
    )


def test_app_mounts_schedule_and_complete_routes_while_keeping_unintegrated_blocked(tmp_path):
    provider = MockProvider('synthetic-client')
    app = create_app(
        Config(base_url='http://127.0.0.1:53647', client_id='synthetic-client'),
        provider,
        tmp_path / 'routes.sqlite3',
        home_enabled=True,
    )
    assert isinstance(app, FastAPI)
    paths = {getattr(r, 'path', None) for r in app.routes}
    for expected in (
        '/api/state',
        '/api/propose',
        '/api/memories/confirm',
        '/api/schedules',
        '/api/schedules/update',
        '/api/schedules/cancel',
        '/api/memories/complete',
        '/api/{path:path}',
        '/mcp',
    ):
        assert expected in paths
    # Notices and sample meetings are NOT mounted directly (fall through to 403 catch-all).
    for unmounted in ('/api/notices/refresh', '/api/notices/ack', '/api/meetings', '/api/meetings/cancel'):
        assert unmounted not in paths


def test_render_home_exposes_schedule_and_complete_ui_and_hides_sample_and_notices():
    html = render_home('csrf-token', 'view-scope-1', 'nonce-123')
    assert 'id="scheduleSection"' in html
    assert 'id="scheduleView"' in html
    assert 'id="scheduleForm"' in html
    assert "doneBtn.dataset.action = 'complete-memory'" in html
    assert '#scheduleSection,#scheduleView' not in html
    assert '[data-action="complete-memory"] {display:none !important}' not in html
    assert '#sampleTools,#noticeSection {display:none !important}' in html
    assert '나의 일정에서 만남을 추가하면' in html
    assert 'nonce="nonce-123"' in html
    assert "'cham-pending-writes-v3'" not in html


@pytest.mark.parametrize('field', ['user_id', 'google_sub', 'principal', 'account_id'])
def test_pydantic_models_forbid_client_owner_fields_and_non_strict_revisions(field):
    with pytest.raises(ValidationError):
        CreateScheduleInput.model_validate({
            'schedule': {'title': '민지 약속', 'scheduled_date': '2026-12-20', 'start_time': '12:30', 'people': ['민지']},
            'request_id': 'req-1',
            field: 'local-web-demo-user',
        })
    with pytest.raises(ValidationError):
        UpdateScheduleInput.model_validate({
            'context_id': 'ctx-1',
            'expected_revision': 1,
            'schedule': {'title': '민지 약속', 'scheduled_date': '2026-12-20', 'people': ['민지']},
            'request_id': 'req-2',
            field: 'local-web-demo-user',
        })
    with pytest.raises(ValidationError):
        CancelScheduleInput.model_validate({
            'context_id': 'ctx-1',
            'expected_revision': 1,
            'request_id': 'req-3',
            field: 'local-web-demo-user',
        })
    with pytest.raises(ValidationError):
        CompleteMemoryInput.model_validate({
            'memory_id': 'mem-1',
            'expected_revision': 1,
            'request_id': 'req-4',
            field: 'local-web-demo-user',
        })
    # StrictInt rejects bool/str revisions
    with pytest.raises(ValidationError):
        CancelScheduleInput.model_validate({'context_id': 'ctx-1', 'expected_revision': True, 'request_id': 'req-5'})
    with pytest.raises(ValidationError):
        CompleteMemoryInput.model_validate({'memory_id': 'mem-1', 'expected_revision': '1', 'request_id': 'req-6'})


def test_manual_schedule_link_cancel_reconnect_and_complete_no_resurface(tmp_path):
    db = tmp_path / 'synthetic-flow.sqlite3'
    now = datetime(2026, 12, 12, 10, 0, tzinfo=KST)
    ctrl = _controller(db, 'synthetic-sub-a', now)

    # 1. Existing memo capture flow stays intact.
    proposal = ctrl.propose({'utterance': '민지 만나면 우산 돌려줄래'})['proposals'][0]
    rejected = ctrl.confirm_memory({'proposal': proposal, 'approved': False, 'request_id': 'rej-1'})
    assert rejected['saved'] is False
    assert ctrl.get_home_state()['waiting_items'] == []

    saved = ctrl.confirm_memory({'proposal': proposal, 'approved': True, 'request_id': 'save-1'})
    assert saved['saved'] is True
    mem = saved['memory']

    s0 = ctrl.get_home_state()
    assert [m['memory_id'] for m in s0['waiting_items']] == [mem['id']]
    assert s0['now_items'] == []
    assert s0['schedules'] == []

    # 2. Manual schedule registration (person, date, time) surfaces waiting memory on schedule & now_items.
    req1 = CreateScheduleInput.model_validate({
        'schedule': {'title': '민지와 점심', 'scheduled_date': '2026-12-20', 'start_time': '12:30', 'people': ['민지']},
        'request_id': 'sch-1',
    })
    sch1 = ctrl.create_schedule(req1.model_dump())['schedule']
    assert sch1['source'] == 'local_schedule'
    assert sch1['status'] == 'active'

    s1 = ctrl.get_home_state()
    assert s1['waiting_items'] == []
    assert [m['memory_id'] for m in s1['now_items']] == [mem['id']]
    assert s1['now_items'][0]['reconnected'] is False
    assert len(s1['schedules']) == 1
    assert s1['schedules'][0]['start_time'] == '12:30'
    assert [m['memory_id'] for m in s1['schedules'][0]['linked_memories']] == [mem['id']]

    # 3. Cancel schedule -> memory is NOT deleted; returns to waiting_items.
    cancel_req = CancelScheduleInput.model_validate({
        'context_id': sch1['id'],
        'expected_revision': sch1['revision'],
        'request_id': 'sch-cancel-1',
    })
    canceled = ctrl.cancel_schedule(cancel_req.model_dump())['schedule']
    assert canceled['status'] == 'canceled'

    s2 = ctrl.get_home_state()
    assert s2['schedules'] == []
    assert s2['now_items'] == []
    assert [m['memory_id'] for m in s2['waiting_items']] == [mem['id']]
    assert s2['waiting_items'][0]['had_canceled_meeting'] is True

    # 4. Next schedule with same person reconnects exact same memory ID.
    req2 = CreateScheduleInput.model_validate({
        'schedule': {'title': '민지와 커피', 'scheduled_date': '2026-12-22', 'start_time': '16:00', 'people': ['민지']},
        'request_id': 'sch-2',
    })
    ctrl.create_schedule(req2.model_dump())

    s3 = ctrl.get_home_state()
    assert s3['waiting_items'] == []
    assert [m['memory_id'] for m in s3['now_items']] == [mem['id']]
    assert s3['now_items'][0]['reconnected'] is True
    assert [m['memory_id'] for m in s3['schedules'][0]['linked_memories']] == [mem['id']]

    # 5. Complete memory -> removed from all views and never resurfaces on subsequent schedules.
    done_req = CompleteMemoryInput.model_validate({
        'memory_id': mem['id'],
        'expected_revision': mem['revision'],
        'request_id': 'mem-done-1',
    })
    done = ctrl.complete_memory(done_req.model_dump())['memory']
    assert done['status'] == 'completed'

    s4 = ctrl.get_home_state()
    assert s4['now_items'] == []
    assert s4['waiting_items'] == []
    assert s4['schedules'][0]['linked_memories'] == []

    req3 = CreateScheduleInput.model_validate({
        'schedule': {'title': '민지와 저녁', 'scheduled_date': '2026-12-25', 'start_time': '18:30', 'people': ['민지']},
        'request_id': 'sch-3',
    })
    ctrl.create_schedule(req3.model_dump())
    s5 = ctrl.get_home_state()
    assert s5['now_items'] == []
    assert s5['waiting_items'] == []
    assert all(s['linked_memories'] == [] for s in s5['schedules'])


def test_synthetic_ab_account_isolation_no_cross_exposure_or_mutation(tmp_path):
    db = tmp_path / 'synthetic-ab.sqlite3'
    now = datetime(2026, 12, 12, 10, 0, tzinfo=KST)
    ctrl_a = _controller(db, 'synthetic-sub-a', now)
    ctrl_b = _controller(db, 'synthetic-sub-b', now)

    prop_a = ctrl_a.propose({'utterance': '민지 만나면 우산 돌려줄래'})['proposals'][0]
    mem_a = ctrl_a.confirm_memory({'proposal': prop_a, 'approved': True, 'request_id': 'a-mem-1'})['memory']
    sch_a = ctrl_a.create_schedule(
        CreateScheduleInput.model_validate({
            'schedule': {'title': 'A의 민지 약속', 'scheduled_date': '2026-12-24', 'start_time': '11:00', 'people': ['민지']},
            'request_id': 'a-sch-1',
        }).model_dump()
    )['schedule']

    # Account B sees nothing from A.
    sb0 = ctrl_b.get_home_state()
    assert sb0['schedules'] == []
    assert sb0['now_items'] == []
    assert sb0['waiting_items'] == []

    # Account B registering a schedule with the same person does NOT link A's memory.
    ctrl_b.create_schedule(
        CreateScheduleInput.model_validate({
            'schedule': {'title': 'B의 민지 약속', 'scheduled_date': '2026-12-24', 'start_time': '11:00', 'people': ['민지']},
            'request_id': 'b-sch-1',
        }).model_dump()
    )
    sb1 = ctrl_b.get_home_state()
    assert len(sb1['schedules']) == 1
    assert sb1['schedules'][0]['linked_memories'] == []
    assert sb1['now_items'] == []

    # Account B cannot update/cancel A's schedule or complete A's memory.
    with pytest.raises(ChamError) as exc_upd:
        ctrl_b.update_schedule(
            UpdateScheduleInput.model_validate({
                'context_id': sch_a['id'],
                'expected_revision': sch_a['revision'],
                'schedule': {'title': '탈취 시도', 'scheduled_date': '2026-12-24', 'start_time': '11:00', 'people': []},
                'request_id': 'b-hijack-upd',
            }).model_dump()
        )
    assert exc_upd.value.code == 'not_found'

    with pytest.raises(ChamError) as exc_cancel:
        ctrl_b.cancel_schedule(
            CancelScheduleInput.model_validate({
                'context_id': sch_a['id'],
                'expected_revision': sch_a['revision'],
                'request_id': 'b-hijack-cancel',
            }).model_dump()
        )
    assert exc_cancel.value.code == 'not_found'

    with pytest.raises(ChamError) as exc_comp:
        ctrl_b.complete_memory(
            CompleteMemoryInput.model_validate({
                'memory_id': mem_a['id'],
                'expected_revision': mem_a['revision'],
                'request_id': 'b-hijack-comp',
            }).model_dump()
        )
    assert exc_comp.value.code == 'not_found'

    # Account A remains completely intact.
    sa = ctrl_a.get_home_state()
    assert len(sa['schedules']) == 1
    assert sa['schedules'][0]['id'] == sch_a['id']
    assert sa['schedules'][0]['title'] == 'A의 민지 약속'
    assert [m['memory_id'] for m in sa['now_items']] == [mem_a['id']]
