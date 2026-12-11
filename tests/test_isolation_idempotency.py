import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from pydantic import ValidationError

from conftest import counts
from test_matching import context


def test_cross_user_ids_are_not_found_and_never_mutate(setup_service, example):
    from cham.models import ChamError, Principal
    service, owner, draft = setup_service
    other = Principal(user_id='user-b')
    memory = service.save_memory(owner, draft, 'save').memory
    event = service.record_context(owner, context(example), 'event')
    before = counts(service)
    assert service.list_memories(other) == []
    for entity_id in (event.id, 'missing'):
        with pytest.raises(ChamError, match='^not_found$'):
            service.find_opportunities(other, entity_id)
        with pytest.raises(ChamError, match='^not_found$'):
            service.cancel_context(other, entity_id, 1, 'cancel-'+entity_id)
    for entity_id in (memory.id, 'missing'):
        with pytest.raises(ChamError, match='^not_found$'):
            service.resolve_memory(other, entity_id, 'completed', '완료', 1, 'resolve-'+entity_id)
    assert counts(service) == before
    assert service.list_memories(owner) == [memory]
    own_event = service.record_context(other, context(example), 'event')
    assert service.find_opportunities(other, own_event.id).candidates == []


def test_principal_is_required_and_invalid_request_ids_do_not_write(setup_service):
    from cham.models import ChamError
    service, user, draft = setup_service
    with pytest.raises(ChamError, match='^validation_error$'):
        service.save_memory(None, draft, 'save')
    for request_id in ('', '  ', 1, True):
        with pytest.raises(ChamError, match='^validation_error$'):
            service.save_memory(user, draft, request_id)
    assert counts(service) == (0,0,0)


@pytest.mark.parametrize('user_id', [' user-a','user-a ','  ','\tuser-a'])
def test_principal_whitespace_variants_cannot_reach_owner(setup_service, user_id):
    from cham.models import ChamError
    service, user, draft = setup_service
    service.save_memory(user, draft, 'save')
    before = counts(service)
    with pytest.raises(ChamError, match='^validation_error$'):
        service.list_memories({'user_id':user_id})
    assert counts(service) == before


def test_validation_error_does_not_expose_input(setup_service):
    from cham.models import ChamError, MemoryDraft
    service, user, draft = setup_service
    sensitive = 'synthetic-private-phrase-1829'
    data = draft.model_dump()
    data['confirmed'] = sensitive
    with pytest.raises(ChamError, match='^validation_error$') as error:
        service.save_memory(user, data, 'save')
    assert sensitive not in str(error.value)
    assert counts(service) == (0,0,0)
    with pytest.raises(ValidationError) as raw:
        MemoryDraft.model_validate(data)
    assert sensitive not in str(raw.value)


def test_composite_foreign_key_blocks_cross_user_link(setup_service):
    service, user, draft = setup_service
    memory = service.save_memory(user, draft, 'save').memory
    for _ in range(2):
        with service.storage.connect() as connection:
            assert connection.execute('PRAGMA foreign_keys').fetchone()[0] == 1
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute('INSERT INTO memory_history VALUES (?,?,?,?,?,?,?)',
                                   ('user-b',memory.id,2,'pending','completed','synthetic','2026-12-09T01:00:00Z'))
    assert counts(service) == (1,1,1)


def test_fault_rolls_back_memory_history_and_request(setup_service):
    from cham.models import ChamError
    service, user, draft = setup_service
    with service.storage.connect() as connection:
        connection.execute("CREATE TRIGGER reject_request BEFORE INSERT ON request_results BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
    with pytest.raises(ChamError, match='^storage_error$'):
        service.save_memory(user, draft, 'save')
    assert counts(service) == (0,0,0)
    with service.storage.connect() as connection:
        connection.execute('DROP TRIGGER reject_request')
    assert service.save_memory(user, draft, 'save').memory.status == 'pending'
    assert counts(service) == (1,1,1)


def test_two_connections_same_request_create_once(setup_service):
    from cham.service import MemoryService
    service, user, draft = setup_service
    second = MemoryService(service.storage.path, service.clock)
    barrier = Barrier(2)

    def save(instance):
        barrier.wait(timeout=5)
        return instance.save_memory(user, draft, 'save')

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, (service,second)))
    assert results[0] == results[1]
    assert counts(service) == (1,1,1)


