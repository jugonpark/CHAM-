"""Real ASGI entry-point tests; no real OAuth/network/production data."""
import sqlite3
from datetime import datetime

from test_reminder_integration_http import home, _client, _login, _headers, _ts
from test_reminder_integration_sync import _ctrl, _kst, _save_memory, _create_schedule


def seed(client):
    headers=_headers(client)
    proposal=client.post('/api/propose',json={'utterance':'민지 만나면 우산 돌려줄래'},headers=headers).json()['proposals'][0]
    saved=client.post('/api/memories/confirm',json={'proposal':proposal,'approved':True,'request_id':'synthetic-memory'},headers=headers)
    assert saved.status_code==200
    scheduled=client.post('/api/schedules',json={'schedule':{'title':'합성 민지 약속','scheduled_date':'2026-12-12','start_time':'15:00','people':['민지']},'request_id':'synthetic-schedule'},headers=headers)
    assert scheduled.status_code==200
    return saved.json()['memory'],scheduled.json()['schedule']


def dump(path):
    with sqlite3.connect(path) as conn:
        return '\n'.join(conn.iterdump())


def test_http_reads_do_not_change_database_or_call_mail(home):
    app,provider,path,now=home
    with _client(app) as a,_client(app) as b:
        _login(a,'a');_login(b,'b');seed(a)
        now[0]=_ts(14,30)
        before=dump(path)
        for _ in range(5):
            assert a.get('/api/state',headers=_headers(a)).json()['briefing_reminder'] is not None
            assert b.get('/api/state',headers=_headers(b)).json()['briefing_reminder'] is None
        assert dump(path)==before
        assert provider.profile_calls==0 and provider.mail_calls==0


def test_http_reschedule_cancel_reconnect_complete_and_reload(home):
    app,_,path,now=home
    with _client(app) as a:
        _login(a)
        memory,schedule=seed(a)
        now[0]=_ts(14,30)
        h=_headers(a)
        first=a.get('/api/state',headers=h).json()['briefing_reminder']
        changed=a.post('/api/schedules/update',headers=h,json={'context_id':schedule['id'],'expected_revision':1,'request_id':'move','schedule':{'title':'합성 민지 약속','scheduled_date':'2026-12-12','start_time':'15:10','people':['민지']}})
        assert changed.status_code==200
        assert a.get('/api/state',headers=h).json()['briefing_reminder'] is None
        now[0]=_ts(14,40)
        second=a.get('/api/state',headers=h).json()['briefing_reminder']
        assert second['reminder_generation']!=first['reminder_generation']
        assert a.post('/api/schedules/cancel',headers=h,json={'context_id':schedule['id'],'expected_revision':2,'request_id':'cancel'}).status_code==200
        state=a.get('/api/state',headers=h).json()
        assert state['briefing_reminder'] is None
        assert [m['memory_id'] for m in state['waiting_items']]==[memory['id']]
        assert a.post('/api/schedules',headers=h,json={'schedule':{'title':'다시 약속','scheduled_date':'2026-12-12','start_time':'15:10','people':['민지']},'request_id':'reconnect'}).status_code==200
        assert a.get('/api/state',headers=h).json()['briefing_reminder']['linked_memories'][0]['memory_id']==memory['id']
        assert a.post('/api/memories/complete',headers=h,json={'memory_id':memory['id'],'expected_revision':1,'request_id':'done'}).status_code==200
        assert a.get('/api/state',headers=h).json()['briefing_reminder'] is None
        _login(a)
        assert a.get('/api/state',headers=_headers(a)).json()['briefing_reminder'] is None
    # A newly constructed controller reads the persisted completion, not in-memory state.
    assert _ctrl(path,'synthetic-sub-a',[_kst(14,40)]).get_home_state()['briefing_reminder'] is None


def test_midnight_utc_equivalence_timeless_and_no_person(tmp_path):
    now=[datetime.fromisoformat('2026-12-12T23:40:00+09:00')]
    ctrl=_ctrl(tmp_path/'midnight.sqlite3','synthetic-sub-a',now)
    memory=_save_memory(ctrl)
    _create_schedule(ctrl,title='시간 미정',start_time=None,request_id='timeless')
    _create_schedule(ctrl,title='혼자',start_time='23:59',people=[],request_id='solo')
    assert ctrl.get_home_state()['briefing_reminder'] is None
    schedule=_create_schedule(ctrl,title='자정 다음 약속',start_time='00:10',scheduled_date='2026-12-13',request_id='midnight')
    card=ctrl.get_home_state()['briefing_reminder']
    assert card['context_id']==schedule['id'] and card['linked_memories'][0]['memory_id']==memory['id']
    now[0]=datetime.fromisoformat('2026-12-12T14:40:00+00:00')
    assert ctrl.get_home_state()['briefing_reminder']==card
    now[0]=datetime.fromisoformat('2026-12-13T00:10:00+09:00')
    assert ctrl.get_home_state()['briefing_reminder'] is None
