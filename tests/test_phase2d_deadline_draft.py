import json
import threading
import urllib.error
import urllib.request
from datetime import datetime

from cham.korean_extractor import KST


REF_NOW = datetime(2026, 12, 10, 10, 0, tzinfo=KST)  # 2026-12-10 (Thu) 10:00 KST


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


def test_date_only_draft_shows_korean_hint_time_undecided_and_saves_null_without_explicit_time(tmp_path):
    """Case 1: '민수 만나면 내일까지 책 돌려줘야지' -> date hint + 시간 미정, NO fake 09:00, NO ISO."""
    server, thread, base_url = _start_server(tmp_path / 'p2d_date_only.sqlite3')
    try:
        with urllib.request.urlopen(f'{base_url}/', timeout=5) as resp:
            html = resp.read().decode('utf-8')
        assert 'editDeadline' in html
        assert 'clearDeadlineBtn' in html
        assert '기한 지우기' in html
        assert 'innerHTML' not in html

        st, prop_res = _http_json(
            base_url,
            'POST',
            '/api/propose',
            {'utterance': '민수 만나면 내일까지 책 돌려줘야지'},
        )
        assert st == 200
        proposal = prop_res['proposals'][0]
        info = proposal['deadline_info']
        assert info['mode'] == 'date_only'
        assert info['date_hint_korean'] == '2026년 12월 11일 (금)'
        assert '시간 미정' in info['display_label']
        assert info['input_value'] == ''
        assert 'T' not in info['display_label']
        assert '09:00' not in info['display_label']
        assert '오전 9시' not in info['display_label']

        # Evidence lines for web UI must NOT show raw ISO or fake 09:00
        display_ev = proposal['display_evidence']
        assert any('2026년 12월 11일 (금)' in line and '시간 미정' in line for line in display_ev)
        assert all('T09:00' not in line and '+09:00' not in line for line in display_ev)

        # Save without choosing a time -> deadline MUST stay None (not arbitrary 09:00)
        st, saved = _http_json(
            base_url,
            'POST',
            '/api/memories/confirm',
            {'proposal': proposal, 'approved': True, 'request_id': 'p2d-date-only-save'},
        )
        assert st == 200
        assert saved['memory']['deadline'] is None

        _, state = _http_json(base_url, 'GET', '/api/state')
        assert len(state['waiting_items']) == 1
        assert state['waiting_items'][0]['deadline_kst'] is None
    finally:
        _stop_server(server, thread)


def test_explicit_time_draft_saves_korean_kst_and_can_be_cleared(tmp_path):
    """Case 2 (explicit time) & Case 3 (clear deadline) + re-query."""
    server, thread, base_url = _start_server(tmp_path / 'p2d_explicit_and_clear.sqlite3')
    try:
        st, prop_res = _http_json(
            base_url,
            'POST',
            '/api/propose',
            {'utterance': '민수 만나면 내일 오후 3시까지 책 돌려줘야지'},
        )
        assert st == 200
        proposal = prop_res['proposals'][0]
        info = proposal['deadline_info']
        assert info['mode'] == 'datetime'
        assert info['input_value'] == '2026-12-11T15:00'
        assert '2026년 12월 11일 (금)' in info['display_label']
        assert '오후 3시' in info['display_label']
        assert 'T' not in info['display_label']
        assert 'Z' not in info['display_label']

        # Case 2: Confirm with explicit time preserved
        st, saved = _http_json(
            base_url,
            'POST',
            '/api/memories/confirm',
            {'proposal': proposal, 'approved': True, 'request_id': 'p2d-time-save'},
        )
        assert st == 200
        assert saved['memory']['deadline'] is not None
        mem_id_time = saved['memory']['id']

        # Case 3: Confirm another draft with clear_deadline=True -> deadline is None
        st, saved_cleared = _http_json(
            base_url,
            'POST',
            '/api/memories/confirm',
            {
                'proposal': proposal,
                'approved': True,
                'clear_deadline': True,
                'request_id': 'p2d-time-clear',
            },
        )
        assert st == 200
        assert saved_cleared['memory']['deadline'] is None
        mem_id_cleared = saved_cleared['memory']['id']

        _, state = _http_json(base_url, 'GET', '/api/state')
        by_id = {item['memory_id']: item for item in state['waiting_items']}
        assert '2026년 12월 11일 (금)' in by_id[mem_id_time]['deadline_kst']
        assert '오후 3시' in by_id[mem_id_time]['deadline_kst']
        assert 'T' not in by_id[mem_id_time]['deadline_kst']
        assert by_id[mem_id_cleared]['deadline_kst'] is None
    finally:
        _stop_server(server, thread)


def test_user_explicitly_edits_deadline_on_date_only_draft_and_requeries(tmp_path):
    """Case 4: Date-only draft where user explicitly picks a datetime -> saved & shown in readable Korean KST."""
    server, thread, base_url = _start_server(tmp_path / 'p2d_user_edit.sqlite3')
    try:
        _, prop_res = _http_json(
            base_url,
            'POST',
            '/api/propose',
            {'utterance': '민수 만나면 내일까지 책 돌려줘야지'},
        )
        proposal = prop_res['proposals'][0]

        st, saved = _http_json(
            base_url,
            'POST',
            '/api/memories/confirm',
            {
                'proposal': proposal,
                'approved': True,
                'edited_deadline': '2026-12-12T14:30',
                'request_id': 'p2d-user-edit-deadline',
            },
        )
        assert st == 200
        assert saved['memory']['deadline'] is not None
        mem_id = saved['memory']['id']

        _, state = _http_json(base_url, 'GET', '/api/state')
        assert len(state['waiting_items']) == 1
        assert state['waiting_items'][0]['memory_id'] == mem_id
        kst_label = state['waiting_items'][0]['deadline_kst']
        assert '2026년 12월 12일 (토)' in kst_label
        assert '오후 2시 30분' in kst_label
        assert 'T' not in kst_label
    finally:
        _stop_server(server, thread)
