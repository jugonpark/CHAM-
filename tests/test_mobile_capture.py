"""Execute actual CHAM capture/button handlers with synthetic browser events."""
import json
import shutil
import subprocess

import pytest

from cham.web_ui import MOBILE_HTML


def run_capture(case):
    assert shutil.which('node'),'Node is required for executable input regressions'
    start=MOBILE_HTML.find('      // BEGIN MOBILE CAPTURE')
    if start<0:start=MOBILE_HTML.index("      document.getElementById('proposeBtn').addEventListener")
    end=MOBILE_HTML.index("      document.getElementById('toggleMeetingFormBtn').addEventListener",start)
    handlers=MOBILE_HTML[start:end]
    prelude=r'''
const assert=require('node:assert/strict');
let mono=1000;const performance={now:()=>mono};
function el(){return {value:'',disabled:false,handlers:{},textContent:'',
 classList:{add(){},remove(){}},addEventListener(t,f){(this.handlers[t] ||= []).push(f);},focus(){}};}
const nodes={};const document={getElementById:id=>nodes[id] ||= el()};
const input=document.getElementById('utteranceInput');
let currentProposal=null,deadlineCleared=false,viewInvalidated=false;
let requests=[],writes=[],shown=[],toasts=[],gate=null,fail=false;
function hideDraft(){currentProposal=null;}
function showDraft(p){currentProposal=p;shown.push(p);nodes.editAction.value=p.draft.action;
 nodes.editPerson.value=p.draft.trigger.person_id;nodes.editPrep.value='우산';}
for(const id of ['editAction','editPerson','editPrep','editDeadline'])document.getElementById(id);
function clearChildren(){}function makeEl(){return el();}function showToast(s){toasts.push(s);}
async function refreshState(){}function nextReqId(){return 'synthetic-request';}
async function durableWrite(path,payload){writes.push({path,payload});return {};}
async function api(method,path,payload){
 requests.push({method,path,payload});if(gate)await gate();if(fail)throw Error('합성 연결 오류');
 return {proposals:[{source_utterance:payload.utterance,draft:{action:'우산 돌려주기',trigger:{person_id:'민지'},prep_items:['우산']}}]};
}
async function fire(target,type,props={}){
 if(type==='click' && target.disabled)return;
 const event={key:'',keyCode:0,which:0,isComposing:false,prevented:false,
  preventDefault(){this.prevented=true;},...props};
 await Promise.all((target.handlers[type] || []).map(f=>f(event)));return event;
}
const flush=()=>new Promise(r=>setImmediate(r));
const raw='민지 만나면 우산 돌려줄래';input.value=raw;
const enter=(props={})=>fire(input,'keydown',{key:'Enter',keyCode:13,...props});
'''
    program=prelude+handlers+'\n(async()=>{'+case+'})().catch(e=>{console.error(e);process.exitCode=1;});'
    result=subprocess.run(['node','-'],input=program,text=True,encoding='utf-8',capture_output=True,timeout=15)
    assert result.returncode==0,result.stdout+result.stderr


def test_plain_enter_requests_only_draft_and_explicit_button_still_required():
    run_capture('''
await enter();await flush();
assert.equal(requests.length,1);assert.equal(requests[0].path,'/api/propose');
assert.equal(writes.length,0);assert.equal(input.value,raw);assert.equal(shown.length,1);
await fire(document.getElementById('confirmDraftBtn'),'click');
assert.equal(writes.length,1);assert.equal(writes[0].payload.approved,true);
assert.equal(input.value,'');
''')


@pytest.mark.parametrize('flags',[{'isComposing':True},{'keyCode':229},{'which':229},{'key':'Process','keyCode':229}])
def test_ime_flags_never_request_or_save(flags):
    run_capture('await enter('+json.dumps(flags)+''');await flush();
assert.equal(requests.length,0);assert.equal(writes.length,0);assert.equal(input.value,raw);
''')


def test_composition_enter_and_shortly_after_end_then_committed_enter():
    run_capture('''
await fire(input,'compositionstart');const during=await enter();
assert.equal(during.prevented,false,'native IME confirmation must remain possible');
await fire(input,'compositionend');mono+=49;await enter();
assert.equal(requests.length,0);assert.equal(input.value,raw);
mono+=2;await enter();await flush();assert.equal(requests.length,1);assert.equal(writes.length,0);
''')


