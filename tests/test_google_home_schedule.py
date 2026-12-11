"""Dedicated API regression tests for manual schedule registration, memory reconnection,
completion suppression, and synthetic A/B account isolation in Google account memo home."""
import time

import pytest
from fastapi.testclient import TestClient

from cham.google_account import Config, MockProvider, create_app
from test_google_account import BASE, approve, begin, init


@pytest.fixture
def home(tmp_path):
    now = [time.time()]
    provider = MockProvider('synthetic-client', clock=lambda: now[0])
    path = tmp_path / 'only-synthetic-schedule.sqlite3'
    app = create_app(
        Config(base_url=BASE, client_id='synthetic-client'),
        provider,
        path,
        clock=lambda: now[0],
        home_enabled=True,
    )
    return app, provider, path, now


def client(app):
    return TestClient(app, base_url=BASE, follow_redirects=False)


def login(c, choice='a'):
    init(c)
    _, values = begin(c, 'login')
    assert c.get(approve(c, values, choice)).status_code == 303
    return c.get('/api/account').json()


def headers(c):
    info = c.get('/api/account').json()
    return {'Origin': BASE, 'X-CHAM-CSRF': info['csrf'], 'X-CHAM-View': info['view_scope']}


def state(c):
    res = c.get('/api/state', headers=headers(c))
    assert res.status_code == 200, res.text
    return res.json()


def save_memory(c, utterance='민지 만나면 우산 돌려줄래', request_id='mem-1'):
    prop = c.post('/api/propose', json={'utterance': utterance}, headers=headers(c))
    assert prop.status_code == 200, prop.text
    proposal = prop.json()['proposals'][0]
    res = c.post(
        '/api/memories/confirm',
        json={'proposal': proposal, 'approved': True, 'request_id': request_id},
        headers=headers(c),
    )
    assert res.status_code == 200, res.text
    return res.json()['memory']


def create_schedule(c, *, title, scheduled_date, start_time='15:00', people=None, request_id='sch-1'):
    return c.post(
        '/api/schedules',
        json={
            'schedule': {
                'title': title,
                'scheduled_date': scheduled_date,
                'start_time': start_time,
                'people': ['민지'] if people is None else people,
            },
            'request_id': request_id,
        },
        headers=headers(c),
    )


def test_manual_schedule_link_cancel_reconnect_and_complete_no_resurface(home):
    app, provider, _, _ = home
    with client(app) as a:
        login(a, 'a')
        html = a.get('/').text
        assert 'id="scheduleSection"' in html and 'id="scheduleView"' in html
        assert '#scheduleSection,#scheduleView' not in html
        assert '[data-action="complete-memory"] {display:none !important}' not in html

        # 1. Existing memo capture flow stays intact; memory waits before any schedule exists.
        memory = save_memory(a, '민지 만나면 우산 돌려줄래', 'mem-save-1')
        s0 = state(a)
        assert [m['memory_id'] for m in s0['waiting_items']] == [memory['id']]
        assert s0['now_items'] == []
        assert s0['schedules'] == []

        # 2. Manual schedule registration (person, date, time) surfaces waiting memory on schedule & now_items.
        future_date = '2026-12-20'
        r1 = create_schedule(
            a,
            title='민지와 점심',
            scheduled_date=future_date,
            start_time='12:30',
            people=['민지'],
            request_id='sch-create-1',
        )
        assert r1.status_code == 200, r1.text
        sch1 = r1.json()['schedule']
        assert sch1['source'] == 'local_schedule'
        assert sch1['status'] == 'active'

        s1 = state(a)
        assert s1['waiting_items'] == []
        assert [m['memory_id'] for m in s1['now_items']] == [memory['id']]
        assert s1['now_items'][0]['reconnected'] is False
        assert len(s1['schedules']) == 1
        assert s1['schedules'][0]['id'] == sch1['id']
        assert s1['schedules'][0]['start_time'] == '12:30'
        assert [m['memory_id'] for m in s1['schedules'][0]['linked_memories']] == [memory['id']]

        # 3. Canceling the schedule keeps the memory and returns it to waiting_items.
        rc = a.post(
            '/api/schedules/cancel',
            json={'context_id': sch1['id'], 'expected_revision': sch1['revision'], 'request_id': 'sch-cancel-1'},
            headers=headers(a),
        )
        assert rc.status_code == 200, rc.text
        assert rc.json()['schedule']['status'] == 'canceled'

        s2 = state(a)
        assert s2['schedules'] == []
        assert s2['now_items'] == []
        assert [m['memory_id'] for m in s2['waiting_items']] == [memory['id']]
        assert s2['waiting_items'][0]['had_canceled_meeting'] is True

        # 4. Creating a next schedule for the same person reconnects the exact same memory ID.
        r2 = create_schedule(
            a,
            title='민지와 커피',
            scheduled_date='2026-12-22',
            start_time='16:00',
            people=['민지'],
            request_id='sch-create-2',
        )
        assert r2.status_code == 200, r2.text
        sch2 = r2.json()['schedule']

        s3 = state(a)
        assert s3['waiting_items'] == []
        assert [m['memory_id'] for m in s3['now_items']] == [memory['id']]
        assert s3['now_items'][0]['reconnected'] is True
        assert [m['memory_id'] for m in s3['schedules'][0]['linked_memories']] == [memory['id']]

        # 5. Completing the memory removes it and prevents resurfacing on future schedules.
        rdone = a.post(
            '/api/memories/complete',
            json={'memory_id': memory['id'], 'expected_revision': memory['revision'], 'request_id': 'mem-done-1'},
            headers=headers(a),
        )
        assert rdone.status_code == 200, rdone.text
        assert rdone.json()['memory']['status'] == 'completed'

        s4 = state(a)
        assert s4['now_items'] == []
        assert s4['waiting_items'] == []
        assert s4['schedules'][0]['linked_memories'] == []

        r3 = create_schedule(
            a,
            title='민지와 저녁',
            scheduled_date='2026-12-25',
            start_time='18:30',
            people=['민지'],
            request_id='sch-create-3',
        )
        assert r3.status_code == 200, r3.text
        s5 = state(a)
        assert s5['now_items'] == []
        assert s5['waiting_items'] == []
        assert all(s['linked_memories'] == [] for s in s5['schedules'])
        assert provider.profile_calls == provider.mail_calls == 0


