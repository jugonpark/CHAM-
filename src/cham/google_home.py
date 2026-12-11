"""Opt-in Google-session capture/read adapter. No legacy local HTTP routes mounted."""
import hashlib
import json
import secrets

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from datetime import datetime
from .korean_extractor import KST
from .google_account import principal_for
from .models import ChamError
from .web_mvp import WebMvpController
from .web_ui import MOBILE_HTML


class ProposeInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    utterance:str=Field(min_length=1,max_length=10000)


class ConfirmInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    proposal:dict
    approved:StrictBool
    request_id:str=Field(min_length=1,max_length=200)
    edited_action:str|None=Field(default=None,max_length=2000)
    edited_person_id:str|None=Field(default=None,max_length=200)
    edited_prep_items:list[str]|None=Field(default=None,max_length=100)
    edited_deadline:str|None=Field(default=None,max_length=80)
    clear_deadline:StrictBool=False


class SchedulePayloadInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    title:str=Field(min_length=1,max_length=200)
    scheduled_date:str=Field(min_length=1,max_length=40)
    start_time:str|None=Field(default=None,max_length=20)
    people:list[str]=Field(default_factory=list,max_length=1)

class CreateScheduleInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    schedule:SchedulePayloadInput
    request_id:str=Field(min_length=1,max_length=200)

class UpdateScheduleInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    context_id:str=Field(min_length=1,max_length=200)
    expected_revision:StrictInt=Field(ge=1)
    schedule:SchedulePayloadInput
    request_id:str=Field(min_length=1,max_length=200)

class CancelScheduleInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    context_id:str=Field(min_length=1,max_length=200)
    expected_revision:StrictInt=Field(ge=1)
    request_id:str=Field(min_length=1,max_length=200)

class CompleteMemoryInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    memory_id:str=Field(min_length=1,max_length=200)
    expected_revision:StrictInt=Field(ge=1)
    request_id:str=Field(min_length=1,max_length=200)