@pytest.mark.parametrize('flags',[{'repeat':True},{'shiftKey':True},{'ctrlKey':True},{'altKey':True},{'metaKey':True}])
def test_repeat_and_modified_enter_are_not_draft_or_save(flags):
    run_capture('await enter('+json.dumps(flags)+');await flush();assert.equal(requests.length,0);assert.equal(writes.length,0);')


def test_busy_enter_and_button_coalesce_to_one_draft():
    run_capture('''
let release;gate=()=>new Promise(r=>release=r);
const first=enter();await flush();
await enter();await fire(document.getElementById('proposeBtn'),'click');
assert.equal(requests.length,1);assert.equal(writes.length,0);
release();await first;await flush();assert.equal(shown.length,1);
assert.equal(document.getElementById('proposeBtn').disabled,false);
''')


def test_keyboard_close_or_switch_resets_guard_without_losing_text():
    run_capture('''
await fire(input,'compositionstart');await fire(input,'blur');await fire(input,'focus');
assert.equal(requests.length,0);assert.equal(writes.length,0);assert.equal(input.value,raw);
mono+=51;await enter();await flush();assert.equal(requests.length,1);
''')


@pytest.mark.parametrize('input_type',['insertFromDictation','insertReplacementText','insertText'])
def test_synthetic_replacement_edit_and_return_preserve_original(input_type):
    run_capture('const inputType='+json.dumps(input_type)+';'+'''
input.value='민지 만나면 우산 돌려주기';await fire(input,'input',{inputType,data:input.value});
input.value=raw;await fire(input,'input',{inputType:'insertText',data:'래'});
assert.equal(requests.length,0);assert.equal(writes.length,0);
await enter();await flush();assert.equal(requests[0].payload.utterance,raw);
assert.equal(input.value,raw);
await fire(document.getElementById('rejectDraftBtn'),'click');
assert.equal(input.value,raw);assert.equal(currentProposal,null);
assert.equal(writes.filter(w=>w.payload.approved===true).length,0);
''')


def test_edit_during_request_discards_old_response_and_keeps_new_text():
    run_capture('''
let release;gate=()=>new Promise(r=>release=r);
const pending=fire(document.getElementById('proposeBtn'),'click');await flush();
input.value='민수 만나면 책 돌려주기';await fire(input,'input',{inputType:'insertReplacementText'});
release();await pending;await flush();
assert.equal(shown.length,0);assert.equal(input.value,'민수 만나면 책 돌려주기');assert.equal(writes.length,0);
''')


def test_edit_after_draft_invalidates_old_proposal_without_clearing_input():
    run_capture('''
await fire(document.getElementById('proposeBtn'),'click');assert.ok(currentProposal);
input.value='민수 만나면 책 돌려주기';await fire(input,'input',{inputType:'insertText'});
await fire(document.getElementById('confirmDraftBtn'),'click');
assert.equal(writes.length,0);assert.equal(currentProposal,null);assert.equal(input.value,'민수 만나면 책 돌려주기');
''')


def test_failed_draft_preserves_input_and_button_retry():
    run_capture('''
fail=true;await fire(document.getElementById('proposeBtn'),'click');
assert.equal(input.value,raw);assert.equal(document.getElementById('proposeBtn').disabled,false);
fail=false;await fire(document.getElementById('proposeBtn'),'click');
assert.equal(requests.length,2);assert.equal(shown.length,1);assert.equal(writes.length,0);
''')


def test_account_leaving_ignores_late_draft():
    run_capture('''
let release;gate=()=>new Promise(r=>release=r);
const pending=fire(document.getElementById('proposeBtn'),'click');await flush();
viewInvalidated=true;release();await pending;await flush();
assert.equal(shown.length,0);assert.equal(writes.length,0);
''')


def test_input_attributes_and_no_external_speech_or_permission():
    assert 'enterkeyhint="done"' in MOBILE_HTML and 'lang="ko"' in MOBILE_HTML
    for forbidden in ('SpeechRecognition','webkitSpeechRecognition','getUserMedia','mediaDevices','innerHTML'):
        assert forbidden not in MOBILE_HTML
