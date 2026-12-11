import json
import threading
import urllib.error
import urllib.request
from datetime import UTC,datetime

import pytest


@pytest.fixture
def web(tmp_path):
    from cham.web_mvp import create_web_server
    clock=[datetime(2026,12,11,9,tzinfo=UTC)]
    server=create_web_server(tmp_path/'web-synthetic.sqlite3',port=0,clock=lambda:clock[0])
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    def call(method,path,payload=None):
        request=urllib.request.Request('http://127.0.0.1:'+str(server.server_address[1])+path,
            data=json.dumps(payload,ensure_ascii=False).encode('utf-8') if payload is not None else None,
            headers={'Content-Type':'application/json'},method=method)
        try:
            with urllib.request.urlopen(request,timeout=5) as r:return r.status,json.load(r)
        except urllib.error.HTTPError as r:return r.code,json.load(r)
    yield call,clock
    server.shutdown();server.server_close();thread.join(3)


def test_schedule_home_sorted_linked_and_updated_without_losing_memory(web):
    call,clock=web
    status,initial=call('GET','/api/state')
    assert status==200 and initial['schedules']==[]
    assert initial['show_schedule_example'] is True
    _,proposed=call('POST','/api/propose',{'utterance':'민지 만나면 우산 돌려줘야지'})
    _,saved=call('POST','/api/memories/confirm',{'proposal':proposed['proposals'][0],'approved':True,'request_id':'memory'})
    memory=saved['memory']['id']
    late={'title':'민지와 약속','scheduled_date':'2026-12-12','start_time':'15:00','people':['민지']}
    status,result=call('POST','/api/schedules',{'schedule':late,'request_id':'late'})
    assert status==200
    event=result['schedule']
    early={'title':'혼자 산책','scheduled_date':'2026-12-12','start_time':'09:00','people':[]}
    assert call('POST','/api/schedules',{'schedule':early,'request_id':'early'})[0]==200
    _,state=call('GET','/api/state')
    assert state['show_schedule_example'] is False
    assert [e['title'] for e in state['schedule_groups']['upcoming']]==['혼자 산책','민지와 약속']
    assert state['schedule_groups']['upcoming'][1]['linked_memories'][0]['memory_id']==memory
    assert '민지' in state['people_options']
    changed=dict(late,title='변경된 약속',people=[])
    status,result=call('POST','/api/schedules/update',{'context_id':event['id'],'expected_revision':1,'schedule':changed,'request_id':'edit'})
    assert status==200 and result['schedule']['id']==event['id']
    assert call('POST','/api/schedules/update',{'context_id':event['id'],'expected_revision':1,'schedule':changed,'request_id':'stale'})[0]==409
    _,state=call('GET','/api/state')
    assert all(not e['linked_memories'] for e in state['schedules'])
    assert memory in [m['memory_id'] for m in state['waiting_items']]
    assert call('POST','/api/schedules/cancel',{'context_id':event['id'],'expected_revision':2,'request_id':'cancel'})[0]==200


def test_due_notices_are_durable_cards_and_ack_does_not_repeat(web):
    call,clock=web
    draft={'title':'<img src=x onerror=alert(1)>','scheduled_date':'2026-12-11','start_time':'18:00','people':[]}
    _,result=call('POST','/api/schedules',{'schedule':draft,'request_id':'schedule'})
    event=result['schedule']
    assert call('POST','/api/notices/refresh',{})[0]==200
    _,state=call('GET','/api/state')
    assert len(state['inapp_notices'])==1
    notice=state['inapp_notices'][0]
    assert notice['title']==draft['title'] and notice['context_id']==event['id']
    assert call('POST','/api/notices/ack',{'notice_id':notice['id'],'request_id':'ack'})[0]==200
    call('POST','/api/notices/refresh',{})
    assert call('GET','/api/state')[1]['inapp_notices']==[]


def test_api_requires_title_date_and_request_key_and_keeps_sample_separate(web):
    call,_=web
    assert call('POST','/api/schedules',{'schedule':{'title':'제목만'},'request_id':'bad'})[0]==400
    assert call('POST','/api/schedules',{'schedule':{'title':'산책','scheduled_date':'2026-12-12'}})[0]==400
    assert call('POST','/api/meetings',{'person':'민수','request_id':'sample'})[0]==200
    _,state=call('GET','/api/state')
    assert state['schedules']==[] and len(state['active_meetings'])==1


def test_ui_contains_dedicated_schedule_view_and_persistent_card_controls():
    from cham.web_ui import MOBILE_HTML
    assert 'id="scheduleView"' in MOBILE_HTML
    assert 'id="scheduleTitle"' in MOBILE_HTML and 'id="scheduleDate"' in MOBILE_HTML
    assert 'id="scheduleTime"' in MOBILE_HTML and 'id="schedulePerson"' in MOBILE_HTML
    assert 'id="inappNotices"' in MOBILE_HTML and '확인했어요' in MOBILE_HTML
    assert 'visibilitychange' in MOBILE_HTML and 'pageshow' in MOBILE_HTML
    assert '연결하지 못했어요' in MOBILE_HTML and '다시 시도' in MOBILE_HTML
    assert 'innerHTML' not in MOBILE_HTML


def test_sample_route_cannot_cancel_real_schedule(web):
    call,_=web
    _,created=call('POST','/api/schedules',{'schedule':{'title':'정식 약속','scheduled_date':'2026-12-12','people':['민지']},'request_id':'create'})
    event=created['schedule']
    status,result=call('POST','/api/meetings/cancel',{'context_id':event['id'],'expected_revision':1,'request_id':'bad-route'})
    assert status==400 and result['error']=='not_found'
    _,state=call('GET','/api/state')
    assert len(state['schedules'])==1 and state['schedules'][0]['status']=='active'


def test_past_schedule_cannot_attach_a_new_memory(web):
    call,_=web
    call('POST','/api/schedules',{'schedule':{'title':'지난 만남','scheduled_date':'2026-12-10','people':['민지']},'request_id':'past'})
    _,proposed=call('POST','/api/propose',{'utterance':'민지 만나면 우산 돌려줘야지'})
    call('POST','/api/memories/confirm',{'proposal':proposed['proposals'][0],'approved':True,'request_id':'memory'})
    _,state=call('GET','/api/state')
    assert state['schedule_groups']['past'][0]['linked_memories']==[]
    assert len(state['waiting_items'])==1


def test_storage_busy_is_retryable_not_definite_validation_failure(web,monkeypatch):
    from cham.service import MemoryService
    from cham.models import ChamError
    call,_=web
    def busy(*args,**kwargs):raise ChamError('storage_busy')
    monkeypatch.setattr(MemoryService,'_write',busy)
    status,result=call('POST','/api/schedules',{'schedule':{'title':'잠금 재시도','scheduled_date':'2026-12-12'},'request_id':'stable'})
    assert status==503 and result['error']=='storage_busy'


def test_default_launch_uses_dedicated_persistent_path_without_opening_user_db(monkeypatch):
    from pathlib import Path
    import cham.web_mvp as module
    captured=[]
    class FakeServer:
        server_address=('127.0.0.1',0)
        def serve_forever(self):raise KeyboardInterrupt
        def shutdown(self):pass
        def server_close(self):pass
    def create(db_path,**kwargs):
        captured.append(db_path)
        return FakeServer()
    monkeypatch.setattr(module,'create_web_server',create)
    assert module.main([])==0
    assert captured==[Path(module.__file__).resolve().parents[2]/'data'/'cham_local_schedule.sqlite3']
