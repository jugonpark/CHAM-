"""Synthetic accounts/SQLite only. Browser entry -> existing draft/save/read flow."""
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from cham.google_account import Config, MockProvider, create_app
from cham.models import ChamError
from cham.web_mvp import WebMvpController
from test_google_account import BASE, init, begin, approve


@pytest.fixture
def home(tmp_path):
    now = [time.time()]
    provider = MockProvider('synthetic-client', clock=lambda: now[0])
    path = tmp_path / 'only-synthetic.sqlite3'
    app = create_app(Config(base_url=BASE, client_id='synthetic-client'), provider, path,
                     clock=lambda: now[0], home_enabled=True)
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


def draft(c):
    result = c.post('/api/propose', json={'utterance': '민지 만나면 우산 돌려줄래'}, headers=headers(c))
    assert result.status_code == 200, result.text
    return result.json()['proposals'][0]


def save(c, proposal, request_id='synthetic-save-1', **kwargs):
    return c.post('/api/memories/confirm', json={
        'proposal': proposal, 'approved': True, 'request_id': request_id, **kwargs}, headers=headers(c))


def state(c):
    result = c.get('/api/state', headers=headers(c))
    assert result.status_code == 200, result.text
    return result.json()


def test_main_capture_confirmation_reload_account_isolation_without_gmail(home):
    app, provider, path, _ = home
    with client(app) as a, client(app) as b:
        login(a)
        page = a.get('/')
        assert 'utteranceInput' in page.text and 'confirmDraftBtn' in page.text
        assert '/account' in page.text and 'google-home-' in page.text
        proposal = draft(a)
        assert state(a)['waiting_items'] == []
        assert save(a, proposal, 'reject-1', approved=False).status_code == 200
        assert state(a)['waiting_items'] == []
        assert save(a, proposal).status_code == 200
        assert save(a, proposal).status_code == 200
        assert len(state(a)['waiting_items']) == 1
        assert '우산' in state(a)['waiting_items'][0]['action']
        assert a.get('/').status_code == 200
        login(a)  # New cookie/session; same verified sub reads same persistent memory.
        assert len(state(a)['waiting_items']) == 1
        login(b, 'b')
        assert state(b)['waiting_items'] == []
        assert b.get('/api/cham/memories?user_id=local-web-demo-user').json() == {'memories': []}
        assert provider.profile_calls == provider.mail_calls == 0
        assert a.get('/api/account').json()['gmail_status'] == 'not_checked'


def test_cross_account_draft_stale_view_and_tampered_proposal_rejected(home):
    app, _, _, _ = home
    with client(app) as a, client(app) as b:
        login(a); old_headers = headers(a); proposal = draft(a)
        login(b, 'b')
        assert save(b, proposal).status_code == 409
        changed = {**proposal, 'action': 'tampered'}
        assert save(a, changed).status_code == 409
        login(a, 'b')  # Cookie changed while old page is still open.
        assert a.get('/api/state', headers=old_headers).status_code == 409
        assert a.post('/api/memories/confirm', json={'proposal': proposal, 'approved': True,
                      'request_id': 'stale'}, headers=old_headers).status_code == 403
        assert state(a)['waiting_items'] == []


@pytest.mark.parametrize('field', ['user_id', 'google_sub', 'principal', 'account_id'])
def test_client_account_identity_cannot_choose_owner(home, field):
    app, _, _, _ = home
    with client(app) as c:
        login(c); proposal = draft(c)
        assert save(c, proposal, **{field: 'local-web-demo-user'}).status_code == 422
        assert c.post('/api/propose', json={'utterance': '민지 만나면 우산 돌려줄래', field: 'a'},
                      headers=headers(c)).status_code == 422
        assert state(c)['waiting_items'] == []


@pytest.mark.parametrize('path', ['/api/state', '/api/propose', '/api/memories/confirm',
    '/api/meetings', '/api/meetings/cancel', '/api/memories/complete', '/api/schedules',
    '/api/schedules/update', '/api/schedules/cancel', '/api/notices/refresh', '/api/notices/ack',
    '/api/agent/chat', '/api/cham/memories', '/mcp'])
def test_logout_and_legacy_routes_cannot_bypass_session(home, path):
    app, _, _, _ = home
    with client(app) as c:
        login(c)
        h = headers(c)
        info = c.get('/api/account').json()
        assert c.post('/auth/logout', json={'csrf': info['csrf']}, headers=h).status_code == 200
        method = 'GET' if path in ('/api/state', '/api/cham/memories') else 'POST'
        response = c.request(method, path, json={} if method == 'POST' else None, headers=h)
        assert response.status_code == 401, (path, response.text)


