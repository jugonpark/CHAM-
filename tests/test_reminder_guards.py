"""Executed JS races plus strict server-window regression; synthetic data only."""
import json
import shutil
import sqlite3
import subprocess

import pytest

from cham.web_ui import MOBILE_HTML
from test_reminder_integration_sync import _ctrl, _kst, _save_memory, _create_schedule


def js_function(name, source=MOBILE_HTML):
    start=source.index('function '+name+'(')
    if source[max(0,start-6):start]=='async ':
        start-=6
    end=source.index('\n      }',start)+len('\n      }')
    return source[start:end]


def run_js(case):
    assert shutil.which('node'), 'Node required for executed JavaScript race regression'
    prelude=r'''
const assert=require('node:assert/strict');
let stateVersion=0,appliedStateVersion=0,viewInvalidated=false,refreshPending=null;
let recallStateReady=false,lastState=null,briefingExpiryTimer=null,reminderRequestStarted=0;
let mono=0,timerId=0,timers=new Map(),renders=[];
const performance={now:()=>mono};
function setTimeout(fn,ms){timers.set(++timerId,{fn,at:mono+ms});return timerId;}
function clearTimeout(id){timers.delete(id);}
function tick(ms){mono+=ms;for(const [id,t] of [...timers]) if(t.at<=mono){timers.delete(id);t.fn();}}
function element(){return {hidden:true,dataset:{},children:[],appendChild(x){this.children.push(x);},addEventListener(){}};}
const nodes={briefingReminderSection:element(),briefingReminderCard:element(),connectionError:element()};
const document={getElementById:id=>nodes[id]};
function clearChildren(x){x.children=[];}
function makeEl(){return element();}
function updateRecallMascot(){}
function renderState(x){renders.push(x);renderBriefingReminder(x);}
function response(x){return {ok:true,status:200,json:async()=>x};}
let fetch;
const item={context_id:'fake-schedule',reminder_generation:1,starts_at:'2026-12-12T06:00:00Z',
 evaluated_at:'2026-12-12T05:59:59Z',minutes_until_start:1,
 linked_memories:[{memory_id:'fake-memory',memory_revision:1,person_id:'민지',action:'우산 돌려주기',prep_items:[]}]};
const card={briefing_reminder:item,schedules:[]};
const flush=()=>new Promise(r=>setImmediate(r));
'''
    functions='\n'.join(js_function(n) for n in ('clearBriefingReminder','renderBriefingReminder','api','refreshState'))
    # New guard helper is loaded from the actual UI when present, not reimplemented in the test.
    if 'function invalidateHomeState(' in MOBILE_HTML:
        functions+='\n'+js_function('invalidateHomeState')
    program=prelude+functions+'\n(async()=>{'+case+'})().catch(e=>{console.error(e);process.exitCode=1;});'
    result=subprocess.run(['node','-'],input=program,text=True,encoding='utf-8',capture_output=True,timeout=15)
    assert result.returncode==0,result.stdout+result.stderr


@pytest.mark.parametrize('path',['/api/schedules/cancel','/api/schedules/update','/api/memories/complete'])
def test_late_read_before_mutation_must_not_reappear(path):
    run_js('const mutationPath='+json.dumps(path)+';'+'''
let release;
fetch=async(path,opts)=>opts.method==='GET'?await new Promise(r=>release=r):response({});
const pending=refreshState();await flush();
await api('POST',mutationPath,{context_id:'fake-schedule'});
release(response(card));await pending;
assert.equal(renders.length,0,'pre-mutation state was rendered after cancel');
''')


def test_failed_read_clears_previously_visible_card():
    run_js('''
renderBriefingReminder(card);assert.equal(nodes.briefingReminderSection.hidden,false);
fetch=async()=>{throw Error('synthetic offline');};
await refreshState().catch(()=>{});
assert.equal(nodes.briefingReminderSection.hidden,true,'failed read left stale reminder visible');
''')


def test_card_expires_at_start_without_another_network_request():
    run_js('''
renderBriefingReminder(card);assert.equal(nodes.briefingReminderSection.hidden,false);
tick(1000);
assert.equal(nodes.briefingReminderSection.hidden,true,'card remained after start');
''')


def test_response_crossing_start_is_never_rendered():
    run_js('''
let release;
fetch=async(path,opts)=>opts.method==='GET'?await new Promise(r=>release=r):response({});
const pending=refreshState();await flush();tick(1100);
release(response(card));await pending;
assert.equal(nodes.briefingReminderSection.hidden,true,'expired in-flight response displayed');
''')


def test_invalidated_account_rejects_late_read():
    run_js('''
let release;
fetch=async(path,opts)=>opts.method==='GET'?await new Promise(r=>release=r):response({});
const pending=refreshState();await flush();
viewInvalidated=true;stateVersion+=1;clearBriefingReminder();
release(response(card));await pending;
assert.equal(renders.length,0);assert.equal(nodes.briefingReminderSection.hidden,true);
''')


def test_read_started_during_write_must_not_commit_after_write_response():
    run_js('''
let releaseWrite,releaseRead;
fetch=async(path,opts)=>opts.method==='GET'?await new Promise(r=>releaseRead=r):
  path==='/api/schedules/cancel'?await new Promise(r=>releaseWrite=r):response({});
const write=api('POST','/api/schedules/cancel',{});await flush();
const read=refreshState();await flush();
releaseWrite(response({}));await write;
releaseRead(response(card));await read;
assert.equal(renders.length,0,'read started during write was committed after mutation response');
''')


def test_existing_end_time_cannot_extend_pre_start_window(tmp_path):
    now=[_kst(14,30)]
    path=tmp_path/'strict-window.sqlite3'
    ctrl=_ctrl(path,'synthetic-sub-a',now)
    _save_memory(ctrl)
    schedule=_create_schedule(ctrl,title='합성 약속')
    # Older schema permits an end time. It must not extend this pre-start card.
    with sqlite3.connect(path) as conn:
        conn.execute('UPDATE context_events SET ends_at=? WHERE id=?',(_kst(16).isoformat(),schedule['id']))
    assert ctrl.get_home_state()['briefing_reminder'] is not None
    now[0]=_kst(15)
    assert ctrl.get_home_state()['briefing_reminder'] is None


def test_projection_samples_clock_once(tmp_path):
    now=[_kst(14,30)]
    ctrl=_ctrl(tmp_path/'clock.sqlite3','synthetic-sub-a',now)
    _save_memory(ctrl)
    _create_schedule(ctrl,title='합성 약속')
    calls=[]
    ctrl.service.clock=lambda:(calls.append(True) or now[0])
    state=ctrl.get_home_state()
    assert len(calls)==1
    assert state['briefing_reminder']['evaluated_at']==now[0].astimezone(__import__('datetime').timezone.utc).isoformat()
