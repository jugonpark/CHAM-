from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from test_phase3_schedule import local, data


def count_rows(engine):
    with engine.storage.connect() as c: return c.execute('SELECT COUNT(*) FROM inapp_notices').fetchone()[0]


def test_before_exact_start_requery_and_acknowledgment_survive_restart(local):
    from cham.service import MemoryService
    from cham.schedule_service import ScheduleService
    schedules,engine,user,clock=local
    event=schedules.create_schedule(user,data(),'create')
    clock[0]=event.starts_at-timedelta(microseconds=1)
    schedules.refresh_notices(user); assert schedules.list_notices(user)==[]
    clock[0]=event.starts_at
    schedules.refresh_notices(user)
    first=schedules.list_notices(user)
    assert len(first)==1 and first[0].context_id==event.id
    schedules.refresh_notices(user); assert schedules.list_notices(user)==first
    assert count_rows(engine)==1
    reopened=ScheduleService(MemoryService(engine.storage.path,clock=lambda:clock[0]))
    assert reopened.list_notices(user)==first
    result=reopened.acknowledge_notice(user,first[0].id,'ack')
    assert result.status=='acknowledged'
    assert reopened.acknowledge_notice(user,first[0].id,'ack')==result
    schedules.refresh_notices(user); assert schedules.list_notices(user)==[]
    assert count_rows(engine)==1


def test_date_only_and_canceled_and_sample_never_generate_notice(local):
    from cham.models import ContextInput
    schedules,engine,user,clock=local
    payload=data();payload['start_time']=None
    schedules.create_schedule(user,payload,'date-only')
    canceled=schedules.create_schedule(user,data(),'timed')
    schedules.cancel_schedule(user,canceled.id,1,'cancel')
    engine.record_context(user,ContextInput(event_type='person_meeting',people=['민지'],observed_at=clock[0],starts_at=clock[0]),'sample')
    clock[0]=datetime(2027,1,1,tzinfo=UTC)
    schedules.refresh_notices(user)
    assert schedules.list_notices(user)==[] and count_rows(engine)==0


def test_title_edit_keeps_notice_but_time_edit_invalidates_old_generation(local):
    schedules,engine,user,clock=local
    event=schedules.create_schedule(user,data(),'create');clock[0]=event.starts_at
    schedules.refresh_notices(user); first=schedules.list_notices(user)[0]
    payload=data();payload['title']='바뀐 제목'
    edited=schedules.update_schedule(user,event.id,payload,1,'title')
    assert edited.reminder_generation==1
    assert schedules.list_notices(user)[0].title=='바뀐 제목'
    assert schedules.list_notices(user)[0].id==first.id
    payload['start_time']='18:00'
    changed=schedules.update_schedule(user,event.id,payload,2,'time')
    assert changed.reminder_generation==2 and schedules.list_notices(user)==[]
    clock[0]=changed.starts_at
    schedules.refresh_notices(user)
    assert len(schedules.list_notices(user))==1
    assert schedules.list_notices(user)[0].id != first.id and count_rows(engine)==2
    schedules.cancel_schedule(user,event.id,3,'cancel')
    assert schedules.list_notices(user)==[]


def test_acknowledgment_does_not_complete_linked_memory_and_owner_isolated(local):
    from cham.models import MemoryDraft,Trigger,Principal,ChamError
    schedules,engine,user,clock=local
    memory=engine.save_memory(user,MemoryDraft(action='자료 전달',trigger=Trigger(kind='person_meeting',person_id='민지'),confirmed=True),'save').memory
    event=schedules.create_schedule(user,data(),'create');clock[0]=event.starts_at
    schedules.refresh_notices(user);notice=schedules.list_notices(user)[0]
    other=Principal(user_id='other')
    assert schedules.list_notices(other)==[]
    with pytest.raises(ChamError,match='not_found'): schedules.acknowledge_notice(other,notice.id,'ack')
    schedules.acknowledge_notice(user,notice.id,'ack')
    assert engine.list_memories(user)==[memory]


def test_concurrent_tabs_and_long_server_gap_still_one_durable_row(local):
    from cham.service import MemoryService
    from cham.schedule_service import ScheduleService
    schedules,engine,user,clock=local
    event=schedules.create_schedule(user,data(),'create')
    clock[0]=event.starts_at+timedelta(days=3)
    reopened=ScheduleService(MemoryService(engine.storage.path,clock=lambda:clock[0]))
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda s:s.refresh_notices(user),(schedules,reopened)))
    assert len(schedules.list_notices(user))==1 and count_rows(engine)==1
    notice=schedules.list_notices(user)[0]
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda pair:pair[0].acknowledge_notice(user,notice.id,pair[1]),((schedules,'a'),(reopened,'b'))))
    assert schedules.list_notices(user)==[] and count_rows(engine)==1


def test_time_cleared_invalidates_notice_and_completed_memory_is_not_reexposed(local):
    from cham.models import MemoryDraft,Trigger
    schedules,engine,user,clock=local
    mem=engine.save_memory(user,MemoryDraft(action='완료된 일',trigger=Trigger(kind='person_meeting',person_id='민지'),confirmed=True),'save').memory
    engine.resolve_memory(user,mem.id,'completed','완료',1,'done')
    event=schedules.create_schedule(user,data(),'create');clock[0]=event.starts_at
    schedules.refresh_notices(user)
    assert len(schedules.list_notices(user))==1
    assert engine.find_opportunities(user,event.id).candidates==[]
    payload=data();payload['start_time']=None
    schedules.update_schedule(user,event.id,payload,1,'clear')
    assert schedules.list_notices(user)==[]
