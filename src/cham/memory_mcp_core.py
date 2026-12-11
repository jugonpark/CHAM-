"""CHAM Memory MCP 10-tool domain facade + additive SQLite extension store.

Preserves existing Phase 1-3 SQLite v2 tables untouched while adding:
- update_memory, defer_memory, link_memory_to_event, get_daily_briefing
- search_memories, get_memory, get_pending_memories, match_event_memories
- create_memory, complete_memory
- PII-free agent_execution_traces
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, TypeAdapter, ValidationError

from .matching import match_memory
from .mcp_stdio import HostConfirmationAuthority
from .models import (
    ChamError,
    ContextEvent,
    Identifier,
    Memory,
    MemoryDraft,
    Principal,
    Text,
    Trigger,
)
from .schedule_service import ScheduleService
from .service import MemoryService, _context, _memory, _owned

KST = ZoneInfo('Asia/Seoul')
SAME_NAME_IDENTITY_NOTE = (
    '이름만 같은 서로 다른 사람은 이름만으로 식별할 수 없습니다. '
    '동명이인 가능성이 있으면 일정 제목·날짜를 확인해 주세요.'
)

_EXT_SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS memory_deferrals (
        user_id TEXT NOT NULL,
        memory_id TEXT NOT NULL,
        deferred_until TEXT,
        reason TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (user_id, memory_id)
    )''',
    '''CREATE TABLE IF NOT EXISTS memory_event_links (
        user_id TEXT NOT NULL,
        memory_id TEXT NOT NULL,
        context_id TEXT NOT NULL,
        link_status TEXT NOT NULL CHECK(link_status IN ('linked', 'unlinked_by_cancel', 'deferred')),
        match_reason TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (user_id, memory_id, context_id)
    )''',
    '''CREATE TABLE IF NOT EXISTS agent_execution_traces (
        user_id TEXT NOT NULL,
        trace_id TEXT NOT NULL,
        trigger_type TEXT NOT NULL,
        steps_json TEXT NOT NULL,
        approval_state TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (user_id, trace_id)
    )''',
    '''CREATE TABLE IF NOT EXISTS ext_request_results (
        user_id TEXT NOT NULL,
        operation TEXT NOT NULL,
        request_id TEXT NOT NULL,
        canonical_payload_hash TEXT NOT NULL,
        result_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (user_id, operation, request_id)
    )''',
)


def _canonical_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _parse_aware_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ChamError('validation_error') from exc
    if dt.tzinfo is None:
        raise ChamError('validation_error')
    return dt.astimezone(UTC)


class ChamMemoryMcpCore:
    """Deterministic 10-tool CHAM Memory MCP domain layer."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        confirmation_authority: HostConfirmationAuthority | None = None,
        ext_db_path: Path | str | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.ext_db_path = (
            Path(ext_db_path)
            if ext_db_path is not None
            else self.db_path.with_name(f'{self.db_path.name}.agent_ext.sqlite3')
        )
        self.clock = clock
        self.memory_service = MemoryService(self.db_path, clock=clock)
        self.schedule_service = ScheduleService(self.memory_service)
        self.authority = confirmation_authority or HostConfirmationAuthority('cham-default-ephemeral-secret')
        self._init_ext_db()

    def _init_ext_db(self) -> None:
        with self._ext_tx(write=True) as conn:
            for stmt in _EXT_SCHEMA:
                conn.execute(stmt)

    @contextmanager
    def _ext_tx(self, *, write: bool = False):
        conn = sqlite3.connect(self.ext_db_path, timeout=2, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        try:
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        finally:
            conn.close()

    def _now(self) -> datetime:
        return TypeAdapter(AwareDatetime).validate_python(self.clock(), strict=True).astimezone(UTC)

    @staticmethod
    def _user(principal: Principal) -> str:
        return Principal.model_validate(principal).user_id

    # --- Canonical payload builders for host confirmation tokens ---

    @staticmethod
    def canonical_create_payload(
        *,
        action: str,
        person_id: str,
        prep_items: list[str] | None = None,
        deadline: str | None = None,
        linked_schedule_id: str | None = None,
        expected_schedule_revision: int | None = None,
    ) -> dict[str, Any]:
        return {
            'op': 'create_memory',
            'action': action.strip(),
            'person_id': person_id.strip(),
            'prep_items': [p.strip() for p in (prep_items or []) if p.strip()],
            'deadline': deadline,
            'linked_schedule_id': linked_schedule_id,
            'expected_schedule_revision': expected_schedule_revision,
        }

    @staticmethod
    def canonical_update_payload(
        *,
        memory_id: str,
        expected_revision: int,
        action: str | None = None,
        person_id: str | None = None,
        prep_items: list[str] | None = None,
        deadline: str | None = None,
        clear_deadline: bool = False,
    ) -> dict[str, Any]:
        return {
            'op': 'update_memory',
            'memory_id': memory_id.strip(),
            'expected_revision': expected_revision,
            'action': action.strip() if action is not None else None,
            'person_id': person_id.strip() if person_id is not None else None,
            'prep_items': [p.strip() for p in prep_items if p.strip()] if prep_items is not None else None,
            'deadline': deadline,
            'clear_deadline': clear_deadline,
        }

    @staticmethod
    def canonical_defer_payload(
        *,
        memory_id: str,
        expected_revision: int,
        defer_until: str | None,
        reason: str,
    ) -> dict[str, Any]:
        return {
            'op': 'defer_memory',
            'memory_id': memory_id.strip(),
            'expected_revision': expected_revision,
            'defer_until': defer_until,
            'reason': reason.strip(),
        }

    @staticmethod
    def canonical_link_payload(
        *,
        memory_id: str,
        schedule_id: str,
        expected_memory_revision: int,
        expected_schedule_revision: int,
    ) -> dict[str, Any]:
        return {
            'op': 'link_memory_to_event',
            'memory_id': memory_id.strip(),
            'schedule_id': schedule_id.strip(),
            'expected_memory_revision': expected_memory_revision,
            'expected_schedule_revision': expected_schedule_revision,
        }

    def _verify_live_schedule(
        self,
        principal: Principal,
        schedule_id: str,
        expected_revision: int | None,
        person_id: str | None = None,
    ) -> ContextEvent:
        user = self._user(principal)
        with self.memory_service.storage.transaction() as conn:
            target = _context(_owned(conn, 'context_events', user, schedule_id))
        if target.status != 'active':
            raise ChamError('stale_schedule_candidate')
        if expected_revision is not None and target.revision != expected_revision:
            raise ChamError('stale_schedule_candidate')
        if person_id is not None and person_id not in target.people:
            raise ChamError('stale_schedule_candidate')
        return target

    # --- Tool 1: create_memory ---

    def create_memory(
        self,
        principal: Principal,
        *,
        action: str,
        person_id: str,
        prep_items: list[str] | None = None,
        deadline: str | None = None,
        linked_schedule_id: str | None = None,
        expected_schedule_revision: int | None = None,
        request_id: str,
        confirmation_token: str,
    ) -> dict[str, Any]:
        user = self._user(principal)
        payload = self.canonical_create_payload(
            action=action,
            person_id=person_id,
            prep_items=prep_items,
            deadline=deadline,
            linked_schedule_id=linked_schedule_id,
            expected_schedule_revision=expected_schedule_revision,
        )
        if not self.authority.verify_save_token(user, _canonical_hash(payload), confirmation_token):
            raise ChamError('confirmation_required')

        if linked_schedule_id is not None:
            self._verify_live_schedule(
                principal,
                linked_schedule_id,
                expected_schedule_revision,
                person_id=payload['person_id'],
            )

        parsed_deadline = _parse_aware_dt(deadline)
        try:
            draft = MemoryDraft(
                action=payload['action'],
                trigger=Trigger(kind='person_meeting', person_id=payload['person_id']),
                prep_items=payload['prep_items'],
                deadline=parsed_deadline,
                confirmed=True,
            )
        except ValidationError as exc:
            raise ChamError('validation_error') from exc

        saved = self.memory_service.save_memory(principal, draft, request_id)
        if linked_schedule_id is not None:
            now_iso = self._now().isoformat()
            with self._ext_tx(write=True) as conn:
                conn.execute(
                    '''INSERT OR REPLACE INTO memory_event_links
                       (user_id, memory_id, context_id, link_status, match_reason, created_at, updated_at)
                       VALUES (?, ?, ?, 'linked', ?, ?, ?)''',
                    (user, saved.memory.id, linked_schedule_id, f'person_meeting:{payload["person_id"]}', now_iso, now_iso),
                )

        return {
            'memory_id': saved.memory.id,
            'revision': saved.memory.revision,
            'status': saved.memory.status,
            'saved': saved.saved,
            'linked_schedule_id': linked_schedule_id,
        }

    # --- Tool 2: search_memories ---

    def search_memories(
        self,
        principal: Principal,
        *,
        person_id: str | None = None,
        query: str | None = None,
        status: str = 'pending',
        limit: int = 20,
    ) -> dict[str, Any]:
        if limit < 1 or limit > 100:
            raise ChamError('validation_error')
        items = self.memory_service.list_memories(principal, status=status)
        q_norm = query.strip().lower() if query else None
        p_norm = person_id.strip() if person_id else None

        filtered: list[dict[str, Any]] = []
        for mem in items:
            if p_norm and mem.trigger.person_id != p_norm:
                continue
            if q_norm:
                haystack = ' '.join([mem.action, mem.trigger.person_id, *mem.prep_items]).lower()
                if q_norm not in haystack:
                    continue
            filtered.append(mem.model_dump(mode='json'))
            if len(filtered) >= limit:
                break

        return {
            'memories': filtered,
            'total_count': len(filtered),
            'identity_note': SAME_NAME_IDENTITY_NOTE,
        }

    # --- Tool 3: get_memory ---

    def get_memory(self, principal: Principal, *, memory_id: str) -> dict[str, Any]:
        user = self._user(principal)
        try:
            mem_id = TypeAdapter(Identifier).validate_python(memory_id, strict=True)
        except ValidationError as exc:
            raise ChamError('validation_error') from exc

        with self.memory_service.storage.transaction() as conn:
            row = _owned(conn, 'memories', user, mem_id)
            mem = _memory(row)
            hist_rows = conn.execute(
                '''SELECT revision, previous_status, next_status, reason, changed_at
                   FROM memory_history WHERE user_id=? AND memory_id=? ORDER BY revision''',
                (user, mem_id),
            ).fetchall()
            history = [dict(r) for r in hist_rows]

        with self._ext_tx() as ext_conn:
            def_row = ext_conn.execute(
                'SELECT deferred_until, reason, updated_at FROM memory_deferrals WHERE user_id=? AND memory_id=?',
                (user, mem_id),
            ).fetchone()
            link_rows = ext_conn.execute(
                '''SELECT context_id, link_status, match_reason, created_at, updated_at
                   FROM memory_event_links WHERE user_id=? AND memory_id=? ORDER BY created_at''',
                (user, mem_id),
            ).fetchall()

        return {
            'memory': mem.model_dump(mode='json'),
            'history': history,
            'deferral': dict(def_row) if def_row else None,
            'links': [dict(r) for r in link_rows],
        }

    # --- Tool 4: update_memory ---

    def update_memory(
        self,
        principal: Principal,
        *,
        memory_id: str,
        expected_revision: int,
        action: str | None = None,
        person_id: str | None = None,
        prep_items: list[str] | None = None,
        deadline: str | None = None,
        clear_deadline: bool = False,
        request_id: str,
        confirmation_token: str,
    ) -> dict[str, Any]:
        user = self._user(principal)
        payload = self.canonical_update_payload(
            memory_id=memory_id,
            expected_revision=expected_revision,
            action=action,
            person_id=person_id,
            prep_items=prep_items,
            deadline=deadline,
            clear_deadline=clear_deadline,
        )
        if not self.authority.verify_save_token(user, _canonical_hash(payload), confirmation_token):
            raise ChamError('confirmation_required')

        try:
            mem_id = TypeAdapter(Identifier).validate_python(payload['memory_id'], strict=True)
            req_id = TypeAdapter(Identifier).validate_python(request_id, strict=True)
        except ValidationError as exc:
            raise ChamError('validation_error') from exc

        digest = _canonical_hash(payload)

        with self.memory_service.storage.transaction(write=True) as conn:
            prev = conn.execute(
                'SELECT canonical_payload_hash, result_json FROM request_results WHERE user_id=? AND operation=? AND request_id=?',
                (user, 'update_memory', req_id),
            ).fetchone()
            if prev:
                if prev['canonical_payload_hash'] != digest:
                    raise ChamError('idempotency_conflict')
                return json.loads(prev['result_json'])

            old = _memory(_owned(conn, 'memories', user, mem_id))
            if old.revision != expected_revision:
                raise ChamError('revision_conflict')
            if old.status != 'pending':
                raise ChamError('invalid_transition')

            updated_fields: list[str] = []
            new_action = old.action
            if payload['action'] is not None:
                try:
                    new_action = TypeAdapter(Text).validate_python(payload['action'], strict=True)
                except ValidationError as exc:
                    raise ChamError('validation_error') from exc
                updated_fields.append('action')

            new_trigger = old.trigger
            if payload['person_id'] is not None:
                try:
                    new_trigger = Trigger(kind='person_meeting', person_id=payload['person_id'])
                except ValidationError as exc:
                    raise ChamError('validation_error') from exc
                updated_fields.append('trigger')

            new_prep = old.prep_items
            if payload['prep_items'] is not None:
                new_prep = payload['prep_items']
                updated_fields.append('prep_items')

            new_deadline = old.deadline
            if clear_deadline:
                new_deadline = None
                updated_fields.append('deadline')
            elif deadline is not None:
                new_deadline = _parse_aware_dt(deadline)
                updated_fields.append('deadline')

            if not updated_fields:
                raise ChamError('validation_error')

            now = self._now()
            conn.execute(
                '''UPDATE memories
                   SET action=?, trigger_json=?, prep_items_json=?, deadline=?,
                       revision=revision+1, updated_at=?
                   WHERE user_id=? AND id=? AND revision=?''',
                (
                    new_action,
                    new_trigger.model_dump_json(),
                    json.dumps(new_prep),
                    new_deadline.isoformat() if new_deadline else None,
                    now.isoformat(),
                    user,
                    mem_id,
                    expected_revision,
                ),
            )
            changed = _memory(_owned(conn, 'memories', user, mem_id))
            self.memory_service._history(conn, changed, old.status, 'confirmed_update', now)
            result = {
                'memory_id': changed.id,
                'revision': changed.revision,
                'status': changed.status,
                'updated_fields': updated_fields,
            }
            conn.execute(
                'INSERT INTO request_results VALUES (?, ?, ?, ?, ?, ?)',
                (user, 'update_memory', req_id, digest, json.dumps(result, ensure_ascii=False), now.isoformat()),
            )
            return result

    # --- Tool 5: complete_memory ---

    def complete_memory(
        self,
        principal: Principal,
        *,
        memory_id: str,
        expected_revision: int,
        reason: str = 'user_confirmed_complete',
        request_id: str,
        confirmation_token: str,
    ) -> dict[str, Any]:
        user = self._user(principal)
        if not self.authority.verify_completion_token(user, memory_id, expected_revision, confirmation_token):
            raise ChamError('confirmation_required')
        done = self.memory_service.resolve_memory(
            principal,
            memory_id,
            'completed',
            reason.strip() or 'user_confirmed_complete',
            expected_revision,
            request_id,
        )
        with self._ext_tx(write=True) as ext_conn:
            ext_conn.execute(
                'DELETE FROM memory_deferrals WHERE user_id=? AND memory_id=?',
                (user, done.id),
            )
        return {
            'memory_id': done.id,
            'status': done.status,
            'revision': done.revision,
            'completed_at': done.completed_at.isoformat() if done.completed_at else None,
        }

    # --- Tool 6: defer_memory ---

    def defer_memory(
        self,
        principal: Principal,
        *,
        memory_id: str,
        expected_revision: int,
        defer_until: str | None = None,
        reason: str = 'deferred_by_user',
        request_id: str,
        confirmation_token: str,
    ) -> dict[str, Any]:
        user = self._user(principal)
        payload = self.canonical_defer_payload(
            memory_id=memory_id,
            expected_revision=expected_revision,
            defer_until=defer_until,
            reason=reason,
        )
        if not self.authority.verify_save_token(user, _canonical_hash(payload), confirmation_token):
            raise ChamError('confirmation_required')

        parsed_until = _parse_aware_dt(defer_until)
        digest = _canonical_hash(payload)

        with self.memory_service.storage.transaction() as conn:
            mem = _memory(_owned(conn, 'memories', user, payload['memory_id']))
            if mem.revision != expected_revision:
                raise ChamError('revision_conflict')
            if mem.status != 'pending':
                raise ChamError('invalid_transition')

        now = self._now()
        with self._ext_tx(write=True) as ext_conn:
            prev = ext_conn.execute(
                'SELECT canonical_payload_hash, result_json FROM ext_request_results WHERE user_id=? AND operation=? AND request_id=?',
                (user, 'defer_memory', request_id),
            ).fetchone()
            if prev:
                if prev['canonical_payload_hash'] != digest:
                    raise ChamError('idempotency_conflict')
                return json.loads(prev['result_json'])

            ext_conn.execute(
                '''INSERT OR REPLACE INTO memory_deferrals
                   (user_id, memory_id, deferred_until, reason, updated_at)
                   VALUES (?, ?, ?, ?, ?)''',
                (
                    user,
                    mem.id,
                    parsed_until.isoformat() if parsed_until else None,
                    payload['reason'],
                    now.isoformat(),
                ),
            )
            result = {
                'memory_id': mem.id,
                'status': mem.status,
                'deferred_until': parsed_until.isoformat() if parsed_until else None,
                'revision': mem.revision,
            }
            ext_conn.execute(
                'INSERT INTO ext_request_results VALUES (?, ?, ?, ?, ?, ?)',
                (user, 'defer_memory', request_id, digest, json.dumps(result, ensure_ascii=False), now.isoformat()),
            )
            return result

    # --- Tool 7: get_pending_memories ---

    def get_pending_memories(
        self,
        principal: Principal,
        *,
        include_deferred: bool = True,
    ) -> dict[str, Any]:
        user = self._user(principal)
        now = self._now()
        pending = self.memory_service.list_memories(principal, status='pending')

        defer_map: dict[str, dict[str, Any]] = {}
        with self._ext_tx() as ext_conn:
            for row in ext_conn.execute(
                'SELECT memory_id, deferred_until, reason FROM memory_deferrals WHERE user_id=?',
                (user,),
            ):
                defer_map[row['memory_id']] = dict(row)

        results: list[dict[str, Any]] = []
        for mem in pending:
            defer = defer_map.get(mem.id)
            is_active_defer = False
            if defer:
                if defer['deferred_until'] is None:
                    is_active_defer = True
                else:
                    until_dt = _parse_aware_dt(defer['deferred_until'])
                    if until_dt and until_dt > now:
                        is_active_defer = True
            if not include_deferred and is_active_defer:
                continue
            item = mem.model_dump(mode='json')
            item['deferral'] = defer
            results.append(item)

        return {'memories': results, 'count': len(results)}

    # --- Tool 8: match_event_memories ---

    def match_event_memories(
        self,
        principal: Principal,
        *,
        schedule_id: str | None = None,
        event_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if (schedule_id is None) == (event_context is None):
            raise ChamError('validation_error')

        if schedule_id is not None:
            match_res = self.memory_service.find_opportunities(principal, schedule_id)
            candidates = [c.model_dump(mode='json') for c in match_res.candidates]
            suppressed = [s.model_dump(mode='json') for s in match_res.suppressed]
        else:
            user = self._user(principal)
            now = self._now()
            people = event_context.get('people') or []
            if not isinstance(people, list):
                raise ChamError('validation_error')
            starts_at = _parse_aware_dt(event_context.get('starts_at'))
            ends_at = _parse_aware_dt(event_context.get('ends_at'))
            synthetic_ctx = ContextEvent(
                id='external-preview',
                user_id=user,
                event_type='person_meeting',
                people=[str(p).strip() for p in people if str(p).strip()],
                starts_at=starts_at,
                ends_at=ends_at,
                observed_at=now,
                source='sample',
                title=event_context.get('title'),
                status='active',
                revision=1,
            )
            candidates, suppressed = [], []
            for mem in self.memory_service.list_memories(principal, status='pending'):
                decision = match_memory(mem, synthetic_ctx, now)
                if decision.matched:
                    candidates.append(
                        {
                            'memory_id': mem.id,
                            'memory_revision': mem.revision,
                            'context_id': synthetic_ctx.id,
                            'context_revision': synthetic_ctx.revision,
                            'evidence': decision.evidence,
                            'prep_items': mem.prep_items,
                            'action': mem.action,
                        }
                    )
                else:
                    suppressed.append({'memory_id': mem.id, 'reason': decision.suppression_reason})

        decision_mode = (
            'wait' if len(candidates) == 0 else ('propose_single' if len(candidates) == 1 else 'ask_disambiguation')
        )
        return {
            'candidates': candidates,
            'suppressed': suppressed,
            'decision_mode': decision_mode,
            'identity_note': SAME_NAME_IDENTITY_NOTE,
        }

    # --- Tool 9: link_memory_to_event ---

    def link_memory_to_event(
        self,
        principal: Principal,
        *,
        memory_id: str,
        schedule_id: str,
        expected_memory_revision: int,
        expected_schedule_revision: int,
        request_id: str,
        confirmation_token: str,
    ) -> dict[str, Any]:
        user = self._user(principal)
        payload = self.canonical_link_payload(
            memory_id=memory_id,
            schedule_id=schedule_id,
            expected_memory_revision=expected_memory_revision,
            expected_schedule_revision=expected_schedule_revision,
        )
        if not self.authority.verify_save_token(user, _canonical_hash(payload), confirmation_token):
            raise ChamError('confirmation_required')

        with self.memory_service.storage.transaction() as conn:
            mem = _memory(_owned(conn, 'memories', user, payload['memory_id']))
            if mem.revision != expected_memory_revision:
                raise ChamError('revision_conflict')
            if mem.status != 'pending':
                raise ChamError('invalid_transition')

        self._verify_live_schedule(
            principal,
            payload['schedule_id'],
            expected_schedule_revision,
            person_id=mem.trigger.person_id,
        )

        digest = _canonical_hash(payload)
        now = self._now()
        with self._ext_tx(write=True) as ext_conn:
            prev = ext_conn.execute(
                'SELECT canonical_payload_hash, result_json FROM ext_request_results WHERE user_id=? AND operation=? AND request_id=?',
                (user, 'link_memory_to_event', request_id),
            ).fetchone()
            if prev:
                if prev['canonical_payload_hash'] != digest:
                    raise ChamError('idempotency_conflict')
                return json.loads(prev['result_json'])

            ext_conn.execute(
                '''INSERT OR REPLACE INTO memory_event_links
                   (user_id, memory_id, context_id, link_status, match_reason, created_at, updated_at)
                   VALUES (?, ?, ?, 'linked', ?, ?, ?)''',
                (user, mem.id, payload['schedule_id'], f'person_meeting:{mem.trigger.person_id}', now.isoformat(), now.isoformat()),
            )
            result = {
                'memory_id': mem.id,
                'schedule_id': payload['schedule_id'],
                'status': 'linked',
            }
            ext_conn.execute(
                'INSERT INTO ext_request_results VALUES (?, ?, ?, ?, ?, ?)',
                (user, 'link_memory_to_event', request_id, digest, json.dumps(result, ensure_ascii=False), now.isoformat()),
            )
            return result

    # --- Tool 10: get_daily_briefing ---

    def get_daily_briefing(
        self,
        principal: Principal,
        *,
        target_date: str | None = None,
    ) -> dict[str, Any]:
        now = self._now()
        if target_date is None:
            day = now.astimezone(KST).date()
        else:
            try:
                day = date.fromisoformat(target_date)
            except ValueError as exc:
                raise ChamError('validation_error') from exc

        user = self._user(principal)
        with self.memory_service.storage.transaction() as conn:
            sched_rows = conn.execute(
                "SELECT * FROM context_events WHERE user_id=? AND status='active' AND scheduled_date=? ORDER BY starts_at, id",
                (user, day.isoformat()),
            ).fetchall()
        schedules = [_context(r) for r in sched_rows]
        pending_memories = self.memory_service.list_memories(principal, status='pending')
        mem_by_id = {m.id: m for m in pending_memories}

        schedule_items: list[dict[str, Any]] = []
        matched_mem_ids: set[str] = set()
        for sched in schedules:
            match_res = self.memory_service.find_opportunities(principal, sched.id)
            matched_list: list[dict[str, Any]] = []
            for cand in match_res.candidates:
                matched_mem_ids.add(cand.memory_id)
                mem = mem_by_id.get(cand.memory_id)
                matched_list.append(
                    {
                        'memory_id': cand.memory_id,
                        'action': mem.action if mem else '',
                        'prep_items': cand.prep_items,
                        'evidence': cand.evidence,
                    }
                )
            schedule_items.append(
                {
                    'schedule_id': sched.id,
                    'title': sched.title,
                    'scheduled_date': sched.scheduled_date.isoformat() if sched.scheduled_date else None,
                    'starts_at': sched.starts_at.isoformat() if sched.starts_at else None,
                    'people': sched.people,
                    'matched_memories': matched_list,
                }
            )

        due_memories: list[dict[str, Any]] = []
        unscheduled_highlights: list[dict[str, Any]] = []
        for mem in pending_memories:
            if mem.deadline and mem.deadline.astimezone(KST).date() <= day:
                due_memories.append(mem.model_dump(mode='json'))
            elif mem.id not in matched_mem_ids:
                unscheduled_highlights.append(
                    {
                        'memory_id': mem.id,
                        'action': mem.action,
                        'person_id': mem.trigger.person_id,
                        'prep_items': mem.prep_items,
                    }
                )

        return {
            'date': day.isoformat(),
            'timezone': 'Asia/Seoul',
            'schedule_items': schedule_items,
            'due_memories': due_memories,
            'unscheduled_highlights': unscheduled_highlights,
        }

    # --- PII-free Execution Trace Persistence ---

    def record_trace(
        self,
        principal: Principal,
        *,
        trigger_type: str,
        steps: list[dict[str, Any]],
        approval_state: str,
    ) -> str:
        user = self._user(principal)
        trace_id = str(uuid4())
        sanitized_steps = [
            {
                'step': int(s.get('step', idx + 1)),
                'tool': str(s.get('tool', 'unknown')),
                'status': str(s.get('status', 'ok')),
                'latency_ms': int(s.get('latency_ms', 0)),
            }
            for idx, s in enumerate(steps)
        ]
        now_iso = self._now().isoformat()
        with self._ext_tx(write=True) as ext_conn:
            ext_conn.execute(
                '''INSERT INTO agent_execution_traces
                   (user_id, trace_id, trigger_type, steps_json, approval_state, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)''',
                (user, trace_id, trigger_type, json.dumps(sanitized_steps), approval_state, now_iso),
            )
        return trace_id

    def list_traces(self, principal: Principal, *, limit: int = 20) -> list[dict[str, Any]]:
        user = self._user(principal)
        with self._ext_tx() as ext_conn:
            rows = ext_conn.execute(
                '''SELECT trace_id, trigger_type, steps_json, approval_state, created_at
                   FROM agent_execution_traces
                   WHERE user_id=? ORDER BY created_at DESC LIMIT ?''',
                (user, limit),
            ).fetchall()
        return [
            {
                'trace_id': r['trace_id'],
                'trigger_type': r['trigger_type'],
                'steps': json.loads(r['steps_json']),
                'approval_state': r['approval_state'],
                'created_at': r['created_at'],
            }
            for r in rows
        ]
