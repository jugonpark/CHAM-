"""Synthetic HTTP tests. Run: python -B -m pytest -q tests/test_reminder_integration_http.py."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from cham.google_account import Config, MockProvider, create_app
from test_google_account import BASE, approve, begin, init

KST = ZoneInfo('Asia/Seoul')


def _ts(hour: int, minute: int = 0) -> float:
    return datetime(2026, 12, 12, hour, minute, tzinfo=KST).timestamp()


@pytest.fixture
def home(tmp_path):
    now = [_ts(14, 29)]
    # JWT verification keeps real wall-clock iat/exp checks; only business/session time is fake.
    provider = MockProvider('synthetic-client')
    path = tmp_path / 'http-reminder.sqlite3'
    app = create_app(
        Config(base_url=BASE, client_id='synthetic-client'),
        provider,
        path,
        clock=lambda: now[0],
        home_enabled=True,
    )
    return app, provider, path, now


def _client(app):
    return TestClient(app, base_url=BASE, follow_redirects=False)


def _login(c, choice='a'):
    init(c)
    _, values = begin(c, 'login')
    assert c.get(approve(c, values, choice)).status_code == 303
    return c.get('/api/account').json()


def _headers(c):
    info = c.get('/api/account').json()
    return {'Origin': BASE, 'X-CHAM-CSRF': info['csrf'], 'X-CHAM-View': info['view_scope']}


def test_http_single_server_clock_boundaries_ignore_url_params_and_logout_clears(home):
    app, _, _, now = home
    with _client(app) as a, _client(app) as b:
        _login(a, 'a')
        _login(b, 'b')

        prop = a.post('/api/propose', json={'utterance': '민지 만나면 우산 돌려줄래'}, headers=_headers(a)).json()['proposals'][0]
        assert a.post('/api/memories/confirm', json={'proposal': prop, 'approved': True, 'request_id': 'm1'}, headers=_headers(a)).status_code == 200
        assert a.post(
            '/api/schedules',
            json={
                'schedule': {'title': '민지와 만나기', 'scheduled_date': '2026-12-12', 'start_time': '15:00', 'people': ['민지']},
                'request_id': 's1',
            },
            headers=_headers(a),
        ).status_code == 200

        # 14:29 -> hidden even if client tries URL query spoofing (?now=14:30&user_id=...)
        now[0] = _ts(14, 29)
        r = a.get('/api/state?now=2026-12-12T14:30:00+09:00&user_id=other', headers=_headers(a))
        assert r.status_code == 200 and r.json()['briefing_reminder'] is None

        # 14:30 -> shown for A, hidden for B
        now[0] = _ts(14, 30)
        assert a.get('/api/state', headers=_headers(a)).json()['briefing_reminder']['start_time'] == '15:00'
        assert b.get('/api/state', headers=_headers(b)).json()['briefing_reminder'] is None

        # 15:00 -> ended (hidden)
        now[0] = _ts(15, 0)
        _login(a, 'a')  # The normal 20-minute session has expired; never relax its TTL.
        assert a.get('/api/state', headers=_headers(a)).json()['briefing_reminder'] is None

        # Logout blocks further /api/state reads (401)
        info = a.get('/api/account').json()
        h = _headers(a)
        assert a.post('/auth/logout', json={'csrf': info['csrf']}, headers=h).status_code == 200
        assert a.get('/api/state', headers=h).status_code == 401