def test_competing_revisions_only_one_mutation_wins(setup_service):
    from cham.models import ChamError
    from cham.service import MemoryService
    service, user, draft = setup_service
    second = MemoryService(service.storage.path, service.clock)
    memory = service.save_memory(user, draft, 'save').memory
    barrier = Barrier(2)

    def resolve(pair):
        instance, outcome = pair
        barrier.wait(timeout=5)
        try:
            return instance.resolve_memory(user, memory.id, outcome, '명시 확인', 1, outcome).status
        except ChamError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(resolve, ((service,'completed'),(second,'canceled'))))
    assert results.count('revision_conflict') == 1
    assert len(set(results) & {'completed','canceled'}) == 1
    assert counts(service) == (1,2,2)


def test_locked_database_returns_bounded_storage_busy(setup_service):
    from cham.models import ChamError
    service, user, draft = setup_service
    with service.storage.connect() as blocker:
        blocker.execute('BEGIN IMMEDIATE')
        with pytest.raises(ChamError, match='^storage_busy$'):
            service.save_memory(user, draft, 'save')
        blocker.rollback()
    assert counts(service) == (0,0,0)


def test_new_process_recovers_file_without_duplicate_save(setup_service, example):
    service, user, draft = setup_service
    saved = service.save_memory(user, draft, 'save')
    event = service.record_context(user, context(example), 'event')
    service.resolve_memory(user, saved.memory.id, 'completed', '완료', 1, 'resolve')
    code = '''
import json, sys
from cham.models import Principal, MemoryDraft
from cham.service import MemoryService
s = MemoryService(sys.argv[1])
u = Principal(user_id='user-a')
rows = s.list_memories(u, 'completed')
assert len(rows) == 1 and rows[0].revision == 2
assert s.find_opportunities(u, sys.argv[2]).candidates == []
replayed = s.save_memory(u, MemoryDraft.model_validate_json(sys.argv[3]), 'save')
assert replayed.memory.id == sys.argv[4] and replayed.memory.status == 'pending'
with s.storage.connect() as c:
    assert c.execute('SELECT COUNT(*) FROM request_results').fetchone()[0] == 3
print('PROCESS_RECOVERY_PASS')
'''
    result = subprocess.run([sys.executable,'-c',code,str(service.storage.path),event.id,
                             json.dumps(example['draft']),saved.memory.id],
                            capture_output=True, text=True, encoding='utf-8', env=os.environ.copy(), timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'PROCESS_RECOVERY_PASS'


@pytest.mark.parametrize('operation', ['record_context','cancel_context','resolve_memory'])
def test_other_write_operations_reject_reused_key_with_different_payload(setup_service, example, operation):
    from cham.models import ChamError
    service, user, draft = setup_service
    memory = service.save_memory(user, draft, 'save').memory
    event = service.record_context(user, context(example), 'event')
    if operation == 'record_context':
        first = lambda: service.record_context(user, context(example), 'key')
        changed = lambda: service.record_context(user, context(example, people=['지수']), 'key')
    elif operation == 'cancel_context':
        first = lambda: service.cancel_context(user, event.id, 1, 'key')
        changed = lambda: service.cancel_context(user, event.id, 2, 'key')
    else:
        first = lambda: service.resolve_memory(user, memory.id, 'completed', '완료', 1, 'key')
        changed = lambda: service.resolve_memory(user, memory.id, 'canceled', '취소', 1, 'key')
    expected = first()
    before = counts(service)
    with pytest.raises(ChamError, match='^idempotency_conflict$'):
        changed()
    assert counts(service) == before
    assert first() == expected


def test_read_snapshot_is_consistent_during_concurrent_cancel_and_completion(setup_service, example, monkeypatch):
    import cham.service as module
    service, user, draft = setup_service
    memory = service.save_memory(user, draft, 'save').memory
    event = service.record_context(user, context(example), 'event')
    with service.storage.connect() as connection:
        assert connection.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
    entered, release = Event(), Event()
    real_match = module.match_memory

    def paused_match(*args):
        entered.set()
        assert release.wait(timeout=5)
        return real_match(*args)

    # Pause the real matcher only to coordinate actual SQLite readers/writers.
    monkeypatch.setattr(module, 'match_memory', paused_match)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(service.find_opportunities, user, event.id)
        try:
            assert entered.wait(timeout=5)
            service.cancel_context(user, event.id, 1, 'cancel')
            service.resolve_memory(user, memory.id, 'completed', '완료', 1, 'resolve')
        finally:
            release.set()
        snapshot = reading.result(timeout=5)
    assert len(snapshot.candidates) == 1
    assert snapshot.candidates[0].memory_revision == 1
    assert snapshot.candidates[0].context_revision == 1
    assert service.find_opportunities(user, event.id).candidates == []
