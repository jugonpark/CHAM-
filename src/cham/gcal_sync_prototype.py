"""Isolated offline Google Calendar v3 sync prototype for CHAM.

Implements official Google Calendar API v3 incremental sync semantics:
- https://developers.google.com/workspace/calendar/api/guides/sync
- Keyed by `(user_id, calendar_id, event_id)` (including recurring instance IDs)
- Multi-page sync: commits `nextSyncToken` ONLY after all pages succeed
- 410 Gone (`SyncTokenInvalidError`): rebuilds ONLY calendar cache, preserving all CHAM memories & completions
- All-day events (`start.date`): preserves `start_time=None` (never invents time)
- Update: reconciles existing memory links when person/event changes
- Cancel & duplicate cancel: idempotent, preserves CHAM memories as `pending`
- Same-name / ambiguous / unclear person: blocks auto-link and flags disambiguation

Zero real Google accounts, zero OAuth, zero external network calls.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from .memory_mcp_core import ChamMemoryMcpCore
from .models import ChamError, Principal, ScheduleInput

KST = ZoneInfo('Asia/Seoul')

_AMBIGUOUS_PERSON_LABELS = frozenset({
    '친구', '동료', '선배', '후배', '팀원', '상사', '선생님', '교수님',
    '그 친구', '그 사람', '누구', '지인', '가족', '부모님',
})

_GCAL_SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS gcal_sync_state (
        user_id TEXT NOT NULL,
        calendar_id TEXT NOT NULL,
        sync_token TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (user_id, calendar_id)
    )''',
    '''CREATE TABLE IF NOT EXISTS gcal_event_map (
        user_id TEXT NOT NULL,
        calendar_id TEXT NOT NULL,
        event_id TEXT NOT NULL,
        recurring_event_id TEXT,
        etag TEXT,
        status TEXT NOT NULL,
        local_schedule_id TEXT,
        local_revision INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (user_id, calendar_id, event_id)
    )''',
)


class SyncTokenInvalidError(RuntimeError):
    """Raised when Google Calendar API returns HTTP 410 Gone (syncToken invalidated)."""


class FakeGoogleCalendarApi:
    """Offline fixture-backed Google Calendar API v3 `events.list` simulator."""

    def __init__(self) -> None:
        self._responses: dict[tuple[str, str | None, str | None], list[dict[str, Any] | Exception]] = {}

    def enqueue_response(
        self,
        calendar_id: str,
        *,
        sync_token: str | None,
        page_token: str | None,
        response: dict[str, Any],
    ) -> None:
        key = (calendar_id, sync_token, page_token)
        self._responses.setdefault(key, []).append(response)

    def enqueue_error(
        self,
        calendar_id: str,
        *,
        sync_token: str | None,
        page_token: str | None,
        error: Exception,
    ) -> None:
        key = (calendar_id, sync_token, page_token)
        self._responses.setdefault(key, []).append(error)

    def list_events(
        self,
        *,
        calendar_id: str,
        sync_token: str | None = None,
        page_token: str | None = None,
    ) -> dict[str, Any]:
        key = (calendar_id, sync_token, page_token)
        queue = self._responses.get(key)
        if not queue:
            raise LookupError(f'No fake response configured for {key}')
        nxt = queue.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _parse_gcal_start(item: dict[str, Any]) -> tuple[date, time | None]:
    start = item.get('start') or {}
    if 'dateTime' in start and start['dateTime']:
        dt = datetime.fromisoformat(start['dateTime'])
        if dt.tzinfo is None:
            raise ChamError('validation_error')
        kst_dt = dt.astimezone(KST)
        return kst_dt.date(), time(kst_dt.hour, kst_dt.minute)
    if 'date' in start and start['date']:
        # All-day event: MUST keep start_time=None (never invent a time)
        return date.fromisoformat(start['date']), None
    raise ChamError('validation_error')


def _extract_unambiguous_person(item: dict[str, Any]) -> tuple[list[str], bool]:
    """Return `(people, needs_disambiguation)`.

    Blocks auto-linking if:
    - Multiple attendees share the same displayName (same-name ambiguity)
    - Multiple distinct attendees exist (CHAM v2 ScheduleInput supports 0-1 person)
    - DisplayName is a generic/unclear role label (e.g. '친구', '동료')
    """
    attendees = item.get('attendees') or []
    if not attendees:
        return [], False

    names: list[str] = []
    for att in attendees:
        if not isinstance(att, dict):
            continue
        name = str(att.get('displayName') or '').strip()
        if not name:
            return [], True
        names.append(name)

    if not names:
        return [], False

    if len(names) > 1:
        # Either same-name collision or multi-person meeting -> do NOT auto-link
        return [], True

    only = names[0]
    if only in _AMBIGUOUS_PERSON_LABELS:
        return [], True

    return [only], False


def _req_key(prefix: str, user_id: str, calendar_id: str, event_id: str, etag: str | None) -> str:
    raw = f'{prefix}:{user_id}:{calendar_id}:{event_id}:{etag or "none"}'
    return f'{prefix}-' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


class GoogleCalendarSyncPrototype:
    """Offline Google Calendar v3 sync engine reusing CHAM's ScheduleService & MemoryService."""

    def __init__(self, *, core: ChamMemoryMcpCore) -> None:
        self.core = core
        with self.core._ext_tx(write=True) as conn:
            for stmt in _GCAL_SCHEMA:
                conn.execute(stmt)

    def get_sync_token(self, principal: Principal, calendar_id: str) -> str | None:
        user = principal.user_id
        with self.core._ext_tx() as conn:
            row = conn.execute(
                'SELECT sync_token FROM gcal_sync_state WHERE user_id=? AND calendar_id=?',
                (user, calendar_id),
            ).fetchone()
        return row['sync_token'] if row else None

    def get_mapped_schedule_id(self, principal: Principal, calendar_id: str, event_id: str) -> str | None:
        user = principal.user_id
        with self.core._ext_tx() as conn:
            row = conn.execute(
                'SELECT local_schedule_id FROM gcal_event_map WHERE user_id=? AND calendar_id=? AND event_id=?',
                (user, calendar_id, event_id),
            ).fetchone()
        return row['local_schedule_id'] if row else None

    def _reconcile_missing_from_snapshot(
        self,
        principal: Principal,
        calendar_id: str,
        snapshot_active_ids: set[str],
    ) -> None:
        """Cancel ONLY previously active calendar events absent from the verified full 410 snapshot.

        Preserves unchanged active events (same local_schedule_id & links) and NEVER mutates
        CHAM memories or completed states.
        """
        user = principal.user_id
        now_iso = self.core._now().isoformat()
        with self.core._ext_tx() as conn:
            mapped = conn.execute(
                'SELECT event_id, local_schedule_id, local_revision, status FROM gcal_event_map WHERE user_id=? AND calendar_id=?',
                (user, calendar_id),
            ).fetchall()

        for row in mapped:
            if row['event_id'] in snapshot_active_ids:
                continue
            if row['status'] != 'cancelled' and row['local_schedule_id']:
                try:
                    self.core.schedule_service.cancel_schedule(
                        principal,
                        row['local_schedule_id'],
                        row['local_revision'],
                        _req_key('gcal-410-cancel', user, calendar_id, row['event_id'], f"{row['local_revision']}:{now_iso}"),
                    )
                except ChamError:
                    pass
                with self.core._ext_tx(write=True) as conn:
                    conn.execute(
                        "UPDATE memory_event_links SET link_status='unlinked_by_cancel', updated_at=? WHERE user_id=? AND context_id=?",
                        (now_iso, user, row['local_schedule_id']),
                    )
            with self.core._ext_tx(write=True) as conn:
                conn.execute(
                    'DELETE FROM gcal_event_map WHERE user_id=? AND calendar_id=? AND event_id=?',
                    (user, calendar_id, row['event_id']),
                )

    def _reconcile_links(self, principal: Principal, schedule_id: str) -> None:
        """Reconcile `memory_event_links` for a schedule using CHAM's deterministic matcher."""
        user = principal.user_id
        now_iso = self.core._now().isoformat()
        match_res = self.core.memory_service.find_opportunities(principal, schedule_id)
        matched_ids = {c.memory_id for c in match_res.candidates}

        with self.core._ext_tx(write=True) as conn:
            existing = conn.execute(
                "SELECT memory_id FROM memory_event_links WHERE user_id=? AND context_id=? AND link_status='linked'",
                (user, schedule_id),
            ).fetchall()
            existing_ids = {r['memory_id'] for r in existing}

            for stale_mem_id in existing_ids - matched_ids:
                conn.execute(
                    "UPDATE memory_event_links SET link_status='unlinked_by_cancel', updated_at=? WHERE user_id=? AND memory_id=? AND context_id=?",
                    (now_iso, user, stale_mem_id, schedule_id),
                )

            for cand in match_res.candidates:
                reason = ', '.join(cand.evidence) if cand.evidence else 'gcal_match'
                conn.execute(
                    '''INSERT OR REPLACE INTO memory_event_links
                       (user_id, memory_id, context_id, link_status, match_reason, created_at, updated_at)
                       VALUES (?, ?, ?, 'linked', ?, ?, ?)''',
                    (user, cand.memory_id, schedule_id, reason, now_iso, now_iso),
                )

    def _apply_event(
        self,
        principal: Principal,
        calendar_id: str,
        item: dict[str, Any],
        disambiguation_required_events: list[str],
    ) -> None:
        user = principal.user_id
        event_id = str(item['id'])
        recurring_id = item.get('recurringEventId')
        etag = item.get('etag')
        status = str(item.get('status') or 'confirmed')
        now_iso = self.core._now().isoformat()

        with self.core._ext_tx() as conn:
            existing = conn.execute(
                'SELECT * FROM gcal_event_map WHERE user_id=? AND calendar_id=? AND event_id=?',
                (user, calendar_id, event_id),
            ).fetchone()

        if status == 'cancelled':
            if existing and existing['status'] != 'cancelled' and existing['local_schedule_id']:
                try:
                    canceled = self.core.schedule_service.cancel_schedule(
                        principal,
                        existing['local_schedule_id'],
                        existing['local_revision'],
                        _req_key('gcal-cancel', user, calendar_id, event_id, etag),
                    )
                    new_rev = canceled.revision
                except ChamError:
                    new_rev = existing['local_revision']
                with self.core._ext_tx(write=True) as conn:
                    conn.execute(
                        "UPDATE memory_event_links SET link_status='unlinked_by_cancel', updated_at=? WHERE user_id=? AND context_id=?",
                        (now_iso, user, existing['local_schedule_id']),
                    )
                    conn.execute(
                        'UPDATE gcal_event_map SET status=?, etag=?, local_revision=?, updated_at=? WHERE user_id=? AND calendar_id=? AND event_id=?',
                        ('cancelled', etag, new_rev, now_iso, user, calendar_id, event_id),
                    )
            else:
                # Duplicate or unseen cancellation -> safe idempotent record
                with self.core._ext_tx(write=True) as conn:
                    conn.execute(
                        '''INSERT OR REPLACE INTO gcal_event_map
                           (user_id, calendar_id, event_id, recurring_event_id, etag, status, local_schedule_id, local_revision, updated_at)
                           VALUES (?, ?, ?, ?, ?, 'cancelled', ?, ?, ?)''',
                        (
                            user,
                            calendar_id,
                            event_id,
                            recurring_id,
                            etag,
                            existing['local_schedule_id'] if existing else None,
                            existing['local_revision'] if existing else 1,
                            now_iso,
                        ),
                    )
            return

        sched_date, start_time = _parse_gcal_start(item)
        people, needs_disambiguation = _extract_unambiguous_person(item)
        if needs_disambiguation:
            disambiguation_required_events.append(event_id)

        title = str(item.get('summary') or '제목 없는 일정').strip() or '제목 없는 일정'
        sched_input = ScheduleInput(
            title=title[:200],
            scheduled_date=sched_date,
            start_time=start_time,
            people=people,
        )

        if existing is None or existing['local_schedule_id'] is None or existing['status'] == 'cancelled':
            create_salt = f"{etag or 'none'}:{existing['local_revision']}:{now_iso}" if (existing and existing['status'] == 'cancelled') else etag
            created = self.core.schedule_service.create_schedule(
                principal,
                sched_input,
                _req_key('gcal-create', user, calendar_id, event_id, create_salt),
            )
            local_id, local_rev = created.id, created.revision
        else:
            if existing['etag'] == etag:
                # Preserve unchanged active local schedule ID & reconcile links cleanly
                self._reconcile_links(principal, existing['local_schedule_id'])
                return
            updated = self.core.schedule_service.update_schedule(
                principal,
                existing['local_schedule_id'],
                sched_input,
                existing['local_revision'],
                _req_key('gcal-update', user, calendar_id, event_id, etag),
            )
            local_id, local_rev = updated.id, updated.revision

        with self.core._ext_tx(write=True) as conn:
            conn.execute(
                '''INSERT OR REPLACE INTO gcal_event_map
                   (user_id, calendar_id, event_id, recurring_event_id, etag, status, local_schedule_id, local_revision, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (user, calendar_id, event_id, recurring_id, etag, status, local_id, local_rev, now_iso),
            )

        self._reconcile_links(principal, local_id)

    def sync_calendar(
        self,
        principal: Principal,
        *,
        calendar_id: str,
        api: FakeGoogleCalendarApi,
    ) -> dict[str, Any]:
        """Run incremental (or 410-recovered full) paginated sync for `(user_id, calendar_id)`."""
        full_resync_triggered = False
        sync_token = self.get_sync_token(principal, calendar_id)

        def _fetch_all_pages(tok: str | None) -> tuple[list[dict[str, Any]], str | None, int]:
            items: list[dict[str, Any]] = []
            page_token: str | None = None
            pages = 0
            next_sync: str | None = None
            while True:
                resp = api.list_events(
                    calendar_id=calendar_id,
                    sync_token=tok,
                    page_token=page_token,
                )
                pages += 1
                items.extend(resp.get('items') or [])
                page_token = resp.get('nextPageToken')
                if not page_token:
                    next_sync = resp.get('nextSyncToken')
                    break
            return items, next_sync, pages

        try:
            all_items, next_sync_token, pages_fetched = _fetch_all_pages(sync_token)
        except SyncTokenInvalidError:
            # HTTP 410 Gone: fetch ALL pages of the fresh snapshot FIRST before touching any existing state!
            full_resync_triggered = True
            all_items, next_sync_token, pages_fetched = _fetch_all_pages(None)

        # Validate all non-cancelled items before mutating local schedules on 410 resync
        if full_resync_triggered:
            for item in all_items:
                if str(item.get('status') or 'confirmed') != 'cancelled':
                    _parse_gcal_start(item)
            snapshot_active_ids = {
                str(item['id'])
                for item in all_items
                if str(item.get('status') or 'confirmed') != 'cancelled'
            }
            self._reconcile_missing_from_snapshot(principal, calendar_id, snapshot_active_ids)

        disambiguation_required: list[str] = []
        for item in all_items:
            self._apply_event(principal, calendar_id, item, disambiguation_required)

        # Commit sync_token ONLY after all pages fetched and applied!
        now_iso = self.core._now().isoformat()
        with self.core._ext_tx(write=True) as conn:
            conn.execute(
                '''INSERT OR REPLACE INTO gcal_sync_state (user_id, calendar_id, sync_token, updated_at)
                   VALUES (?, ?, ?, ?)''',
                (principal.user_id, calendar_id, next_sync_token, now_iso),
            )

        return {
            'calendar_id': calendar_id,
            'pages_fetched': pages_fetched,
            'events_processed': len(all_items),
            'sync_token': next_sync_token,
            'full_resync_triggered': full_resync_triggered,
            'disambiguation_required_events': disambiguation_required,
        }
