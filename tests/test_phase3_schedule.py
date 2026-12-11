import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest


@pytest.fixture
def local(tmp_path):
    from cham.models import Principal
    from cham.service import MemoryService
    from cham.schedule_service import ScheduleService
    clock = [datetime(2026, 12, 11, 9, tzinfo=UTC)]
    engine = MemoryService(tmp_path/'synthetic.sqlite3', clock=lambda: clock[0])
    return ScheduleService(engine), engine, Principal(user_id='schedule-user'), clock


def data(**changes):
    return dict(title='민지와 책 이야기', scheduled_date='2026-12-12', start_time='15:00', people=['민지'], **changes)


def test_real_schedule_required_fields_no_person_and_no_invented_time(local):
    schedules, engine, user, _ = local
    event = schedules.create_schedule(user, {'title':'혼자 산책','scheduled_date':'2026-12-12','people':[]}, 'create')
    assert event.source == 'local_schedule' and event.title == '혼자 산책'
    assert event.scheduled_date.isoformat() == '2026-12-12'
    assert event.starts_at is None and event.ends_at is None and event.people == []
    assert schedules.list_schedules(user) == [event]
    assert engine.find_opportunities(user, event.id).candidates == []


@pytest.mark.parametrize('change', [{'title':''},{'scheduled_date':None},{'scheduled_date':'2026-02-30'},
                                    {'start_time':'25:00'},{'start_time':'12:00+09:00'},{'user_id':'other'},
                                    {'start_time':'15:00:30'},{'people':['민지','민수']},
                                    {'scheduled_date':'0001-01-01','start_time':'00:00'}])
def test_invalid_schedule_cannot_write(local, change):
    from cham.models import ChamError
    schedules, _, user, _ = local
    payload=data(); payload.update(change)
    with pytest.raises(ChamError, match='validation_error'):
        schedules.create_schedule(user,payload,'invalid')
    assert schedules.list_schedules(user) == []


def test_kst_midnight_is_real_time_and_utc_date_can_differ(local):
    schedules, _, user, _ = local
    payload=data(); payload.update(scheduled_date='2027-01-01',start_time='00:00')
    event=schedules.create_schedule(user,payload,'midnight')
    assert event.starts_at == datetime(2026,12,31,15,tzinfo=UTC)
    assert event.ends_at is None


def test_create_retry_excludes_server_time_and_different_payload_conflicts(local):
    from cham.models import ChamError
    schedules, _, user, clock = local
    first=schedules.create_schedule(user,data(),'save')
    clock[0] += timedelta(minutes=2)
    assert schedules.create_schedule(user,data(),'save') == first
    changed=data(); changed['title']='다른 제목'
    with pytest.raises(ChamError, match='idempotency_conflict'):
        schedules.create_schedule(user,changed,'save')
    assert len(schedules.list_schedules(user)) == 1


def test_edit_keeps_id_relinks_person_and_cancel_never_completes_memories(local):
    from cham.models import MemoryDraft,Trigger,ChamError
    schedules, engine, user, _ = local
    a=engine.save_memory(user,MemoryDraft(action='책 반납',trigger=Trigger(kind='person_meeting',person_id='민수'),confirmed=True),'a').memory
    b=engine.save_memory(user,MemoryDraft(action='자료 전달',trigger=Trigger(kind='person_meeting',person_id='민지'),confirmed=True),'b').memory
    payload=data(); payload['people']=['민수']
    event=schedules.create_schedule(user,payload,'event')
    assert [c.memory_id for c in engine.find_opportunities(user,event.id).candidates] == [a.id]
    edited=schedules.update_schedule(user,event.id,data(),1,'edit')
    assert edited.id == event.id and edited.revision == 2
    assert [c.memory_id for c in engine.find_opportunities(user,event.id).candidates] == [b.id]
    with pytest.raises(ChamError,match='revision_conflict'):
        schedules.update_schedule(user,event.id,data(),1,'stale')
    schedules.cancel_schedule(user,event.id,2,'cancel')
    assert engine.find_opportunities(user,event.id).candidates == []
    assert {m.id for m in engine.list_memories(user)} == {a.id,b.id}
    recreated=schedules.create_schedule(user,data(),'new')
    assert [c.memory_id for c in engine.find_opportunities(user,recreated.id).candidates] == [b.id]


def test_schedule_owner_and_legacy_samples_are_separate(local):
    from cham.models import Principal,ChamError,ContextInput
    schedules, engine, user, clock = local
    real=schedules.create_schedule(user,data(),'real')
    sample=engine.record_context(user,ContextInput(event_type='person_meeting',people=['민지'],observed_at=clock[0]),'sample')
    assert sample.source == 'sample'
    assert schedules.list_schedules(user) == [real]
    other=Principal(user_id='other')
    assert schedules.list_schedules(other) == []
    with pytest.raises(ChamError,match='not_found'):
        schedules.update_schedule(other,real.id,data(),1,'edit')
    with pytest.raises(ChamError,match='not_found'):
        schedules.cancel_schedule(other,real.id,1,'cancel')
    with pytest.raises(ChamError,match='not_found'):
        schedules.update_schedule(user,sample.id,data(),1,'edit-sample')


