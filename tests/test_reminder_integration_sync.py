"""Socket-free regression tests for home briefing pre-meeting reminder projection.

Verifies:
- Single server clock boundaries: 14:29 hidden, 14:30 shown, 14:59 shown, 15:00 ended (hidden).
- Active schedules with linked pending memories only, at most 1 card.
- Schedule time edit, cancel (memory stays waiting), memory complete (never resurfaces).
- Synthetic A/B account isolation.
- Zero DB writes and zero new tables across repeated read-only `get_home_state()` calls.
- Rendered UI contains single inline briefing card, stale-state guard, logout cleanup, and no popup/push/innerHTML.
"""

import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from cham.google_account import principal_for
from cham.google_home import render_home
from cham.models import ChamError
from cham.storage import Storage
from cham.web_mvp import WebMvpController

KST = ZoneInfo('Asia/Seoul')


def _kst(hour: int, minute: int = 0, day: int = 12) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=KST)


def _ctrl(db_path, sub, clock_box):
    return WebMvpController(
        db_path,
        user_id=principal_for(sub).user_id,
        clock=lambda: clock_box[0],
    )


def _save_memory(ctrl, utterance='민지 만나면 우산 돌려줄래', request_id='mem-1'):
    prop = ctrl.propose({'utterance': utterance})['proposals'][0]
    return ctrl.confirm_memory({'proposal': prop, 'approved': True, 'request_id': request_id})['memory']


def _create_schedule(ctrl, *, title, start_time='15:00', people=None, scheduled_date='2026-12-12', request_id='sch-1'):
    return ctrl.create_schedule(
        {
            'schedule': {
                'title': title,
                'scheduled_date': scheduled_date,
                'start_time': start_time,
                'people': ['민지'] if people is None else people,
            },
            'request_id': request_id,
        }
    )['schedule']


def test_clock_boundaries_1429_hidden_1430_shown_1500_ended_and_max_one_card(tmp_path):
    db = tmp_path / 'clock-bounds.sqlite3'
    now = [_kst(14, 0)]
    ctrl = _ctrl(db, 'synthetic-sub-a', now)

    mem1 = _save_memory(ctrl, '민지 만나면 우산 돌려줄래', 'mem-1')
    _save_memory(ctrl, '민수 만나면 책 돌려줄래', 'mem-2')
    sch1 = _create_schedule(ctrl, title='민지와 만나기', start_time='15:00', people=['민지'], request_id='sch-1')
    # Second due schedule slightly later (15:10) -> still at most 1 card (earliest starts_at wins).
    _create_schedule(ctrl, title='민수와 커피', start_time='15:10', people=['민수'], request_id='sch-2')
    # Solo schedule without linked pending memory -> never surfaces as briefing card.
    _create_schedule(ctrl, title='혼자 산책', start_time='14:40', people=[], request_id='sch-solo')

    # 14:29 -> hidden (before 30m window for 15:00; solo 14:40 has no pending memory)
    now[0] = _kst(14, 29)
    assert ctrl.get_home_state()['briefing_reminder'] is None

    # 14:30 -> shown (single card, earliest linked schedule: 15:00 민지)
    now[0] = _kst(14, 30)
    card = ctrl.get_home_state()['briefing_reminder']
    assert card is not None
    assert card['context_id'] == sch1['id']
    assert card['title'] == '민지와 만나기'
    assert card['start_time'] == '15:00'
    assert card['minutes_until_start'] == 30
    assert [m['memory_id'] for m in card['linked_memories']] == [mem1['id']]

    # 14:59 -> still shown (just before start)
    now[0] = _kst(14, 59)
    card_59 = ctrl.get_home_state()['briefing_reminder']
    assert card_59 is not None and card_59['context_id'] == sch1['id']
    assert card_59['minutes_until_start'] == 1

    # 15:00 -> 15:00 meeting ended/started, falls over to next due linked meeting (15:10) until 15:10
    now[0] = _kst(15, 0)
    card_1500 = ctrl.get_home_state()['briefing_reminder']
    assert card_1500 is not None and card_1500['context_id'] != sch1['id']

    # 15:10 -> both ended -> hidden
    now[0] = _kst(15, 10)
    assert ctrl.get_home_state()['briefing_reminder'] is None