def test_schedule_update_and_revision_conflict(home):
    app, _, _, _ = home
    with client(app) as a:
        login(a, 'a')
        memory = save_memory(a, '민지 만나면 우산 돌려줄래', 'mem-upd-1')
        sch = create_schedule(
            a,
            title='민지 약속',
            scheduled_date='2026-12-21',
            start_time='14:00',
            people=['민지'],
            request_id='sch-upd-create',
        ).json()['schedule']

        # Remove person from schedule -> memory returns to waiting without deletion.
        ru = a.post(
            '/api/schedules/update',
            json={
                'context_id': sch['id'],
                'expected_revision': 1,
                'schedule': {
                    'title': '혼자 일정',
                    'scheduled_date': '2026-12-21',
                    'start_time': '15:00',
                    'people': [],
                },
                'request_id': 'sch-upd-1',
            },
            headers=headers(a),
        )
        assert ru.status_code == 200, ru.text
        assert ru.json()['schedule']['revision'] == 2

        # Stale revision fails with 409.
        stale = a.post(
            '/api/schedules/update',
            json={
                'context_id': sch['id'],
                'expected_revision': 1,
                'schedule': {
                    'title': '오래된 수정',
                    'scheduled_date': '2026-12-21',
                    'start_time': '15:00',
                    'people': [],
                },
                'request_id': 'sch-upd-stale',
            },
            headers=headers(a),
        )
        assert stale.status_code == 409
        assert stale.json() == {'error': 'revision_conflict'}

        s = state(a)
        assert [m['memory_id'] for m in s['waiting_items']] == [memory['id']]
        assert s['schedules'][0]['linked_memories'] == []


