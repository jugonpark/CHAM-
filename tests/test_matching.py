import json
from datetime import datetime

import pytest
from pydantic import ValidationError

from conftest import counts


def context(example, **changes):
    from cham.models import ContextInput
    data = dict(example['context'])
    data.update(changes)
    return ContextInput.model_validate_json(json.dumps(data))


def test_exact_person_match_has_evidence_and_reads_never_write(setup_service, example):
    service, user, draft = setup_service
    memory = service.save_memory(user, draft, 'shared-key').memory
    event = service.record_context(user, context(example), 'shared-key')
    before = counts(service)
    first = service.find_opportunities(user, event.id)
    assert len(first.candidates) == 1
    candidate = first.candidates[0]
    assert candidate.memory_id == memory.id
    assert candidate.memory_revision == 1
    assert candidate.context_id == event.id
    assert candidate.prep_items == ['책']
    assert any('민수' in evidence for evidence in candidate.evidence)
    assert service.find_opportunities(user, event.id) == first
    assert counts(service) == before
    assert service.list_memories(user)[0].revision == 1


@pytest.mark.parametrize('changes,reason', [
    ({'people':['지수']}, 'person_mismatch'),
    ({'people':['민수아빠']}, 'person_mismatch'),
    ({'event_type':'location_visit'}, 'event_type_mismatch'),
    ({'starts_at':'2026-12-09T08:00:00+09:00','ends_at':'2026-12-09T10:00:00+09:00'}, 'context_ended'),
])
def test_related_but_condition_unmet_is_suppressed(setup_service, example, changes, reason):
    service, user, draft = setup_service
    memory = service.save_memory(user, draft, 'save').memory
    event = service.record_context(user, context(example, **changes), 'event')
    result = service.find_opportunities(user, event.id)
    assert result.candidates == []
    assert [(s.memory_id,s.reason) for s in result.suppressed] == [(memory.id,reason)]


def test_time_unknown_is_preserved_and_duplicate_people_do_not_duplicate_candidates(setup_service, example):
    service, user, draft = setup_service
    service.save_memory(user, draft, 'save')
    event = service.record_context(user, context(example, people=['민수','민수'], starts_at=None, ends_at=None), 'event')
    assert event.starts_at is None and event.ends_at is None
    result = service.find_opportunities(user, event.id)
    assert len(result.candidates) == 1
    assert '준비 시각 미정' in result.candidates[0].evidence


@pytest.mark.parametrize('changes', [
    {'starts_at':'2026-12-10T15:00:00+09:00'},
    {'starts_at':'2026-12-10T12:00:00'},
    {'user_id':'user-b'},
])
def test_invalid_context_never_writes(setup_service, example, changes):
    from cham.models import ContextInput
    service, user, _ = setup_service
    data = dict(example['context'])
    data.update(changes)
    with pytest.raises(ValidationError):
        service.record_context(user, ContextInput.model_validate_json(json.dumps(data)), 'event')
    with service.storage.connect() as connection:
        assert connection.execute('SELECT COUNT(*) FROM context_events').fetchone()[0] == 0


@pytest.mark.parametrize('outcome', ['completed','canceled'])
def test_completion_or_explicit_cancel_suppresses_current_and_new_context(setup_service, example, outcome):
    service, user, draft = setup_service
    memory = service.save_memory(user, draft, 'save').memory
    first = service.record_context(user, context(example), 'event-1')
    resolved = service.resolve_memory(user, memory.id, outcome, '사용자 명시 확인', 1, 'resolve')
    assert resolved.revision == 2 and resolved.status == outcome
    assert resolved.completed_at == service.clock() if outcome == 'completed' else resolved.completed_at is None
    assert service.resolve_memory(user, memory.id, outcome, '사용자 명시 확인', 1, 'resolve') == resolved
    second = service.record_context(user, context(example), 'event-2')
    assert service.find_opportunities(user, first.id).candidates == []
    assert service.find_opportunities(user, second.id).candidates == []
    assert service.list_memories(user) == []
    assert counts(service)[1] == 2


def test_stale_revision_and_terminal_changes_do_not_write(setup_service):
    from cham.models import ChamError
    service, user, draft = setup_service
    memory = service.save_memory(user, draft, 'save').memory
    with pytest.raises(ChamError, match='revision_conflict'):
        service.resolve_memory(user, memory.id, 'completed', '완료', 2, 'bad-revision')
    assert counts(service) == (1,1,1)
    service.resolve_memory(user, memory.id, 'completed', '완료', 1, 'resolve')
    before = counts(service)
    with pytest.raises(ChamError, match='invalid_transition'):
        service.resolve_memory(user, memory.id, 'canceled', '취소', 2, 'terminal')
    assert counts(service) == before
