import json
import threading
import urllib.error
import urllib.request
from datetime import datetime

import pytest

from cham.korean_extractor import KST


REF_NOW = datetime(2026, 12, 10, 10, 0, tzinfo=KST)


def _http_json(base_url: str, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None
    headers = {'Content-Type': 'application/json; charset=utf-8'} if data is not None else {}
    req = urllib.request.Request(f'{base_url}{path}', data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode('utf-8'))


def _start_server(db_path):
    from cham.web_mvp import create_web_server

    server = create_web_server(db_path=db_path, host='127.0.0.1', port=0, clock=lambda: REF_NOW)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f'http://127.0.0.1:{port}'


def _stop_server(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=3)


def test_non_loopback_host_is_rejected(tmp_path):
    from cham.web_mvp import create_web_server

    with pytest.raises(ValueError, match='127.0.0.1'):
        create_web_server(db_path=tmp_path / 'demo.sqlite3', host='0.0.0.0', port=0)


def test_full_web_lifecycle_mutual_exclusion_dedup_and_restart(tmp_path):
    db_path = tmp_path / 'web_demo.sqlite3'
    server, thread, base_url = _start_server(db_path)
    try:
        # 0. HTML page serves mobile-first UI with explicit virtual/no-push notice
        with urllib.request.urlopen(f'{base_url}/', timeout=5) as resp:
            assert resp.status == 200
            html = resp.read().decode('utf-8')
        assert 'viewport' in html
        assert '실제 알림 아님' in html or '가상 테스트용' in html
        assert '샘플 약속 추가' in html

        # 1. Propose utterance -> grounded unconfirmed draft, 0 DB writes
        st, prop_res = _http_json(base_url, 'POST', '/api/propose', {'utterance': '민수 만나면 책 돌려줘야지'})
        assert st == 200
        assert prop_res['abstained'] is False
        assert len(prop_res['proposals']) == 1
        proposal = prop_res['proposals'][0]
        assert proposal['draft']['confirmed'] is False
        assert proposal['draft']['deadline'] is None
        assert any(ev['field'] == 'person' and ev['value'] == '민수' for ev in proposal['evidence'])

        _, state0 = _http_json(base_url, 'GET', '/api/state')
        assert state0['now_items'] == []
        assert state0['waiting_items'] == []

        # 2. Reject confirmation -> still 0 DB writes
        st, rej = _http_json(
            base_url,
            'POST',
            '/api/memories/confirm',
            {'proposal': proposal, 'approved': False, 'request_id': 'req-reject-1'},
        )
        assert st == 200
        assert rej['saved'] is False
        _, state_after_rej = _http_json(base_url, 'GET', '/api/state')
        assert state_after_rej['waiting_items'] == []

        # 3. Confirm & save -> appears ONLY in waiting_items (1), NOT now_items (0)
        st, saved = _http_json(
            base_url,
            'POST',
            '/api/memories/confirm',
            {'proposal': proposal, 'approved': True, 'request_id': 'req-save-1'},
        )
        assert st == 200
        assert saved['saved'] is True
        mem_id = saved['memory']['id']
        assert saved['memory']['deadline'] is None

        _, state1 = _http_json(base_url, 'GET', '/api/state')
        assert state1['now_items'] == []
        assert [item['memory_id'] for item in state1['waiting_items']] == [mem_id]

        # 4. Add first Minsu sample meeting -> moves to now_items (1), removed from waiting_items (0)
        st, m1 = _http_json(
            base_url,
            'POST',
            '/api/meetings',
            {'person': '민수', 'starts_at': '2026-12-10T12:00:00+09:00', 'request_id': 'req-m1'},
        )
        assert st == 200
        ctx1_id = m1['context']['id']
        ctx1_rev = m1['context']['revision']

        _, state2 = _http_json(base_url, 'GET', '/api/state')
        assert [item['memory_id'] for item in state2['now_items']] == [mem_id]
        assert state2['waiting_items'] == []
        assert '책' in state2['now_items'][0]['prep_items']
        assert len(state2['now_items'][0]['matched_contexts']) == 1

        # 5. Add duplicate active Minsu meeting -> SAME memory_id still appears ONCE in now_items
        st, m2 = _http_json(
            base_url,
            'POST',
            '/api/meetings',
            {'person': '민수', 'starts_at': '2026-12-10T18:00:00+09:00', 'request_id': 'req-m2'},
        )
        assert st == 200
        ctx2_id = m2['context']['id']
        ctx2_rev = m2['context']['revision']

        _, state_dup = _http_json(base_url, 'GET', '/api/state')
        assert [item['memory_id'] for item in state_dup['now_items']] == [mem_id]
        assert state_dup['waiting_items'] == []
        assert len(state_dup['now_items'][0]['matched_contexts']) == 2

        # 6. Cancel first meeting -> still matched by second meeting
        st, _ = _http_json(
            base_url,
            'POST',
            '/api/meetings/cancel',
            {'context_id': ctx1_id, 'expected_revision': ctx1_rev, 'request_id': 'req-c1'},
        )
        assert st == 200
        _, state_c1 = _http_json(base_url, 'GET', '/api/state')
        assert [item['memory_id'] for item in state_c1['now_items']] == [mem_id]
        assert state_c1['waiting_items'] == []

        # 7. Cancel last valid meeting -> moves back to waiting_items (1), now_items (0)
        st, _ = _http_json(
            base_url,
            'POST',
            '/api/meetings/cancel',
            {'context_id': ctx2_id, 'expected_revision': ctx2_rev, 'request_id': 'req-c2'},
        )
        assert st == 200
        _, state_c2 = _http_json(base_url, 'GET', '/api/state')
        assert state_c2['now_items'] == []
        assert [item['memory_id'] for item in state_c2['waiting_items']] == [mem_id]
        assert state_c2['waiting_items'][0]['had_canceled_meeting'] is True

        # 8. Add new Minsu meeting -> re-matches SAME memory_id into now_items (reconnected=True)
        st, _ = _http_json(
            base_url,
            'POST',
            '/api/meetings',
            {'person': '민수', 'starts_at': '2026-12-11T15:00:00+09:00', 'request_id': 'req-m3'},
        )
        assert st == 200
        _, state_rematch = _http_json(base_url, 'GET', '/api/state')
        assert [item['memory_id'] for item in state_rematch['now_items']] == [mem_id]
        assert state_rematch['waiting_items'] == []
        assert state_rematch['now_items'][0]['reconnected'] is True
    finally:
        _stop_server(server, thread)

    # 9. Restart server on the SAME SQLite file -> state persists!
    server2, thread2, base_url2 = _start_server(db_path)
    try:
        _, state_restarted = _http_json(base_url2, 'GET', '/api/state')
        assert [item['memory_id'] for item in state_restarted['now_items']] == [mem_id]
        assert state_restarted['waiting_items'] == []
        mem_rev = state_restarted['now_items'][0]['memory_revision']

        # 10. Complete memory -> excluded from BOTH lists, no re-exposure on new meeting
        st, done = _http_json(
            base_url2,
            'POST',
            '/api/memories/complete',
            {'memory_id': mem_id, 'expected_revision': mem_rev, 'request_id': 'req-done-1'},
        )
        assert st == 200
        assert done['memory']['status'] == 'completed'

        _, _ = _http_json(
            base_url2,
            'POST',
            '/api/meetings',
            {'person': '민수', 'starts_at': '2026-12-12T11:00:00+09:00', 'request_id': 'req-m4'},
        )
        _, state_final = _http_json(base_url2, 'GET', '/api/state')
        assert state_final['now_items'] == []
        assert state_final['waiting_items'] == []
    finally:
        _stop_server(server2, thread2)


def test_edit_person_minsu_to_minji_matches_only_minji(tmp_path):
    server, thread, base_url = _start_server(tmp_path / 'minji.sqlite3')
    try:
        _, prop_res = _http_json(base_url, 'POST', '/api/propose', {'utterance': '민수 만나면 책 돌려줘야지'})
        proposal = prop_res['proposals'][0]

        st, saved = _http_json(
            base_url,
            'POST',
            '/api/memories/confirm',
            {
                'proposal': proposal,
                'approved': True,
                'edited_person_id': '민지',
                'request_id': 'req-minji-save',
            },
        )
        assert st == 200
        mem_id = saved['memory']['id']
        assert saved['memory']['trigger']['person_id'] == '민지'

        # Minsu sample meeting -> must NOT match
        _http_json(base_url, 'POST', '/api/meetings', {'person': '민수', 'request_id': 'req-minsu-ctx'})
        _, s1 = _http_json(base_url, 'GET', '/api/state')
        assert s1['now_items'] == []
        assert [item['memory_id'] for item in s1['waiting_items']] == [mem_id]

        # Minji sample meeting -> MUST match
        _http_json(base_url, 'POST', '/api/meetings', {'person': '민지', 'request_id': 'req-minji-ctx'})
        _, s2 = _http_json(base_url, 'GET', '/api/state')
        assert [item['memory_id'] for item in s2['now_items']] == [mem_id]
        assert s2['waiting_items'] == []
    finally:
        _stop_server(server, thread)


def test_untrusted_input_is_stored_as_text_and_ui_avoids_unsafe_innerhtml(tmp_path):
    server, thread, base_url = _start_server(tmp_path / 'xss.sqlite3')
    try:
        with urllib.request.urlopen(f'{base_url}/', timeout=5) as resp:
            html = resp.read().decode('utf-8')
        assert 'innerHTML' not in html

        _, prop_res = _http_json(base_url, 'POST', '/api/propose', {'utterance': '민수 만나면 책 돌려줘야지'})
        payload = '<img src=x onerror=alert(1)>'
        st, saved = _http_json(
            base_url,
            'POST',
            '/api/memories/confirm',
            {
                'proposal': prop_res['proposals'][0],
                'approved': True,
                'edited_action': payload,
                'request_id': 'req-xss',
            },
        )
        assert st == 200
        assert saved['memory']['action'] == payload
    finally:
        _stop_server(server, thread)