def test_synthetic_ab_account_isolation_for_schedules_and_completion(home):
    app, _, _, _ = home
    with client(app) as a, client(app) as b:
        login(a, 'a')
        login(b, 'b')

        mem_a = save_memory(a, '민지 만나면 우산 돌려줄래', 'a-mem-1')
        sch_a = create_schedule(
            a,
            title='A의 민지 약속',
            scheduled_date='2026-12-24',
            start_time='11:00',
            people=['민지'],
            request_id='a-sch-1',
        ).json()['schedule']

        # Account B cannot see Account A's memory or schedule.
        sb0 = state(b)
        assert sb0['schedules'] == []
        assert sb0['now_items'] == []
        assert sb0['waiting_items'] == []

        # Account B creating a schedule with the same person does NOT attach Account A's memory.
        rb_sch = create_schedule(
            b,
            title='B의 민지 약속',
            scheduled_date='2026-12-24',
            start_time='11:00',
            people=['민지'],
            request_id='b-sch-1',
        )
        assert rb_sch.status_code == 200
        sb1 = state(b)
        assert len(sb1['schedules']) == 1
        assert sb1['schedules'][0]['linked_memories'] == []
        assert sb1['now_items'] == []

        # Account B cannot update or cancel Account A's schedule, nor complete Account A's memory.
        b_upd = b.post(
            '/api/schedules/update',
            json={
                'context_id': sch_a['id'],
                'expected_revision': sch_a['revision'],
                'schedule': {
                    'title': '탈취 시도',
                    'scheduled_date': '2026-12-24',
                    'start_time': '11:00',
                    'people': [],
                },
                'request_id': 'b-hijack-upd',
            },
            headers=headers(b),
        )
        assert b_upd.status_code == 400 and b_upd.json() == {'error': 'not_found'}

        b_cancel = b.post(
            '/api/schedules/cancel',
            json={
                'context_id': sch_a['id'],
                'expected_revision': sch_a['revision'],
                'request_id': 'b-hijack-cancel',
            },
            headers=headers(b),
        )
        assert b_cancel.status_code == 400 and b_cancel.json() == {'error': 'not_found'}

        b_complete = b.post(
            '/api/memories/complete',
            json={
                'memory_id': mem_a['id'],
                'expected_revision': mem_a['revision'],
                'request_id': 'b-hijack-complete',
            },
            headers=headers(b),
        )
        assert b_complete.status_code == 400 and b_complete.json() == {'error': 'not_found'}

        # Account A's schedule and linked memory remain untouched.
        sa = state(a)
        assert len(sa['schedules']) == 1
        assert sa['schedules'][0]['id'] == sch_a['id']
        assert sa['schedules'][0]['title'] == 'A의 민지 약속'
        assert [m['memory_id'] for m in sa['now_items']] == [mem_a['id']]


@pytest.mark.parametrize('field', ['user_id', 'google_sub', 'principal', 'account_id'])
def test_schedule_and_complete_reject_client_owner_fields(home, field):
    app, _, _, _ = home
    with client(app) as a:
        login(a, 'a')
        h = headers(a)
        r_sch = a.post(
            '/api/schedules',
            json={
                'schedule': {
                    'title': '민지 약속',
                    'scheduled_date': '2026-12-24',
                    'start_time': '11:00',
                    'people': ['민지'],
                },
                'request_id': 'bad-owner-1',
                field: 'local-web-demo-user',
            },
            headers=h,
        )
        assert r_sch.status_code == 422

        r_cancel = a.post(
            '/api/schedules/cancel',
            json={
                'context_id': 'ctx-1',
                'expected_revision': 1,
                'request_id': 'bad-owner-2',
                field: 'local-web-demo-user',
            },
            headers=h,
        )
        assert r_cancel.status_code == 422

        r_comp = a.post(
            '/api/memories/complete',
            json={
                'memory_id': 'mem-1',
                'expected_revision': 1,
                'request_id': 'bad-owner-3',
                field: 'local-web-demo-user',
            },
            headers=h,
        )
        assert r_comp.status_code == 422


def test_session_csrf_view_and_unintegrated_routes_still_enforced(home):
    app, _, _, _ = home
    with client(app) as a:
        login(a, 'a')
        old_h = headers(a)
        # Missing CSRF/View rejected
        assert a.post(
            '/api/schedules',
            json={
                'schedule': {'title': '민지 약속', 'scheduled_date': '2026-12-24', 'people': ['민지']},
                'request_id': 'no-csrf',
            },
        ).status_code == 403

        # Unintegrated routes remain blocked with 403
        for blocked in ('/api/notices/refresh', '/api/notices/ack', '/api/meetings', '/api/meetings/cancel', '/mcp'):
            assert a.post(blocked, json={}, headers=old_h).status_code == 403

        # Switching account invalidates old view/CSRF headers
        login(a, 'b')
        assert a.post(
            '/api/schedules',
            json={
                'schedule': {'title': 'stale', 'scheduled_date': '2026-12-24', 'people': ['민지']},
                'request_id': 'stale-view',
            },
            headers=old_h,
        ).status_code == 403
