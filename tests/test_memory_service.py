import sqlite3

import pytest
from pydantic import ValidationError

from conftest import counts


def test_missing_deadline_stays_null_and_save_replay_is_one_change(setup_service):
    service, user, draft = setup_service
    first = service.save_memory(user, draft, 'save-1')
    assert first.memory.deadline is None
    assert first.memory.status == 'pending'
    assert first.memory.revision == 1
    assert service.save_memory(user, draft, 'save-1') == first
    assert service.list_memories(user) == [first.memory]
    assert counts(service) == (1, 1, 1)


def test_unconfirmed_draft_never_writes(setup_service):
    from cham.models import MemoryDraft, ChamError
    service, user, draft = setup_service
    data = draft.model_dump()
    data['confirmed'] = False
    with pytest.raises(ChamError, match='confirmation_required'):
        service.save_memory(user, MemoryDraft.model_validate(data), 'save-1')
    assert counts(service) == (0, 0, 0)


@pytest.mark.parametrize('change', [
    {'action':'  '}, {'trigger':{'kind':'unknown','person_id':'민수'}},
    {'user_id':'user-b'}, {'confirmed':'true'}, {'deadline':'2026-12-11'},
    {'prep_items':['']},
])
def test_invalid_draft_never_writes(setup_service, change):
    from cham.models import ChamError
    service, user, draft = setup_service
    data = draft.model_dump()
    data.update(change)
    with pytest.raises(ChamError, match='^validation_error$'):
        service.save_memory(user, data, 'save-1')
    assert counts(service) == (0, 0, 0)


def test_same_key_different_payload_is_conflict(setup_service):
    from cham.models import ChamError
    service, user, draft = setup_service
    first = service.save_memory(user, draft, 'save-1')
    data = draft.model_dump()
    data['action'] = '다른 책 돌려주기'
    with pytest.raises(ChamError, match='idempotency_conflict'):
        service.save_memory(user, data, 'save-1')
    assert service.list_memories(user) == [first.memory]
    assert counts(service) == (1, 1, 1)


def test_same_text_different_requests_are_distinct_intentions(setup_service):
    service, user, draft = setup_service
    a = service.save_memory(user, draft, 'save-1')
    b = service.save_memory(user, draft, 'save-2')
    assert a.memory.id != b.memory.id
    assert len(service.list_memories(user)) == 2


def test_other_user_request_key_is_independent(setup_service):
    from cham.models import Principal
    service, user, draft = setup_service
    a = service.save_memory(user, draft, 'save-1')
    b = service.save_memory(Principal(user_id='user-b'), draft, 'save-1')
    assert a.memory.id != b.memory.id
    assert service.list_memories(user) == [a.memory]
    assert counts(service) == (2, 2, 2)


def test_unsupported_schema_preserves_existing_file(tmp_path):
    from cham.models import ChamError
    from cham.service import MemoryService
    path = tmp_path / 'existing.sqlite3'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE private_data(value TEXT)')
        connection.execute('INSERT INTO private_data VALUES (?)', ('synthetic',))
        connection.execute('PRAGMA user_version=99')
    before = path.read_bytes()
    with pytest.raises(ChamError, match='unsupported_schema'):
        MemoryService(path)
    assert path.read_bytes() == before


def test_unversioned_existing_schema_is_not_initialized(tmp_path):
    from cham.models import ChamError
    from cham.service import MemoryService
    path = tmp_path / 'existing.sqlite3'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE private_data(value TEXT)')
    before = path.read_bytes()
    with pytest.raises(ChamError, match='unsupported_schema'):
        MemoryService(path)
    assert path.read_bytes() == before


def test_view_only_existing_database_is_preserved(tmp_path):
    from cham.models import ChamError
    from cham.service import MemoryService
    path = tmp_path / 'view-only.sqlite3'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE VIEW private_view AS SELECT 1')
    before = path.read_bytes()
    with pytest.raises(ChamError, match='unsupported_schema'):
        MemoryService(path)
    assert path.read_bytes() == before