def test_reschedule_cancel_and_complete_hide_card_and_preserve_memory_rules(tmp_path):
    db = tmp_path / 'transitions.sqlite3'
    now = [_kst(14, 30)]
    ctrl = _ctrl(db, 'synthetic-sub-a', now)

    mem = _save_memory(ctrl, '민지 만나면 우산 돌려줄래', 'mem-1')
    sch = _create_schedule(ctrl, title='민지와 만나기', start_time='15:00', people=['민지'], request_id='sch-1')
    assert ctrl.get_home_state()['briefing_reminder']['context_id'] == sch['id']

    # 1. Reschedule 15:00 -> 17:00 hides card at 14:30 and surfaces new generation at 16:30.
    updated = ctrl.update_schedule(
        {
            'context_id': sch['id'],
            'expected_revision': sch['revision'],
            'schedule': {
                'title': '민지와 만나기',
                'scheduled_date': '2026-12-12',
                'start_time': '17:00',
                'people': ['민지'],
            },
            'request_id': 'sch-edit-1',
        }
    )['schedule']
    assert ctrl.get_home_state()['briefing_reminder'] is None

    now[0] = _kst(16, 30)
    card2 = ctrl.get_home_state()['briefing_reminder']
    assert card2 is not None
    assert card2['reminder_generation'] == 2
    assert card2['start_time'] == '17:00'

    # 2. Cancel hides card and returns memory to waiting_items (not deleted).
    ctrl.cancel_schedule(
        {
            'context_id': updated['id'],
            'expected_revision': updated['revision'],
            'request_id': 'sch-cancel-1',
        }
    )
    after_cancel = ctrl.get_home_state()
    assert after_cancel['briefing_reminder'] is None
    assert [m['memory_id'] for m in after_cancel['waiting_items']] == [mem['id']]
    assert after_cancel['waiting_items'][0]['had_canceled_meeting'] is True

    # 3. Reconnect with a new schedule at 17:00 -> card appears again, then complete hides forever.
    _create_schedule(ctrl, title='민지와 다시 약속', start_time='17:00', people=['민지'], request_id='sch-2')
    assert ctrl.get_home_state()['briefing_reminder'] is not None

    ctrl.complete_memory(
        {
            'memory_id': mem['id'],
            'expected_revision': mem['revision'],
            'request_id': 'mem-done-1',
        }
    )
    after_done = ctrl.get_home_state()
    assert after_done['briefing_reminder'] is None
    assert after_done['waiting_items'] == []
    assert after_done['now_items'] == []

    # Even a new schedule at 17:00 does not resurface the completed memory.
    _create_schedule(ctrl, title='민지와 또 약속', start_time='17:00', people=['민지'], request_id='sch-3')
    assert ctrl.get_home_state()['briefing_reminder'] is None


def test_synthetic_ab_isolation_and_repeated_reads_perform_zero_db_writes(tmp_path, monkeypatch):
    db = tmp_path / 'isolation-readonly.sqlite3'
    now = [_kst(14, 30)]
    ctrl_a = _ctrl(db, 'synthetic-sub-a', now)
    ctrl_b = _ctrl(db, 'synthetic-sub-b', now)

    mem_a = _save_memory(ctrl_a, '민지 만나면 우산 돌려줄래', 'a-mem-1')
    sch_a = _create_schedule(ctrl_a, title='A의 민지 약속', start_time='15:00', people=['민지'], request_id='a-sch-1')
    # B also creates a 15:00 meeting with 민지, but has no pending memory of its own.
    _create_schedule(ctrl_b, title='B의 민지 약속', start_time='15:00', people=['민지'], request_id='b-sch-1')

    # Instrument Storage.transaction to fail if any write=True transaction occurs during reads.
    write_calls = []
    original_tx = Storage.transaction

    def guarded_tx(self, *, write=False):
        if write:
            write_calls.append(True)
        return original_tx(self, write=write)

    monkeypatch.setattr(Storage, 'transaction', guarded_tx)

    def db_snapshot():
        with sqlite3.connect(db) as conn:
            tables = sorted(r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"))
            counts = {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
            return tables, counts

    tables_before, counts_before = db_snapshot()

    # Repeated reads for both accounts A and B perform zero writes.
    for _ in range(5):
        state_a = ctrl_a.get_home_state()
        state_b = ctrl_b.get_home_state()
        assert state_a['briefing_reminder'] is not None
        assert state_a['briefing_reminder']['context_id'] == sch_a['id']
        assert [m['memory_id'] for m in state_a['briefing_reminder']['linked_memories']] == [mem_a['id']]
        assert state_b['briefing_reminder'] is None

    tables_after, counts_after = db_snapshot()
    assert write_calls == []
    assert tables_before == tables_after
    assert counts_before == counts_after
    # No new reminder table added.
    assert 'reminders' not in tables_after and 'briefing_reminders' not in tables_after

    # Cross-account mutation remains blocked.
    monkeypatch.setattr(Storage, 'transaction', original_tx)
    with pytest.raises(ChamError) as exc:
        ctrl_b.cancel_schedule({'context_id': sch_a['id'], 'expected_revision': 1, 'request_id': 'b-cancel-a'})
    assert exc.value.code == 'not_found'


def test_render_home_has_single_inline_card_stale_guard_logout_cleanup_and_no_url_clock():
    html = render_home('csrf-tok', 'view-1', 'nonce-1')
    assert 'id="briefingReminderSection"' in html
    assert 'id="briefingReminderCard"' in html
    assert 'clearBriefingReminder' in html
    assert 'viewInvalidated' in html
    assert 'appliedStateVersion' in html
    assert 'visibilitychange' in html and 'pageshow' in html
    assert 'URLSearchParams' not in html
    for forbidden in ('innerHTML', 'alert(', 'Notification', '<dialog'):
        assert forbidden not in html
