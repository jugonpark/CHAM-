import hashlib
import json
from datetime import UTC, datetime
from functools import wraps
from uuid import uuid4

from pydantic import AwareDatetime, TypeAdapter, ValidationError

from .matching import match_memory
from .models import (Candidate, ChamError, ContextEvent, ContextInput, Identifier,
                     MatchResult, Memory, MemoryDraft, MemoryFilter, Principal,
                     Request, Resolution, Revision, SaveResult, Suppressed)
from .storage import Storage


def _validated(method):
    @wraps(method)
    def boundary(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except ValidationError:
            raise ChamError('validation_error') from None
    return boundary


def _memory(row):
    data = dict(row)
    data['trigger'] = json.loads(data.pop('trigger_json'))
    data['prep_items'] = json.loads(data.pop('prep_items_json'))
    return Memory.model_validate_json(json.dumps(data))


def _context(row):
    data = dict(row)
    data['people'] = json.loads(data.pop('people_json'))
    return ContextEvent.model_validate_json(json.dumps(data))


def _id(value):
    return TypeAdapter(Identifier).validate_python(value, strict=True)


def _owned(connection, table, user, entity_id):
    # Table names are fixed internally, never taken from a tool argument.
    row = connection.execute(f'SELECT * FROM {table} WHERE user_id=? AND id=?', (user, entity_id)).fetchone()
    if row is None:
        raise ChamError('not_found')
    return row


class MemoryService:
    def __init__(self, db_path, clock=lambda: datetime.now(UTC), *, allow_migration=False):
        self.storage = Storage(db_path, allow_migration=allow_migration)
        self.clock = clock

    @_validated
    def save_memory(self, principal, draft, request_id):
        draft = MemoryDraft.model_validate(draft)
        if not draft.confirmed:
            raise ChamError('confirmation_required')

        def save(connection, user, now):
            memory = Memory(id=str(uuid4()), user_id=user, action=draft.action,
                            trigger=draft.trigger, prep_items=draft.prep_items, deadline=draft.deadline,
                            status='pending', revision=1, completed_at=None, created_at=now, updated_at=now)
            connection.execute(
                '''INSERT INTO memories VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                (user, memory.id, memory.action, memory.trigger.model_dump_json(), json.dumps(memory.prep_items),
                 memory.deadline.isoformat() if memory.deadline else None, memory.confirmation_state,
                 memory.status, memory.revision, None, now.isoformat(), now.isoformat()))
            self._history(connection, memory, None, 'confirmed_save', now)
            return SaveResult(memory=memory, saved=True)

        return self._write(principal, 'save_memory', request_id, draft.model_dump(mode='json'), SaveResult, save)

    @_validated
    def list_memories(self, principal, status='pending'):
        user = Principal.model_validate(principal).user_id
        status = MemoryFilter(status=status).status
        with self.storage.transaction() as connection:
            return [_memory(row) for row in connection.execute(
                'SELECT * FROM memories WHERE user_id=? AND status=? ORDER BY created_at,id', (user, status))]

    @_validated
    def record_context(self, principal, event, request_id):
        event = ContextInput.model_validate(event)
        if event.source != 'sample':
            raise ChamError('validation_error')

        def record(connection, user, now):
            saved = ContextEvent(**event.model_dump(), id=str(uuid4()), user_id=user, status='active', revision=1)
            connection.execute('''INSERT INTO context_events
                               (user_id,id,event_type,people_json,starts_at,ends_at,observed_at,status,revision)
                               VALUES (?,?,?,?,?,?,?,?,?)''',
                               (user, saved.id, saved.event_type, json.dumps(saved.people),
                                saved.starts_at.isoformat() if saved.starts_at else None,
                                saved.ends_at.isoformat() if saved.ends_at else None,
                                saved.observed_at.isoformat(), saved.status, saved.revision))
            return saved

        payload = event.model_dump(mode='json')
        payload.pop('observed_at')
        return self._write(principal, 'record_context', request_id, payload, ContextEvent, record)

    @_validated
    def find_opportunities(self, principal, context_id):
        user = Principal.model_validate(principal).user_id
        context_id = _id(context_id)
        now = self._now()
        with self.storage.transaction() as connection:
            context = _context(_owned(connection, 'context_events', user, context_id))
            candidates, suppressed = [], []
            for row in connection.execute('SELECT * FROM memories WHERE user_id=? ORDER BY created_at,id', (user,)):
                memory = _memory(row)
                decision = match_memory(memory, context, now)
                if decision.matched:
                    candidates.append(Candidate(memory_id=memory.id, memory_revision=memory.revision,
                                                context_id=context.id, context_revision=context.revision,
                                                evidence=decision.evidence, prep_items=memory.prep_items))
                else:
                    suppressed.append(Suppressed(memory_id=memory.id, reason=decision.suppression_reason))
            return MatchResult(candidates=candidates, suppressed=suppressed)

    @_validated
    def resolve_memory(self, principal, memory_id, outcome, reason, expected_revision, request_id):
        memory_id = _id(memory_id)
        resolution = Resolution(outcome=outcome, reason=reason, expected_revision=expected_revision)

        def resolve(connection, user, now):
            old = _memory(_owned(connection, 'memories', user, memory_id))
            if old.revision != resolution.expected_revision:
                raise ChamError('revision_conflict')
            if old.status != 'pending':
                raise ChamError('invalid_transition')
            connection.execute('''UPDATE memories SET status=?, revision=revision+1,
                                  completed_at=?, updated_at=? WHERE user_id=? AND id=? AND revision=?''',
                               (resolution.outcome, now.isoformat() if resolution.outcome == 'completed' else None,
                                now.isoformat(), user, memory_id, resolution.expected_revision))
            changed = _memory(_owned(connection, 'memories', user, memory_id))
            self._history(connection, changed, old.status, resolution.reason, now)
            return changed

        payload = {'memory_id': memory_id, **resolution.model_dump(mode='json')}
        return self._write(principal, 'resolve_memory', request_id, payload, Memory, resolve)

    @_validated
    def cancel_context(self, principal, context_id, expected_revision, request_id):
        context_id = _id(context_id)
        revision = Revision(expected_revision=expected_revision).expected_revision

        def cancel(connection, user, now):
            old = _context(_owned(connection, 'context_events', user, context_id))
            if old.revision != revision:
                raise ChamError('revision_conflict')
            if old.status != 'active':
                raise ChamError('invalid_transition')
            connection.execute('''UPDATE context_events SET status='canceled', revision=revision+1
                                  WHERE user_id=? AND id=? AND revision=?''', (user, context_id, revision))
            connection.execute("UPDATE inapp_notices SET status='invalidated' WHERE user_id=? AND context_id=? AND status='pending'",
                               (user,context_id))
            return _context(_owned(connection, 'context_events', user, context_id))

        return self._write(principal, 'cancel_context', request_id,
                           {'context_id': context_id, 'expected_revision': revision}, ContextEvent, cancel)

    def _now(self):
        return TypeAdapter(AwareDatetime).validate_python(self.clock(), strict=True).astimezone(UTC)

    def _write(self, principal, operation, request_id, payload, result_type, mutation):
        user = Principal.model_validate(principal).user_id
        key = Request(request_id=request_id).request_id
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                          separators=(',', ':')).encode('utf-8')).hexdigest()
        with self.storage.transaction(write=True) as connection:
            previous = connection.execute(
                'SELECT * FROM request_results WHERE user_id=? AND operation=? AND request_id=?',
                (user, operation, key)).fetchone()
            if previous:
                if previous['canonical_payload_hash'] != digest:
                    if operation != 'record_context' or not self._legacy_context_replay(previous,payload):
                        raise ChamError('idempotency_conflict')
                return result_type.model_validate_json(previous['result_json'])
            now = self._now()
            result = mutation(connection, user, now)
            connection.execute('INSERT INTO request_results VALUES (?,?,?,?,?,?)',
                               (user, operation, key, digest, result.model_dump_json(), now.isoformat()))
            return result

    @staticmethod
    def _legacy_context_replay(previous, payload):
        try:
            cached = ContextEvent.model_validate_json(previous['result_json']).model_dump(mode='json')
        except ValidationError:
            return False
        stable = {key: cached[key] for key in ContextInput.model_fields if key != 'observed_at'}
        old = {key: cached[key] for key in ('event_type','people','starts_at','ends_at','observed_at')}
        digest = hashlib.sha256(json.dumps(old,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        return stable == payload and previous['canonical_payload_hash'] == digest

    @staticmethod
    def _history(connection, memory, previous_status, reason, now):
        connection.execute('INSERT INTO memory_history VALUES (?,?,?,?,?,?,?)',
                           (memory.user_id, memory.id, memory.revision, previous_status,
                            memory.status, reason, now.isoformat()))
