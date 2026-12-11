"""TDD tests for isolated offline Google Calendar v3 sync prototype.

Verifies official Google Calendar v3 sync semantics:
- (user_id, calendar_id, event_id) key isolation (including recurring instance IDs)
- Multi-page sync committing nextSyncToken ONLY after final page
- All-day event (start.date) preserving start_time=None (never inventing time)
- Add -> Update (reconcile links) -> Cancel (memory returns to waiting) -> Duplicate cancel idempotency -> New meeting rematches ONCE
- 410 Gone rebuilding ONLY calendar cache while preserving CHAM memories & completed states
- Same-name / unclear person blocking auto-link
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from cham.gcal_sync_prototype import (
    FakeGoogleCalendarApi,
    GoogleCalendarSyncPrototype,
    SyncTokenInvalidError,
)
from cham.mcp_stdio import HostConfirmationAuthority
from cham.memory_mcp_core import ChamMemoryMcpCore, _canonical_hash
from cham.models import Principal

FIXTURES = json.loads(
    (Path(__file__).parent / 'fixtures' / 'gcal_sync_scenarios.json').read_text(encoding='utf-8')
)


def _seed_memory(core: ChamMemoryMcpCore, authority: HostConfirmationAuthority, user: Principal, *, action: str, person: str, prep: list[str], req_id: str) -> str:
    payload = core.canonical_create_payload(action=action, person_id=person, prep_items=prep, deadline=None)
    token = authority.issue_save_token(user.user_id, _canonical_hash(payload))
    res = core.create_memory(
        user,
        action=action,
        person_id=person,
        prep_items=prep,
        request_id=req_id,
        confirmation_token=token,
    )
    return res['memory_id']


def test_gcal_add_update_cancel_duplicate_cancel_and_new_meeting_rematch(tmp_path):
    db_path = tmp_path / 'gcal_proto.sqlite3'
    now = datetime(2026, 12, 11, 5, 0, tzinfo=UTC)
    authority = HostConfirmationAuthority('gcal-proto-secret-key')
    core = ChamMemoryMcpCore(db_path=db_path, clock=lambda: now, confirmation_authority=authority)
    sync = GoogleCalendarSyncPrototype(core=core)
    user_a = Principal(user_id='user-a')

    minji_mem = _seed_memory(core, authority, user_a, action='우산 돌려주기', person='민지', prep=['우산'], req_id='req-m-minji')
    jisu_mem = _seed_memory(core, authority, user_a, action='책 돌려주기', person='지수', prep=['책'], req_id='req-m-jisu')

    # 1. Multi-page initial sync (page 1 -> page 2 -> nextSyncToken='sync-tok-1')
    api = FakeGoogleCalendarApi()
    api.enqueue_response('primary', sync_token=None, page_token=None, response=FIXTURES['initial_page_1'])
    api.enqueue_response('primary', sync_token=None, page_token='page-2', response=FIXTURES['initial_page_2'])

    r1 = sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert r1['sync_token'] == 'sync-tok-1'
    assert r1['pages_fetched'] == 2

    # Timed recurring instance matched 민지 umbrella ONCE; all-day event has starts_at=None!
    minji_details = core.get_memory(user_a, memory_id=minji_mem)
    active_links = [lk for lk in minji_details['links'] if lk['link_status'] == 'linked']
    assert len(active_links) == 1

    allday_sched_id = sync.get_mapped_schedule_id(user_a, 'primary', 'evt-allday-1')
    assert allday_sched_id is not None
    allday_br = core.get_daily_briefing(user_a, target_date='2026-12-13')
    assert len(allday_br['schedule_items']) == 1
    assert allday_br['schedule_items'][0]['starts_at'] is None

    # 2. Update event: attendee changes from 민지 -> 지수 => old link reconciled/unlinked, 지수 linked!
    api.enqueue_response('primary', sync_token='sync-tok-1', page_token=None, response=FIXTURES['update_change_person'])
    r2 = sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert r2['sync_token'] == 'sync-tok-2'

    minji_after_upd = core.get_memory(user_a, memory_id=minji_mem)
    assert [lk for lk in minji_after_upd['links'] if lk['link_status'] == 'linked'] == []
    assert minji_after_upd['memory']['status'] == 'pending'

    jisu_after_upd = core.get_memory(user_a, memory_id=jisu_mem)
    assert len([lk for lk in jisu_after_upd['links'] if lk['link_status'] == 'linked']) == 1

    # 3. Cancel event -> schedule canceled, memories preserved as pending!
    api.enqueue_response('primary', sync_token='sync-tok-2', page_token=None, response=FIXTURES['cancel_event'])
    r3 = sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert r3['sync_token'] == 'sync-tok-3'
    assert core.get_memory(user_a, memory_id=jisu_mem)['memory']['status'] == 'pending'
    assert [lk for lk in core.get_memory(user_a, memory_id=jisu_mem)['links'] if lk['link_status'] == 'linked'] == []

    # 4. Duplicate/repeated cancellation delivery is idempotent (no error, memory stays pending)
    dup_cancel = dict(FIXTURES['cancel_event'], nextSyncToken='sync-tok-3b')
    api.enqueue_response('primary', sync_token='sync-tok-3', page_token=None, response=dup_cancel)
    r3b = sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert r3b['sync_token'] == 'sync-tok-3b'
    assert core.get_memory(user_a, memory_id=minji_mem)['memory']['status'] == 'pending'

    # 5. New 민지 meeting -> same umbrella memory rematches ONCE!
    api.enqueue_response('primary', sync_token='sync-tok-3b', page_token=None, response=FIXTURES['new_minji_meeting'])
    r4 = sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert r4['sync_token'] == 'sync-tok-4'

    minji_rematched = core.get_memory(user_a, memory_id=minji_mem)
    rematched_links = [lk for lk in minji_rematched['links'] if lk['link_status'] == 'linked']
    assert len(rematched_links) == 1
    new_sched_id = sync.get_mapped_schedule_id(user_a, 'primary', 'evt-minji-new-2')
    assert rematched_links[0]['context_id'] == new_sched_id


def test_gcal_mid_page_failure_does_not_commit_sync_token_and_410_preserves_memories(tmp_path):
    db_path = tmp_path / 'gcal_410.sqlite3'
    now = datetime(2026, 12, 11, 5, 0, tzinfo=UTC)
    authority = HostConfirmationAuthority('gcal-410-secret-key')
    core = ChamMemoryMcpCore(db_path=db_path, clock=lambda: now, confirmation_authority=authority)
    sync = GoogleCalendarSyncPrototype(core=core)
    user_a = Principal(user_id='user-a')

    pending_mem = _seed_memory(core, authority, user_a, action='우산 돌려주기', person='민지', prep=['우산'], req_id='req-p1')
    done_mem = _seed_memory(core, authority, user_a, action='완료된 기억', person='민지', prep=[], req_id='req-p2')
    core.complete_memory(
        user_a,
        memory_id=done_mem,
        expected_revision=1,
        request_id='req-p2-done',
        confirmation_token=authority.issue_completion_token('user-a', done_mem, 1),
    )

    # 1. Mid-page failure: page 1 succeeds, page 2 fails -> sync_token MUST remain None!
    api = FakeGoogleCalendarApi()
    api.enqueue_response('primary', sync_token=None, page_token=None, response=FIXTURES['initial_page_1'])
    api.enqueue_error('primary', sync_token=None, page_token='page-2', error=RuntimeError('transient_page2_error'))

    with pytest.raises(RuntimeError):
        sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert sync.get_sync_token(user_a, 'primary') is None

    # 2. Complete initial sync cleanly
    api.enqueue_response('primary', sync_token=None, page_token=None, response=FIXTURES['initial_page_1'])
    api.enqueue_response('primary', sync_token=None, page_token='page-2', response=FIXTURES['initial_page_2'])
    sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert sync.get_sync_token(user_a, 'primary') == 'sync-tok-1'

    # 3. 410 Gone -> rebuilds ONLY calendar cache, preserves CHAM pending & completed memories!
    api.enqueue_error('primary', sync_token='sync-tok-1', page_token=None, error=SyncTokenInvalidError('410 Gone'))
    api.enqueue_response('primary', sync_token=None, page_token=None, response=FIXTURES['new_minji_meeting'])

    res_410 = sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert res_410['full_resync_triggered'] is True
    assert res_410['sync_token'] == 'sync-tok-4'

    # Completed memory stayed completed & NOT linked; pending memory matched the fresh event!
    assert core.get_memory(user_a, memory_id=done_mem)['memory']['status'] == 'completed'
    assert [lk for lk in core.get_memory(user_a, memory_id=done_mem)['links'] if lk['link_status'] == 'linked'] == []
    assert core.get_memory(user_a, memory_id=pending_mem)['memory']['status'] == 'pending'
    assert len([lk for lk in core.get_memory(user_a, memory_id=pending_mem)['links'] if lk['link_status'] == 'linked']) == 1


def test_gcal_ambiguous_same_name_no_autolink_and_calendar_user_key_isolation(tmp_path):
    db_path = tmp_path / 'gcal_iso.sqlite3'
    now = datetime(2026, 12, 11, 5, 0, tzinfo=UTC)
    authority = HostConfirmationAuthority('gcal-iso-secret-key')
    core = ChamMemoryMcpCore(db_path=db_path, clock=lambda: now, confirmation_authority=authority)
    sync = GoogleCalendarSyncPrototype(core=core)
    user_a = Principal(user_id='user-a')
    user_b = Principal(user_id='user-b')

    mem_a = _seed_memory(core, authority, user_a, action='우산 돌려주기', person='민지', prep=['우산'], req_id='req-iso-a')

    # 1. Same-name attendees & unclear person ("친구") MUST NOT auto-link
    api = FakeGoogleCalendarApi()
    api.enqueue_response('primary', sync_token=None, page_token=None, response=FIXTURES['ambiguous_same_name_event'])
    res = sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert 'evt-ambiguous-1' in res['disambiguation_required_events']
    assert 'evt-unclear-2' in res['disambiguation_required_events']
    assert [lk for lk in core.get_memory(user_a, memory_id=mem_a)['links'] if lk['link_status'] == 'linked'] == []

    # 2. Same event_id across different calendars (primary vs work) and different users (user-a vs user-b) never collide
    shared_evt = FIXTURES['new_minji_meeting']
    api.enqueue_response('work', sync_token=None, page_token=None, response=shared_evt)
    api.enqueue_response('primary', sync_token='sync-tok-amb', page_token=None, response=shared_evt)
    sync.sync_calendar(user_a, calendar_id='work', api=api)
    sync.sync_calendar(user_a, calendar_id='primary', api=api)

    sid_work = sync.get_mapped_schedule_id(user_a, 'work', 'evt-minji-new-2')
    sid_primary = sync.get_mapped_schedule_id(user_a, 'primary', 'evt-minji-new-2')
    assert sid_work is not None and sid_primary is not None and sid_work != sid_primary

    api_b = FakeGoogleCalendarApi()
    api_b.enqueue_response('primary', sync_token=None, page_token=None, response=shared_evt)
    sync.sync_calendar(user_b, calendar_id='primary', api=api_b)
    sid_b = sync.get_mapped_schedule_id(user_b, 'primary', 'evt-minji-new-2')
    assert sid_b is not None and sid_b != sid_primary


def test_gcal_410_preserves_same_event_handles_mid_resync_failure_and_repeated_recovery(tmp_path):
    """Reproduces the 22:05 410 resync defect and verifies full snapshot reconciliation."""
    db_path = tmp_path / 'gcal_410_fix.sqlite3'
    now = datetime(2026, 12, 11, 5, 0, tzinfo=UTC)
    authority = HostConfirmationAuthority('gcal-410-fix-secret')
    core = ChamMemoryMcpCore(db_path=db_path, clock=lambda: now, confirmation_authority=authority)
    sync = GoogleCalendarSyncPrototype(core=core)
    user_a = Principal(user_id='user-a')
    user_b = Principal(user_id='user-b')

    minji_mem = _seed_memory(core, authority, user_a, action='우산 돌려주기', person='민지', prep=['우산'], req_id='req-410-m1')
    done_mem = _seed_memory(core, authority, user_a, action='이미 끝난 기억', person='민지', prep=[], req_id='req-410-m2')
    core.complete_memory(
        user_a,
        memory_id=done_mem,
        expected_revision=1,
        request_id='req-410-m2-done',
        confirmation_token=authority.issue_completion_token('user-a', done_mem, 1),
    )

    same_item = FIXTURES['initial_page_1']['items'][0]
    other_item = FIXTURES['initial_page_2']['items'][0]
    initial_resp = {'items': [same_item], 'nextSyncToken': 'initial'}

    api = FakeGoogleCalendarApi()
    api.enqueue_response('primary', sync_token=None, page_token=None, response=initial_resp)
    # Also seed another calendar ('work') and another user ('user-b') to verify isolation
    api.enqueue_response('work', sync_token=None, page_token=None, response=initial_resp)
    sync.sync_calendar(user_a, calendar_id='primary', api=api)
    sync.sync_calendar(user_a, calendar_id='work', api=api)

    api_b = FakeGoogleCalendarApi()
    api_b.enqueue_response('primary', sync_token=None, page_token=None, response=initial_resp)
    sync.sync_calendar(user_b, calendar_id='primary', api=api_b)

    orig_sid = sync.get_mapped_schedule_id(user_a, 'primary', same_item['id'])
    work_sid = sync.get_mapped_schedule_id(user_a, 'work', same_item['id'])
    user_b_sid = sync.get_mapped_schedule_id(user_b, 'primary', same_item['id'])
    assert orig_sid is not None

    br0 = core.get_daily_briefing(user_a, target_date='2026-12-12')
    # primary + work both on 2026-12-12 -> check primary schedule specifically is active with 1 matched memory
    assert any(s['schedule_id'] == orig_sid and len(s['matched_memories']) == 1 for s in br0['schedule_items'])

    # 1. Page-2 failure DURING 410 resync MUST preserve existing active schedule, link, and 'initial' syncToken!
    api.enqueue_error('primary', sync_token='initial', page_token=None, error=SyncTokenInvalidError('410 Gone'))
    api.enqueue_response('primary', sync_token=None, page_token=None, response={'items': [same_item], 'nextPageToken': 'p2'})
    api.enqueue_error('primary', sync_token=None, page_token='p2', error=RuntimeError('page2_network_fail'))

    with pytest.raises(RuntimeError):
        sync.sync_calendar(user_a, calendar_id='primary', api=api)

    assert sync.get_sync_token(user_a, 'primary') == 'initial'
    br_after_fail = core.get_daily_briefing(user_a, target_date='2026-12-12')
    assert any(s['schedule_id'] == orig_sid and len(s['matched_memories']) == 1 for s in br_after_fail['schedule_items'])

    # 2. Successful 410 resync returning the EXACT SAME item (same id/etag) -> local ID, briefing, link preserved!
    api.enqueue_error('primary', sync_token='initial', page_token=None, error=SyncTokenInvalidError('410 Gone'))
    api.enqueue_response('primary', sync_token=None, page_token=None, response={'items': [same_item], 'nextSyncToken': 'resynced'})

    r_resync = sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert r_resync['full_resync_triggered'] is True
    assert r_resync['sync_token'] == 'resynced'
    assert sync.get_mapped_schedule_id(user_a, 'primary', same_item['id']) == orig_sid

    br_after_resync = core.get_daily_briefing(user_a, target_date='2026-12-12')
    primary_entry = next((s for s in br_after_resync['schedule_items'] if s['schedule_id'] == orig_sid), None)
    assert primary_entry is not None, '410 resync wrongly canceled unchanged event!'
    assert [m['memory_id'] for m in primary_entry['matched_memories']] == [minji_mem]

    # 3. Repeated 410 recovery with same item -> still preserved, still 1 link for primary
    api.enqueue_error('primary', sync_token='resynced', page_token=None, error=SyncTokenInvalidError('410 Gone again'))
    api.enqueue_response('primary', sync_token=None, page_token=None, response={'items': [same_item], 'nextSyncToken': 'resynced-2'})
    r_resync2 = sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert r_resync2['sync_token'] == 'resynced-2'
    assert sync.get_mapped_schedule_id(user_a, 'primary', same_item['id']) == orig_sid
    br_after_resync2 = core.get_daily_briefing(user_a, target_date='2026-12-12')
    assert any(s['schedule_id'] == orig_sid and len(s['matched_memories']) == 1 for s in br_after_resync2['schedule_items'])

    # 4. 410 resync where event is MISSING from snapshot -> ONLY missing event is canceled, memory returns to pending;
    #    work calendar, user-b, and completed memory remain 100% preserved!
    api.enqueue_error('primary', sync_token='resynced-2', page_token=None, error=SyncTokenInvalidError('410 Gone missing'))
    api.enqueue_response('primary', sync_token=None, page_token=None, response={'items': [other_item], 'nextSyncToken': 'resynced-3'})
    r_missing = sync.sync_calendar(user_a, calendar_id='primary', api=api)
    assert r_missing['sync_token'] == 'resynced-3'

    br_after_missing = core.get_daily_briefing(user_a, target_date='2026-12-12')
    assert all(s['schedule_id'] != orig_sid for s in br_after_missing['schedule_items'])
    assert any(s['schedule_id'] == work_sid for s in br_after_missing['schedule_items'])
    assert core.get_memory(user_a, memory_id=minji_mem)['memory']['status'] == 'pending'
    assert core.get_memory(user_a, memory_id=done_mem)['memory']['status'] == 'completed'
    br_b = core.get_daily_briefing(user_b, target_date='2026-12-12')
    assert any(s['schedule_id'] == user_b_sid for s in br_b['schedule_items'])