def test_strict_approval_csrf_view_expiry_and_disabled_features(home):
    app, _, _, now = home
    with client(app) as c:
        login(c); proposal = draft(c)
        assert save(c, proposal, approved='false').status_code == 422
        for h in ({}, {**headers(c), 'Origin': 'https://attacker.invalid'},
                  {**headers(c), 'X-CHAM-CSRF': 'wrong'}):
            assert c.post('/api/propose', json={'utterance': '민지 만나면 우산 돌려줄래'}, headers=h).status_code in (403,409)
        assert c.get('/api/state').status_code == 409
        for path in ('/api/notices/refresh', '/api/notices/ack', '/api/meetings', '/api/meetings/cancel', '/mcp'):
            assert c.post(path, json={}, headers=headers(c)).status_code == 403
        now[0] += 1201
        assert c.get('/api/state', headers={'X-CHAM-View': 'expired'}).status_code == 401


def test_legacy_synthetic_local_rows_preserved_and_mode_is_opt_in(home):
    app, _, path, _ = home
    local = WebMvpController(path)
    p = local.propose({'utterance': '민수 만나면 책 돌려줄래'})['proposals'][0]
    local.confirm_memory({'proposal': p, 'approved': True, 'request_id': 'local-synthetic'})
    before = local.get_home_state()
    with client(app) as c:
        login(c)
        assert state(c)['waiting_items'] == []
        assert save(c, draft(c)).status_code == 200
    assert local.get_home_state() == before
    other = create_app(Config(base_url=BASE, client_id='synthetic-client'), MockProvider('synthetic-client'), path)
    with client(other) as c:
        login(c)
        assert 'utteranceInput' not in c.get('/').text
        assert c.post('/api/propose', json={}).status_code == 404


def test_restarted_server_requires_login_but_memory_persists(home):
    app, provider, path, now = home
    with client(app) as c:
        login(c); assert save(c, draft(c)).status_code == 200
        old_cookies = dict(c.cookies)
    restarted = create_app(Config(base_url=BASE, client_id='synthetic-client'), provider, path,
                           clock=lambda: now[0], home_enabled=True)
    with client(restarted) as c:
        c.cookies.update(old_cookies)
        assert c.get('/api/state').status_code == 401
        login(c)
        assert len(state(c)['waiting_items']) == 1


def test_parallel_same_request_creates_one_memory(home):
    app, _, _, _ = home
    with client(app) as c:
        login(c); proposal = draft(c)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: save(c, proposal), range(2)))
        assert [r.status_code for r in results] == [200, 200]
        assert len(state(c)['waiting_items']) == 1


def test_storage_failure_is_503_and_same_request_retry_is_safe(home, monkeypatch):
    app, _, _, _ = home
    original = WebMvpController.confirm_memory
    attempts = [0]
    def fail_once(self, payload):
        attempts[0] += 1
        if attempts[0] == 1: raise ChamError('storage_busy')
        return original(self, payload)
    with client(app) as c:
        login(c); proposal = draft(c)
        monkeypatch.setattr(WebMvpController, 'confirm_memory', fail_once)
        result = save(c, proposal)
        assert result.status_code == 503
        assert result.json() == {'error': 'storage_busy'}
        assert save(c, proposal).status_code == 200
        assert len(state(c)['waiting_items']) == 1


def test_home_scope_ui_and_account_navigation_are_explicit(home):
    app, _, _, _ = home
    with client(app) as c:
        login(c)
        html = c.get('/').text
        assert '일정 연결은 아직 지원하지 않아요' not in html
        assert "'cham-pending-writes-v3'" not in html
        assert "doneBtn.dataset.action = 'complete-memory'" in html
        assert 'nonce=' in html
        assert 'href="/"' in c.get('/account').text


def test_isolated_home_cookie_does_not_replace_other_loopback_port_session(home, tmp_path):
    app, _, _, _ = home
    other_base = 'http://127.0.0.1:53648'
    other = create_app(Config(base_url=other_base, client_id='synthetic-client'), MockProvider('synthetic-client'),
                       tmp_path/'other-synthetic.sqlite3', home_enabled=True)
    with client(app) as c:
        login(c)
        before = dict(c.cookies)
        with TestClient(other, base_url=other_base) as d:
            d.cookies.update(c.cookies)
            assert d.get('/').status_code == 200
            after = dict(d.cookies)
        assert all(after.get(key) == value for key, value in before.items())
        assert len(after) == len(before) + 1
        c.cookies.update(after)
        assert c.get('/api/account').json()['logged_in']
