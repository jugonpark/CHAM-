"""Repeat-save, synthetic disconnections and account recovery at the real HTTP routes."""
import json
import subprocess

import pytest
from fastapi.testclient import TestClient

from cham.google_account import Config, MockProvider, create_app
from cham.google_home import render_home
from google_home_fault_fixture import FaultApp
from test_google_account import BASE
from test_google_home import home, client, login, headers, draft, save, state


def test_ten_memories_per_account_duplicate_refresh_and_relogin(home):
    app, provider, _, _ = home
    with client(app) as a, client(app) as b:
        login(a); login(b, 'b')
        for c, person in ((a,'민지'), (b,'민수')):
            for i in range(10):
                p=c.post('/api/propose',json={'utterance':f'{person} 만나면 우산 {i+1}번 돌려줄래'},headers=headers(c)).json()['proposals'][0]
                for _ in range(3): assert save(c,p,f'save-{i}').status_code==200
                assert len(state(c)['waiting_items'])==i+1
            assert c.get('/').status_code==200
            assert len(state(c)['waiting_items'])==10
        assert {m['person_id'] for m in state(a)['waiting_items']}=={'민지'}
        assert {m['person_id'] for m in state(b)['waiting_items']}=={'민수'}
        for c,choice in ((a,'a'),(b,'b')):
            old=headers(c)
            assert c.post('/auth/logout',json={'csrf':old['X-CHAM-CSRF']},headers=old).status_code==200
            assert c.get('/api/state',headers=old).status_code==401
            login(c,choice)
            assert len(state(c)['waiting_items'])==10
        assert provider.profile_calls==provider.mail_calls==0
        with app.state.memory.storage.connect() as db:
            assert db.execute('SELECT COUNT(*) FROM memories').fetchone()[0]==20


@pytest.mark.parametrize('fault,expected_before_retry',[('before',0),('after',1)])
def test_disconnection_retry_uses_same_request_after_no_write_or_commit(tmp_path,fault,expected_before_retry):
    app=FaultApp(BASE,tmp_path/'synthetic.sqlite3')
    with TestClient(app,base_url=BASE,follow_redirects=False,raise_server_exceptions=False) as c:
        login(c); p=draft(c)
        app.mode=fault
        result=save(c,p,'same-disconnected-request')
        with pytest.raises(ValueError): result.json()  # HTTP response incomplete; no success payload.
        assert len(state(c)['waiting_items'])==expected_before_retry
        assert save(c,p,'same-disconnected-request').status_code==200
        assert save(c,p,'same-disconnected-request').status_code==200
        assert len(state(c)['waiting_items'])==1
        assert app.events==[{'mode':fault,'committed':fault=='after'}]
        login(c)
        assert len(state(c)['waiting_items'])==1


def test_old_tab_never_reads_or_writes_after_cookie_switch(home):
    app,_,_,_=home
    with client(app) as current, client(app) as old_tab:
        login(current)
        old_tab.cookies.update(current.cookies)
        old_headers=headers(old_tab)
        proposal=draft(old_tab)
        assert save(old_tab,proposal).status_code==200
        login(current,'b')
        # Browser tabs share cookies but keep old DOM tokens/pending payload.
        old_tab.cookies.clear(); old_tab.cookies.update(current.cookies)
        assert old_tab.get('/api/state',headers=old_headers).status_code==409
        assert old_tab.post('/api/memories/confirm',json={'proposal':proposal,'approved':True,
            'request_id':'old-tab-write'},headers=old_headers).status_code==403
        assert state(current)['waiting_items']==[]
        login(current,'a')
        assert len(state(current)['waiting_items'])==1


@pytest.mark.parametrize('case',['restore','newer','recovered','other'])
def test_rendered_google_recovery_preserves_visible_source_and_edited_summary(case):
    html=render_home('synthetic-csrf','synthetic-view','synthetic-nonce')
    start='// BEGIN GOOGLE WRITE RECOVERY'
    end='// END GOOGLE WRITE RECOVERY'
    helpers=html.split(start,1)[1].split(end,1)[0] if start in html else ''
    script='''
    const assert=require('node:assert/strict');
    const field={value:''};
    const document={getElementById:()=>field};
    const item={path:'/api/memories/confirm',payload:{approved:true,
      proposal:{source_utterance:'민지 만나면 우산 돌려줄래',draft:{action:'우산 돌려줄래',trigger:{person_id:'민지'},prep_items:['우산']}},
      edited_action:'빨간 우산 돌려주기',edited_person_id:'민지',edited_prep_items:['빨간 우산'],clear_deadline:true}};
    let pendingWrites={one:item};
    '''+helpers+'''\nconst testCase='''+json.dumps(case)+''';
    if(testCase==='restore'){
      restoreGooglePendingInput();assert.equal(field.value,item.payload.proposal.source_utterance);
      const text=googlePendingSummary(item);assert(text.includes('빨간 우산 돌려주기'));assert(text.includes('민지'));
      assert(text.includes('빨간 우산'));assert(text.includes('기한 미정'));
    }
    if(testCase==='newer'){
      field.value='새로 적던 다른 문장';restoreGooglePendingInput();assert.equal(field.value,'새로 적던 다른 문장');
      clearGoogleRecoveredInput(item);assert.equal(field.value,'새로 적던 다른 문장');
    }
    if(testCase==='recovered'){
      restoreGooglePendingInput();clearGoogleRecoveredInput(item);assert.equal(field.value,'');
    }
    if(testCase==='other'){
      pendingWrites={other:{path:'/api/schedules',payload:{}}};restoreGooglePendingInput();assert.equal(field.value,'');
    }
    console.log('rendered recovery '+testCase+': PASS');
    '''
    result=subprocess.run(['node','-e',script],capture_output=True,encoding='utf-8')
    assert result.returncode==0,result.stdout+result.stderr


@pytest.mark.parametrize('case',['same','changed','invalidated','pagehide'])
def test_rendered_tab_guard_blanks_old_session_without_waiting_for_poll(case):
    html=render_home('synthetic-csrf','view-a','synthetic-nonce')
    start='// BEGIN GOOGLE TAB GUARD'
    guard=html.split(start,1)[1].split('// END GOOGLE TAB GUARD',1)[0] if start in html else ''
    code='''const assert=require('node:assert/strict');
    const googleView='view-a';let left=0;const sent=[];const handlers={};const main={hidden:false};
    const location={origin:'http://127.0.0.1:62001'};
    const document={querySelector:()=>main};const window={addEventListener:(name,f)=>handlers[name]=f};
    class BroadcastChannel{constructor(name){this.name=name;}postMessage(v){sent.push(v);}}
    function leaveGoogleView(){left++;}
    function invalidateHomeState(){}
    '''+guard+'\nconst testCase='+json.dumps(case)+''';
    if(testCase==='same'){receiveGoogleView({kind:'view',view:'view-a'});assert.equal(left,0);}
    if(testCase==='changed'){receiveGoogleView({kind:'view',view:'view-b'});assert.equal(left,1);}
    if(testCase==='invalidated'){
      receiveGoogleView({kind:'invalidated',view:'view-b'});assert.equal(left,0);
      receiveGoogleView({kind:'invalidated',view:'view-a'});assert.equal(left,1);
    }
    if(testCase==='pagehide'){handlers.pagehide();assert.equal(main.hidden,true);}
    assert.deepEqual(sent,[{kind:'view',view:'view-a'}]);
    console.log('rendered tab guard '+testCase+': PASS');'''
    result=subprocess.run(['node','-e',code],capture_output=True,encoding='utf-8')
    assert result.returncode==0,result.stdout+result.stderr
