import json
import threading
import urllib.error
import urllib.request
from datetime import datetime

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


def test_unmatched_active_sample_meeting_is_listed_and_cancelable_preventing_stale_match(tmp_path):
    """Reproduces Phase 2C defect:
    1. Save a memory for 민지.
    2. Add an unmatched sample meeting for 민수 (with no time -> 미정).
    3. Verify 민수 meeting appears in `active_meetings` and UI includes `activeMeetingsList`.
    4. Cancel the unmatched 민수 meeting using existing `/api/meetings/cancel`.
    5. Later save a memory for 민수 -> must NOT match the canceled stale meeting (stays waiting).
    6. Verify 민지 memory was never touched or completed by canceling 민수 meeting.
    """
    server, thread, base_url = _start_server(tmp_path / 'phase2c.sqlite3')
    try:
        with urllib.request.urlopen(f'{base_url}/', timeout=5) as resp:
            html = resp.read().decode('utf-8')
        assert 'activeMeetingsList' in html
        assert 'innerHTML' not in html

        # 1. Save memory for 민지
        _, prop_minji = _http_json(base_url, 'POST', '/api/propose', {'utterance': '민수 만나면 책 돌려줘야지'})
        _, saved_minji = _http_json(
            base_url,
            'POST',
            '/api/memories/confirm',
            {
                'proposal': prop_minji['proposals'][0],
                'approved': True,
                'edited_person_id': '민지',
                'request_id': 'p2c-save-minji',
            },
        )
        minji_mem_id = saved_minji['memory']['id']

        # 2. Add unmatched sample meeting for 민수 (starts_at omitted -> 시각 미정)
        st, _ = _http_json(
            base_url,
            'POST',
            '/api/meetings',
            {'person': '민수', 'starts_at': None, 'request_id': 'p2c-meet-minsu-unmatched'},
        )
        assert st == 200

        # 3. Unmatched 민수 meeting MUST be visible in state.active_meetings
        _, state1 = _http_json(base_url, 'GET', '/api/state')
        assert 'active_meetings' in state1
        assert len(state1['active_meetings']) == 1
        minsu_ctx = state1['active_meetings'][0]
        assert minsu_ctx['people'] == ['민수']
        assert minsu_ctx['starts_at_kst'] is None
        assert minsu_ctx['matched_count'] == 0
        assert state1['now_items'] == []
        assert [m['memory_id'] for m in state1['waiting_items']] == [minji_mem_id]

        # 4. Cancel the unmatched 민수 meeting via existing cancel endpoint
        st, _ = _http_json(
            base_url,
            'POST',
            '/api/meetings/cancel',
            {
                'context_id': minsu_ctx['context_id'],
                'expected_revision': minsu_ctx['context_revision'],
                'request_id': 'p2c-cancel-minsu-unmatched',
            },
        )
        assert st == 200

        _, state2 = _http_json(base_url, 'GET', '/api/state')
        assert state2['active_meetings'] == []
        # 민지 memory remains untouched in waiting_items
        assert [m['memory_id'] for m in state2['waiting_items']] == [minji_mem_id]

        # 5. Later save a memory for 민수 -> stale canceled meeting must NOT match it
        _, prop_minsu = _http_json(base_url, 'POST', '/api/propose', {'utterance': '민수 만나면 우산 돌려줘야지'})
        _, saved_minsu = _http_json(
            base_url,
            'POST',
            '/api/memories/confirm',
            {
                'proposal': prop_minsu['proposals'][0],
                'approved': True,
                'request_id': 'p2c-save-minsu',
            },
        )
        minsu_mem_id = saved_minsu['memory']['id']

        _, state3 = _http_json(base_url, 'GET', '/api/state')
        assert state3['now_items'] == []
        assert {m['memory_id'] for m in state3['waiting_items']} == {minji_mem_id, minsu_mem_id}
    finally:
        _stop_server(server, thread)


def test_canceling_one_of_two_meetings_from_active_list_preserves_match_and_completed_stays_hidden(tmp_path):
    """Ensures existing invariants remain intact when canceling via active_meetings."""
    server, thread, base_url = _start_server(tmp_path / 'phase2c_invariants.sqlite3')
    try:
        _, prop = _http_json(base_url, 'POST', '/api/propose', {'utterance': '민수 만나면 책 돌려줘야지'})
        _, saved = _http_json(
            base_url,
            'POST',
            '/api/memories/confirm',
            {'proposal': prop['proposals'][0], 'approved': True, 'request_id': 'p2c-inv-save'},
        )
        mem_id = saved['memory']['id']

        _http_json(
            base_url,
            'POST',
            '/api/meetings',
            {'person': '민수', 'starts_at': '2026-12-10T12:00:00+09:00', 'request_id': 'p2c-inv-m1'},
        )
        _http_json(
            base_url,
            'POST',
            '/api/meetings',
            {'person': '민수', 'starts_at': '2026-12-10T18:00:00+09:00', 'request_id': 'p2c-inv-m2'},
        )

        _, s1 = _http_json(base_url, 'GET', '/api/state')
        assert len(s1['active_meetings']) == 2
        assert all(m['matched_count'] == 1 for m in s1['active_meetings'])
        assert [i['memory_id'] for i in s1['now_items']] == [mem_id]

        # Cancel 1st meeting -> 2nd meeting still keeps memory in now_items
        first = s1['active_meetings'][0]
        _http_json(
            base_url,
            'POST',
            '/api/meetings/cancel',
            {
                'context_id': first['context_id'],
                'expected_revision': first['context_revision'],
                'request_id': 'p2c-inv-c1',
            },
        )
        _, s2 = _http_json(base_url, 'GET', '/api/state')
        assert len(s2['active_meetings']) == 1
        assert [i['memory_id'] for i in s2['now_items']] == [mem_id]
        assert s2['waiting_items'] == []

        # Cancel 2nd (last) meeting -> memory moves to waiting_items
        second = s2['active_meetings'][0]
        _http_json(
            base_url,
            'POST',
            '/api/meetings/cancel',
            {
                'context_id': second['context_id'],
                'expected_revision': second['context_revision'],
                'request_id': 'p2c-inv-c2',
            },
        )
        _, s3 = _http_json(base_url, 'GET', '/api/state')
        assert s3['active_meetings'] == []
        assert s3['now_items'] == []
        assert [i['memory_id'] for i in s3['waiting_items']] == [mem_id]

        # Re-add meeting, complete memory -> meeting stays visible in active_meetings (matched_count=0),
        # while completed memory remains excluded from both now_items and waiting_items
        _http_json(
            base_url,
            'POST',
            '/api/meetings',
            {'person': '민수', 'starts_at': '2026-12-11T15:00:00+09:00', 'request_id': 'p2c-inv-m3'},
        )
        _, s4 = _http_json(base_url, 'GET', '/api/state')
        mem_rev = s4['now_items'][0]['memory_revision']
        _http_json(
            base_url,
            'POST',
            '/api/memories/complete',
            {'memory_id': mem_id, 'expected_revision': mem_rev, 'request_id': 'p2c-inv-done'},
        )
        _, s5 = _http_json(base_url, 'GET', '/api/state')
        assert s5['now_items'] == []
        assert s5['waiting_items'] == []
        assert len(s5['active_meetings']) == 1
        assert s5['active_meetings'][0]['matched_count'] == 0
    finally:
        _stop_server(server, thread)
