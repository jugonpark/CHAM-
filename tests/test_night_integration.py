"""Same synthetic account request path combines reliability, schedules, mascot and completion."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from google_home_fault_fixture import FaultApp
from test_google_account import BASE
from test_google_home import home, client, login, headers, draft, save, state
from test_google_home_schedule import create_schedule
from test_mascot_ui import run_visibility


def test_account_home_serves_same_origin_mascot_without_unhiding_private_api(home):
    app,_,_,_=home
    with client(app) as c:
        asset=c.get('/assets/cham-sparrow-96.png')
        assert asset.status_code==200
        assert asset.headers['content-type']=='image/png'
        import cham.google_home
        assert asset.content==(Path(cham.google_home.__file__).parent/'assets/cham-sparrow-96.png').read_bytes()
        assert c.get('/api/state').status_code==401
        login(c)
        html=c.get('/').text
        assert html.count('id="recallMascot"')==1
        assert '#scheduleSection,#scheduleView' not in html
        assert 'BEGIN GOOGLE WRITE RECOVERY' in html and 'BEGIN GOOGLE TAB GUARD' in html
        assert '일정 연결은 아직 지원하지 않아요' not in html


def test_commit_response_loss_cancel_reconnect_complete_and_no_gmail(tmp_path):
    app=FaultApp(BASE,tmp_path/'synthetic-integrated.sqlite3')
    with TestClient(app,base_url=BASE,follow_redirects=False,raise_server_exceptions=False) as c:
        login(c); proposal=draft(c)
        app.mode='after'
        with pytest.raises(ValueError): save(c,proposal,'lost-write').json()
        memory=save(c,proposal,'lost-write').json()['memory']
        assert len(state(c)['waiting_items'])==1 and not run_visibility(state(c))
        today=state(c)['today']
        a=create_schedule(c,title='합성 약속 A',scheduled_date=today,start_time=None,request_id='a')
        assert a.status_code==200,a.text
        a=a.json()['schedule']
        assert a['starts_at'] is None
        assert run_visibility(state(c))
        assert len(state(c)['now_items'])==1
        cancel=c.post('/api/schedules/cancel',json={'context_id':a['id'],'expected_revision':a['revision'],'request_id':'cancel-a'},headers=headers(c))
        assert cancel.status_code==200
        assert not run_visibility(state(c))
        assert state(c)['waiting_items'][0]['memory_id']==memory['id']
        assert create_schedule(c,title='합성 약속 B',scheduled_date=today,start_time=None,request_id='b').status_code==200
        assert state(c)['now_items'][0]['memory_id']==memory['id']
        assert state(c)['now_items'][0]['reconnected'] and run_visibility(state(c))
        payload={'memory_id':memory['id'],'expected_revision':memory['revision'],'request_id':'done'}
        assert c.post('/api/memories/complete',json=payload,headers=headers(c)).status_code==200
        assert c.post('/api/memories/complete',json=payload,headers=headers(c)).status_code==200
        assert not run_visibility(state(c))
        assert create_schedule(c,title='합성 약속 C',scheduled_date=today,start_time=None,request_id='c').status_code==200
        assert state(c)['now_items']==state(c)['waiting_items']==[]
        assert app.provider.profile_calls==app.provider.mail_calls==0


def test_personless_schedule_stays_unmatched_and_memory_requires_explicit_approval(home):
    app,_,_,_=home
    with client(app) as c:
        login(c); p=draft(c)
        assert save(c,p,'unapproved',approved=False).status_code==200
        assert state(c)['waiting_items']==[]
        assert save(c,p,'approved').status_code==200
        r=create_schedule(c,title='합성 혼자 할 일',scheduled_date=state(c)['today'],people=[],start_time=None)
        assert r.status_code==200,r.text
        s=state(c)
        assert s['schedules'][0]['starts_at'] is None
        assert s['schedules'][0]['people']==[] and s['now_items']==[]
        assert len(s['waiting_items'])==1 and not run_visibility(s)


@pytest.mark.parametrize('field',['user_id','google_sub','principal','account_id'])
def test_nested_schedule_owner_injection_and_revision_bool_rejected(home,field):
    app,_,_,_=home
    with client(app) as c:
        login(c)
        r=c.post('/api/schedules',json={'schedule':{'title':'합성','scheduled_date':state(c)['today'],field:'forged-owner'},'request_id':'forged'},headers=headers(c))
        assert r.status_code==422
        assert state(c)['schedules']==[]