def fingerprint(proposal):
    raw=json.dumps(proposal,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    if len(raw)>200000: raise HTTPException(413,'draft_too_large')
    return hashlib.sha256(raw.encode()).hexdigest()


def install_home(app,db_path,session,csrf,lock,clock=None):
    server_clock=(lambda: datetime.fromtimestamp(clock(),tz=KST)) if clock is not None else (lambda: datetime.now(KST))
    @app.exception_handler(ChamError)
    async def memory_error(req,exc):
        status=503 if exc.code in {'storage_busy','storage_error'} else 409 if exc.code in {
            'idempotency_conflict','revision_conflict','invalid_transition'} else 400
        return JSONResponse({'error':exc.code},status_code=status)

    def authorize(req,write=False):
        _,current=session(req)
        if not current.identity: raise HTTPException(401,'google_login_required')
        if write: csrf(req,req.headers.get('x-cham-csrf',''))
        if not secrets.compare_digest(req.headers.get('x-cham-view',''),current.view_scope):
            raise HTTPException(409,'account_view_changed')
        return current

    def controller(current):
        return WebMvpController(db_path,user_id=principal_for(current.identity['sub']).user_id,clock=server_clock)

    # Authenticate before request-model validation, including malformed anonymous writes.
    @app.middleware('http')
    async def protect_home(req,call_next):
        if (req.url.path.startswith('/api/') and req.url.path!='/api/account') or req.url.path=='/mcp':
            try:
                with lock:
                    _,current=session(req)
                    if not current.identity: raise HTTPException(401,'google_login_required')
            except HTTPException as exc:
                return JSONResponse({'error':exc.detail},status_code=exc.status_code)
        return await call_next(req)

    @app.get('/assets/cham-sparrow-96.png')
    def mascot_asset():
        try:
            data=Path(__file__).with_name('assets').joinpath('cham-sparrow-96.png').read_bytes()
        except OSError:
            raise HTTPException(404,'not_found')
        return Response(content=data,media_type='image/png')

    @app.get('/api/state')
    def state(req:Request):
        with lock:
            return controller(authorize(req)).get_home_state()

    @app.post('/api/propose')
    def propose(req:Request,body:ProposeInput):
        with lock:
            current=authorize(req,True)
            if len(current.home_drafts)>=64: raise HTTPException(429,'draft_limit_relogin_required')
            result=controller(current).propose(body.model_dump())
            for proposal in result.get('proposals',[]):
                ticket=secrets.token_urlsafe(24)
                current.home_drafts[ticket]=fingerprint(proposal)
                proposal['draft_receipt']=ticket
            return result

    @app.post('/api/memories/confirm')
    def confirm(req:Request,body:ConfirmInput):
        with lock:
            current=authorize(req,True)
            proposal=dict(body.proposal)
            receipt=proposal.pop('draft_receipt',None)
            if not isinstance(receipt,str) or current.home_drafts.get(receipt)!=fingerprint(proposal):
                raise HTTPException(409,'draft_session_mismatch')
            # Keep receipt for ambiguous-save retries; storage request_id handles duplicates.
            payload=body.model_dump(exclude_unset=True)
            payload['proposal']=proposal
            return controller(current).confirm_memory(payload)

    @app.post('/api/schedules')
    def create_schedule(req:Request,body:CreateScheduleInput):
        with lock:
            current=authorize(req,True)
            return controller(current).create_schedule(body.model_dump())

    @app.post('/api/schedules/update')
    def update_schedule(req:Request,body:UpdateScheduleInput):
        with lock:
            current=authorize(req,True)
            return controller(current).update_schedule(body.model_dump())

    @app.post('/api/schedules/cancel')
    def cancel_schedule(req:Request,body:CancelScheduleInput):
        with lock:
            current=authorize(req,True)
            return controller(current).cancel_schedule(body.model_dump())

    @app.post('/api/memories/complete')
    def complete_memory(req:Request,body:CompleteMemoryInput):
        with lock:
            current=authorize(req,True)
            return controller(current).complete_memory(body.model_dump())

    @app.api_route('/api/{path:path}',methods=['GET','POST','PUT','PATCH','DELETE'])
    @app.api_route('/mcp',methods=['GET','POST','PUT','PATCH','DELETE'])
    def unavailable(req:Request,path:str=''):
        with lock:
            authorize(req,req.method!='GET')
            raise HTTPException(403,'feature_not_integrated_in_google_home')


def render_home(csrf,view_scope,nonce):
    """Reuse existing capture UI; this optional mode exposes only its supported routes."""
    html=MOBILE_HTML
    style='''<style>
    #sampleTools,#noticeSection {display:none !important}
    .google-account-bar {display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:12px 0}
    </style>'''
    bar='''<div class="google-account-bar"><a href="/account">Google 계정 · Gmail 선택 연결</a>
    <button id="googleLogout" type="button" class="btn-secondary">로그아웃</button></div>
    <p class="helper">Google 계정별 메모·수동 약속 검증본이에요. Google Calendar·Gmail·푸시 없이 앱 안에만 저장해요.
    기존 로컬 메모는 옮기지 않아요.</p>'''
    html=html.replace('</head>',style+'</head>').replace('<div class="toast"',bar+'<div class="toast"',1)
    html=html.replace('<script>', '<script nonce="'+nonce+'">',1)
    bootstrap='''
      const googleCsrf=__CSRF__, googleView=__VIEW__;
      const googleStorageKey='google-home-'+googleView;
      // BEGIN GOOGLE WRITE RECOVERY
      function googlePendingSource(item){
        return item && item.path==='/api/memories/confirm' && item.payload.approved===true
          ? String(item.payload.proposal.source_utterance || '') : '';
      }
      function restoreGooglePendingInput(){
        const input=document.getElementById('utteranceInput');
        const item=Object.values(pendingWrites).find(item=>googlePendingSource(item));
        if(!input.value && item) input.value=googlePendingSource(item);
      }
      function clearGoogleRecoveredInput(item){
        const input=document.getElementById('utteranceInput');
        if(input.value===googlePendingSource(item)) input.value='';
      }
      function googlePendingSummary(item){
        if(!googlePendingSource(item)) return '';
        const p=item.payload, d=p.proposal.draft;
        return '보존한 저장 내용: '+(p.edited_action ?? d.action)+' · 만날 사람 '+(p.edited_person_id ?? d.trigger.person_id)
          +' · 준비물 '+(p.edited_prep_items ?? d.prep_items).join(', ')
          +' · '+(p.clear_deadline ? '기한 미정' : (p.edited_deadline ?? d.deadline ?? '기한 미정'));
      }
      // END GOOGLE WRITE RECOVERY
      // BEGIN GOOGLE TAB GUARD
      let googleLeaving=false;
      let googleChannel=null;
      try {if(typeof BroadcastChannel==='function') googleChannel=new BroadcastChannel('cham-google-home-'+location.origin);}catch(_){}
      function notifyGoogleView(kind,view){
        try {if(googleChannel) googleChannel.postMessage({kind:kind,view:view});}catch(_){}
      }
      function receiveGoogleView(message){
        if(typeof message.view!=='string') return;
        if((message.kind==='view' && message.view!==googleView) ||
           (message.kind==='invalidated' && message.view===googleView)) leaveGoogleView();
      }
      if(googleChannel){
        googleChannel.onmessage=event=>receiveGoogleView(event.data || {});
        notifyGoogleView('view',googleView);
      }
      window.addEventListener('pagehide',function(){invalidateHomeState(false);document.querySelector('main').hidden=true;});
      // END GOOGLE TAB GUARD
      function leaveGoogleView(){
        if(googleLeaving) return;
        googleLeaving=true;invalidateHomeState(true);
        notifyGoogleView('invalidated',googleView);
        try {sessionStorage.removeItem(googleStorageKey);}catch(_){}
        document.querySelector('main').hidden=true;
        location.replace('/account');
      }
      document.getElementById('googleLogout').addEventListener('click',async function(){
        invalidateHomeState(true);
        try {
          const r=await fetch('/auth/logout',{method:'POST',credentials:'same-origin',
            headers:{'Content-Type':'application/json','X-CHAM-CSRF':googleCsrf},body:JSON.stringify({csrf:googleCsrf})});
          if(r.ok || r.status===401 || r.status===403){leaveGoogleView();return;}
          viewInvalidated=false;refreshState().catch(function(){});
          showToast('로그아웃을 확인하지 못했어요. 다시 시도해 주세요.');
        }catch(_){viewInvalidated=false;refreshState().catch(function(){});showToast('연결하지 못했어요. 다시 로그아웃해 주세요.');}
      });
    '''.replace('__CSRF__',json.dumps(csrf)).replace('__VIEW__',json.dumps(view_scope))
    html=html.replace('let currentProposal = null;',bootstrap+'\n      let currentProposal = null;',1)
    html=html.replace("'cham-pending-writes-v3'",'googleStorageKey')
    html=html.replace("const opts = { method: method, headers: {} };",
        "const opts = { method: method, credentials:'same-origin', headers: {'X-CHAM-CSRF':googleCsrf,'X-CHAM-View':googleView} };")
    html=html.replace('if (!res.ok) {', "if(res.status===401 || (res.status===409 && data.detail==='account_view_changed') || (res.status===403 && data.detail==='csrf_rejected')) {leaveGoogleView();throw new Error('로그인 계정이 바뀌었어요. 다시 로그인해 주세요.');}\n          if (!res.ok) {",1)
    # A late authenticated response must never unhide an invalidated account view.
    html=html.replace('            renderState(state);',
        "            renderState(state);\n            if(!googleLeaving) document.querySelector('main').hidden=false;",1)
    html=html.replace("await api('POST','/api/notices/refresh',{});",'// Google capture mode: notices are not integrated.')
    html=html.replace("const button=makeEl('button','btn-secondary btn-compact','저장 결과 다시 확인');",
        "const summary=googlePendingSummary(item);if(summary) panel.appendChild(makeEl('p','',summary));\n          const button=makeEl('button','btn-secondary btn-compact','저장 결과 다시 확인');")
    html=html.replace("if (item.path==='/api/memories/confirm') hideDraft();",
        "if (item.path==='/api/memories/confirm') {clearGoogleRecoveredInput(item);hideDraft();}")
    html=html.replace('      refreshState().catch(function(){});',
        '      restoreGooglePendingInput();\n      refreshState().catch(function(){});')
    html=html.replace('지금 챙길 일이 없어요. 약속이 잡히면 여기에 보여요.',
        '아직 기록한 메모가 없어요. 한 줄을 적고 확인해 주세요.')
    return html