def legacy_db(path):
    from cham.storage import SCHEMA
    with sqlite3.connect(path) as c:
        for statement in SCHEMA: c.execute(statement)
        c.execute('PRAGMA user_version=1')
        c.execute('INSERT INTO context_events VALUES (?,?,?,?,?,?,?,?,?)',
                  ('old-user','old-event','person_meeting','["민수"]',None,None,'2026-12-11T01:00:00+00:00','active',1))
        c.execute('INSERT INTO request_results VALUES (?,?,?,?,?,?)',
                  ('old-user','old-op','old-key','old-hash','{}','2026-12-11T01:00:00+00:00'))


def test_v1_migration_is_explicit_and_preserves_rows_and_reopens(tmp_path):
    from cham.storage import Storage
    path=tmp_path/'legacy-synthetic.sqlite3'; legacy_db(path)
    before=path.read_bytes()
    from cham.models import ChamError
    with pytest.raises(ChamError,match='schema_migration_required'): Storage(path)
    assert path.read_bytes()==before
    store=Storage(path,allow_migration=True)
    with store.connect() as c:
        assert c.execute('PRAGMA user_version').fetchone()[0] == 2
        row=c.execute('SELECT * FROM context_events').fetchone()
        assert row['id']=='old-event' and row['source']=='sample' and row['title'] is None
        assert c.execute('SELECT canonical_payload_hash FROM request_results').fetchone()[0]=='old-hash'
    Storage(path)
    with store.connect() as c: assert c.execute('SELECT COUNT(*) FROM context_events').fetchone()[0] == 1


def test_migration_failure_rolls_back_columns_and_version(tmp_path,monkeypatch):
    import cham.storage as module
    path=tmp_path/'legacy-synthetic.sqlite3'; legacy_db(path)
    before=path.read_bytes()
    monkeypatch.setattr(module,'SCHEDULE_MIGRATION',module.SCHEDULE_MIGRATION + ('INVALID SQL FOR TEST',))
    from cham.models import ChamError
    with pytest.raises(ChamError,match='storage_error'): module.Storage(path,allow_migration=True)
    assert path.read_bytes()==before


def test_sample_retry_after_clock_moves_uses_same_server_observation(local):
    from cham.workflow import ChamLocalApp
    schedules,engine,user,clock=local
    app=ChamLocalApp(engine)
    first=app.record_local_meeting(user,people=['민수'],starts_at=None,ends_at=None,request_id='same')
    clock[0]+=timedelta(minutes=3)
    second=app.record_local_meeting(user,people=['민수'],starts_at=None,ends_at=None,request_id='same')
    assert second.context == first.context


def test_legacy_request_replays_after_opt_in_migration_and_still_rejects_different_payload(tmp_path):
    import hashlib
    from cham.models import ContextInput,Principal,ChamError
    from cham.service import MemoryService
    path=tmp_path/'legacy-requests.sqlite3'; legacy_db(path)
    payload={'event_type':'person_meeting','people':['민수'],'starts_at':None,'ends_at':None,'observed_at':'2026-12-11T01:00:00Z'}
    digest=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    result={**payload,'user_id':'old-user','id':'old-event','status':'active','revision':1}
    with sqlite3.connect(path) as c:
        c.execute('INSERT INTO request_results VALUES (?,?,?,?,?,?)',('old-user','record_context','retry',digest,json.dumps(result),'2026-12-11T01:00:00Z'))
    engine=MemoryService(path,allow_migration=True)
    event=ContextInput(event_type='person_meeting',people=['민수'],observed_at=datetime(2026,12,12,tzinfo=UTC))
    user=Principal(user_id='old-user')
    assert engine.record_context(user,event,'retry').id=='old-event'
    changed=event.model_dump();changed['people']=['민지']
    with pytest.raises(ChamError,match='idempotency_conflict'):engine.record_context(user,changed,'retry')


def test_v2_without_notice_unique_constraint_is_rejected(tmp_path):
    from cham.storage import Storage
    from cham.models import ChamError
    path=tmp_path/'invalid-v2.sqlite3'; store=Storage(path)
    with store.connect() as c:
        c.execute('DROP TABLE inapp_notices')
        c.execute('''CREATE TABLE inapp_notices(user_id TEXT,id TEXT,context_id TEXT,generation INTEGER,
                    due_at TEXT,status TEXT,created_at TEXT,acknowledged_at TEXT)''')
    before=path.read_bytes()
    with pytest.raises(ChamError,match='unsupported_schema'):Storage(path)
    assert path.read_bytes()==before
