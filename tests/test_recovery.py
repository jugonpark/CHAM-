from conftest import counts
from test_matching import context


def test_cancel_context_preserves_memory_and_rematches_new_meeting(setup_service, example):
    service, user, draft = setup_service
    memory = service.save_memory(user, draft, 'save').memory
    event = service.record_context(user, context(example), 'event-1')
    assert len(service.find_opportunities(user, event.id).candidates) == 1
    canceled = service.cancel_context(user, event.id, 1, 'cancel')
    assert canceled.status == 'canceled' and canceled.revision == 2
    assert service.cancel_context(user, event.id, 1, 'cancel') == canceled
    assert service.list_memories(user) == [memory]
    assert service.find_opportunities(user, event.id).candidates == []
    second = service.record_context(user, context(example), 'event-2')
    assert [c.memory_id for c in service.find_opportunities(user, second.id).candidates] == [memory.id]
    assert counts(service)[1] == 1


def test_cancel_other_person_context_has_no_effect(setup_service, example):
    service, user, draft = setup_service
    service.save_memory(user, draft, 'save')
    target = service.record_context(user, context(example), 'event-1')
    other = service.record_context(user, context(example, people=['지수']), 'event-2')
    service.cancel_context(user, other.id, 1, 'cancel')
    assert len(service.find_opportunities(user, target.id).candidates) == 1


def test_reopen_file_keeps_completion_and_request_result(setup_service, example):
    from cham.service import MemoryService
    service, user, draft = setup_service
    saved = service.save_memory(user, draft, 'save')
    event = service.record_context(user, context(example), 'event')
    completed = service.resolve_memory(user, saved.memory.id, 'completed', '완료', 1, 'resolve')
    reopened = MemoryService(service.storage.path, service.clock)
    assert reopened.save_memory(user, draft, 'save') == saved
    assert reopened.record_context(user, context(example), 'event') == event
    assert reopened.list_memories(user, 'completed') == [completed]
    assert reopened.find_opportunities(user, event.id).candidates == []
    assert reopened.resolve_memory(user, saved.memory.id, 'completed', '완료', 1, 'resolve') == completed


def test_canceled_context_and_pending_memory_survive_reopen(setup_service, example):
    from cham.service import MemoryService
    service, user, draft = setup_service
    memory = service.save_memory(user, draft, 'save').memory
    event = service.record_context(user, context(example), 'event')
    service.cancel_context(user, event.id, 1, 'cancel')
    reopened = MemoryService(service.storage.path, service.clock)
    assert reopened.list_memories(user) == [memory]
    assert reopened.find_opportunities(user, event.id).candidates == []
