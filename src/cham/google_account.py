"""Separate CHAM Google account entry. Default mock; no legacy-principal auto linking."""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass, field
import getpass
import hashlib
import json
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time
from urllib.parse import urlencode, urlparse

sys.dont_write_bytecode=True
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'src'))
import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict
from cham.models import Principal
from cham.service import MemoryService

ISSUERS=('https://accounts.google.com','accounts.google.com')
JWKS='https://www.googleapis.com/oauth2/v3/certs'
TOKEN='https://oauth2.googleapis.com/token'
AUTHORIZE='https://accounts.google.com/o/oauth2/v2/auth'
PROFILE='https://gmail.googleapis.com/gmail/v1/users/me/profile'
METADATA='https://www.googleapis.com/auth/gmail.metadata'
COOKIE='cham_account_sid'


class AuthError(ValueError): pass


@dataclass(frozen=True)
class Config:
    base_url:str
    client_id:str

    def __post_init__(self):
        value=urlparse(self.base_url)
        if (value.scheme!='http' or value.hostname!='127.0.0.1' or not value.port
            or value.path or value.query or value.fragment or value.username
            or value.port in (18768,18781,11434)):
            raise ValueError('explicit_loopback_origin_required')
        if not self.client_id: raise ValueError('client_id_required')

    @property
    def redirect_uri(self): return self.base_url+'/auth/callback'


def challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()


def verified_identity(encoded,jwks,client_id,nonce):
    """Google OIDC checks with pinned RS256 and trusted-provider JWKS, never raw claims."""
    try:
        header=jwt.get_unverified_header(encoded)
        if header.get('alg')!='RS256' or not isinstance(header.get('kid'),str): raise ValueError()
        key=next(k for k in jwks['keys'] if k.get('kid')==header['kid'] and k.get('kty')=='RSA'
                 and k.get('use','sig')=='sig' and k.get('alg','RS256')=='RS256')
        claims=jwt.decode(encoded,jwt.PyJWK.from_dict(key).key,algorithms=['RS256'],audience=client_id,
            issuer=ISSUERS,options={'strict_aud':True,'require':['iss','sub','aud','exp','iat','nonce','email','email_verified']})
        if type(claims['exp']) is not int or type(claims['iat']) is not int: raise ValueError()
        if claims['email_verified'] is not True: raise ValueError()
        if not isinstance(claims['nonce'],str) or not secrets.compare_digest(claims['nonce'],nonce): raise ValueError()
        if not isinstance(claims['sub'],str) or not 1<=len(claims['sub'])<=255 or not claims['sub'].isascii(): raise ValueError()
        if not isinstance(claims['email'],str) or '@' not in claims['email'] or claims['email']!=claims['email'].strip(): raise ValueError()
        if claims.get('azp',client_id)!=client_id: raise ValueError()
        return {'sub':claims['sub'],'email':claims['email']}
    except (jwt.PyJWTError,ValueError,TypeError,KeyError,StopIteration):
        raise AuthError('invalid_identity') from None


def principal_for(subject):
    return Principal(user_id='google-'+hashlib.sha256(('https://accounts.google.com\0'+subject).encode()).hexdigest())


class GoogleProvider:
    mode='google_oidc'
    def __init__(self,client_id,client_secret,transport=None):
        if not client_secret: raise ValueError('client_secret_required')
        self.client_id,self._secret=client_id,client_secret
        self._transport=transport

    def authorization_url(self,params): return AUTHORIZE+'?'+urlencode(params)

    def exchange(self,code,verifier,redirect_uri):
        with httpx.Client(timeout=15,trust_env=False,follow_redirects=False,transport=self._transport) as client:
            response=client.post(TOKEN,data={'client_id':self.client_id,'client_secret':self._secret,
                'code':code,'code_verifier':verifier,'redirect_uri':redirect_uri,'grant_type':'authorization_code'})
            if response.status_code!=200: raise AuthError('code_exchange_failed')
            return response.json()

    def keys(self):
        with httpx.Client(timeout=10,trust_env=False,follow_redirects=False,transport=self._transport) as client:
            response=client.get(JWKS)
            if response.status_code!=200: raise AuthError('identity_keys_unavailable')
            return response.json()

    def profile(self,access_token):
        with httpx.Client(timeout=10,trust_env=False,follow_redirects=False,transport=self._transport) as client:
            response=client.get(PROFILE,params={'fields':'emailAddress'},headers={'Authorization':'Bearer '+access_token})
            if response.status_code!=200: raise AuthError('gmail_profile_failed')
            value=response.json()
            if not isinstance(value,dict) or set(value)!={'emailAddress'} or not isinstance(value['emailAddress'],str):
                raise AuthError('gmail_profile_failed')
            return value['emailAddress']

    def discard(self,access_token): pass # No provider token store exists in live mode.


class MockProvider:
    """Ephemeral RSA issuer, explicitly mock. Never contacts Google or writes keys/tokens."""
    mode='mock_signed_oidc'
    def __init__(self,client_id,clock=time.time):
        self.client_id,self.clock=client_id,clock
        self._key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        self._jwks=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self._key.public_key()))
        self._jwks.update(kid='synthetic-rsa-key',alg='RS256',use='sig')
        self._codes,self._access={},{}
        self.claim_overrides={}
        self.bad_signature=False
        self.inject_refresh_token=False
        self.profile_status=200
        self.wrong_profile=False
        self.exchanges,self.profile_calls,self.mail_calls=0,0,0

    @property
    def retained_access_tokens(self): return len(self._access)

    def authorization_url(self,params): return '/mock/authorize?'+urlencode(params)

    def issue_code(self,flow,choice):
        code=secrets.token_urlsafe(32)
        self._codes[hashlib.sha256(code.encode()).hexdigest()]={'nonce':flow.nonce,'challenge':challenge(flow.verifier),
            'scope':flow.scope,'choice':choice}
        return code

    def exchange(self,code,verifier,redirect_uri):
        self.exchanges+=1
        item=self._codes.pop(hashlib.sha256(code.encode()).hexdigest(),None)
        if not item or not secrets.compare_digest(item['challenge'],challenge(verifier)):
            raise AuthError('code_exchange_failed')
        now=int(time.time())
        identity={'sub':'synthetic-sub-'+item['choice'],'email':'synthetic-'+item['choice']+'@example.test'}
        claims={'iss':ISSUERS[0],'aud':self.client_id,'iat':now,'exp':now+300,'nonce':item['nonce'],
                'email_verified':True,**identity,**self.claim_overrides}
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048) if self.bad_signature else self._key
        encoded=jwt.encode(claims,key,algorithm='RS256',headers={'kid':'synthetic-rsa-key'})
        access=secrets.token_urlsafe(32)
        self._access[access]=identity
        result={'id_token':encoded,'access_token':access,'token_type':'Bearer','scope':item['scope']}
        if self.inject_refresh_token: result['refresh_token']='synthetic-refresh-must-be-rejected'
        return result

    def keys(self): return {'keys':[self._jwks]}

    def profile(self,access_token):
        self.profile_calls+=1
        if self.profile_status!=200: raise AuthError('gmail_profile_failed')
        identity=self._access.get(access_token)
        if not identity: raise AuthError('gmail_profile_failed')
        return 'synthetic-other@example.test' if self.wrong_profile else identity['email']

    def discard(self,access_token): self._access.pop(access_token,None)


@dataclass
class Session:
    csrf:str=field(repr=False)
    expires:float
    identity:dict|None=field(default=None,repr=False)
    gmail_status:str='not_checked'
    last_error:str|None=None
    gmail_pending:str|None=field(default=None,repr=False)
    view_scope:str=field(default_factory=lambda:secrets.token_urlsafe(24),repr=False)
    home_drafts:dict=field(default_factory=dict,repr=False)


@dataclass
class Flow:
    sid:str=field(repr=False)
    kind:str
    nonce:str=field(repr=False)
    verifier:str=field(repr=False)
    expires:float
    scope:str
    expected_sub:str|None=field(default=None,repr=False)


class CsrfInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    csrf:str


class MockDecision(CsrfInput):
    state:str
    choice:str


def create_app(config,provider,db_path,clock=time.time,*,home_enabled=False):
    app=FastAPI(title='CHAM Google account pilot')
    # Cookies have no port boundary; opt-in home must not replace another local app's login.
    cookie_name=COOKIE+'_'+hashlib.sha256(config.base_url.encode()).hexdigest()[:12] if home_enabled else COOKIE
    sessions,flows={},{}
    lock=threading.RLock()
    memory=MemoryService(db_path)
    app.state.memory=memory
    app.state.provider=provider
    # All stores are process-local. Restart logs out; no OAuth/session material is persisted.
    def session(req):
        sid=req.cookies.get(cookie_name)
        current=sessions.get(sid)
        if not current or current.expires<=clock():
            if sid: sessions.pop(sid,None)
            raise HTTPException(401,'session_required')
        return sid,current

    def csrf(req,value):
        sid,current=session(req)
        if req.headers.get('origin')!=config.base_url or not secrets.compare_digest(value,current.csrf):
            raise HTTPException(403,'csrf_rejected')
        return sid,current

    def new_session(identity=None):
        sid=secrets.token_urlsafe(32)
        sessions[sid]=Session(secrets.token_urlsafe(32),clock()+1200,identity)
        return sid

    def cookie(response,sid):
        # HTTP exception is deliberately confined to validated IPv4 loopback Config.
        response.set_cookie(cookie_name,sid,max_age=1200,httponly=True,samesite='lax',secure=False,path='/')

    def pending(req,state):
        sid,current=session(req)
        key=hashlib.sha256(state.encode()).hexdigest()
        flow=flows.get(key)
        if not flow or flow.sid!=sid: raise HTTPException(400,'oauth_state_rejected')
        if flow.expires<=clock():
            flows.pop(key,None)
            if current.gmail_pending==key: current.gmail_pending=None
            raise HTTPException(400,'oauth_state_expired')
        return key,flow,current

    @app.middleware('http')
    async def headers(req,call_next):
        if req.url.hostname!='127.0.0.1' or req.url.port!=urlparse(config.base_url).port:
            return HTMLResponse('loopback_origin_required',status_code=400)
        response=await call_next(req)
        response.headers.update({'Cache-Control':'no-store','Referrer-Policy':'no-referrer',
            'X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY'})
        return response

    def page(sid,consent_state=None,home=False):
        nonce=secrets.token_urlsafe(16)
        if home:
            from .google_home import render_home
            current=sessions[sid]
            html=render_home(current.csrf,current.view_scope,nonce)
        else:
            html=Path(__file__).with_name('google_account_ui.html').read_text(encoding='utf-8')
            if home_enabled:
                html=html.replace('<main>','<main><p><a href="/">메모 홈</a></p>',1)
                html=html.replace("await post('/auth/logout');location.assign('/');",
                    "await post('/auth/logout');try{sessionStorage.removeItem('google-home-'+account.view_scope);if(typeof BroadcastChannel==='function'){const channel=new BroadcastChannel('cham-google-home-'+location.origin);channel.postMessage({kind:'invalidated',view:account.view_scope});channel.close();}}catch(_){}location.assign('/');")
        html=html.replace('__NONCE__',nonce).replace('__CONSENT_STATE__',json.dumps(consent_state))
        response=HTMLResponse(html)
        response.headers['Content-Security-Policy']="default-src 'self'; script-src 'nonce-"+nonce+"'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        cookie(response,sid)
        return response

    @app.get('/',response_class=HTMLResponse)
    def index(req:Request):
        with lock:
            try: sid,_=session(req)
            except HTTPException: sid=new_session()
            return page(sid,home=home_enabled and sessions[sid].identity is not None)

    @app.get('/account',response_class=HTMLResponse)
    def account_page(req:Request):
        with lock:
            try: sid,_=session(req)
            except HTTPException: sid=new_session()
            return page(sid)

    @app.get('/api/account')
    def account(req:Request):
        with lock:
            _,current=session(req)
            result={'mode':provider.mode,'logged_in':current.identity is not None,'gmail_status':current.gmail_status,
                    'last_error':current.last_error,'csrf':current.csrf,'existing_local_account_linked':False}
            if home_enabled: result['view_scope']=current.view_scope
            return result

    @app.get('/api/cham/memories')
    def memories(req:Request):
        with lock:
            _,current=session(req)
            if not current.identity: raise HTTPException(401,'google_login_required')
            return {'memories':[m.model_dump(mode='json') for m in memory.list_memories(principal_for(current.identity['sub']))]}

    def start(req,body,kind):
        with lock:
            sid,current=csrf(req,body.csrf)
            for key,value in list(flows.items()):
                if value.expires<=clock():
                    flows.pop(key,None)
                    if current.gmail_pending==key: current.gmail_pending=None
            if kind=='gmail':
                if not current.identity: raise HTTPException(401,'google_login_required')
                if current.gmail_status=='checked' or current.gmail_pending: raise HTTPException(409,'gmail_attempt_exists')
            state=secrets.token_urlsafe(32)
            key=hashlib.sha256(state.encode()).hexdigest()
            scopes='openid email'+(' '+METADATA if kind=='gmail' else '')
            flow=Flow(sid,kind,secrets.token_urlsafe(32),secrets.token_urlsafe(48),clock()+300,scopes,
                      current.identity['sub'] if current.identity else None)
            flows[key]=flow
            if kind=='gmail': current.gmail_pending=key
            current.last_error=None
            params={'client_id':config.client_id,'redirect_uri':config.redirect_uri,'response_type':'code',
                'scope':scopes,'state':state,'nonce':flow.nonce,'code_challenge':challenge(flow.verifier),
                'code_challenge_method':'S256','access_type':'online','include_granted_scopes':'false',
                'prompt':'select_account consent' if kind=='gmail' else 'select_account'}
            return {'authorization_url':provider.authorization_url(params)}

    @app.post('/auth/login')
    def login(req:Request,body:CsrfInput): return start(req,body,'login')

    @app.post('/auth/gmail')
    def gmail(req:Request,body:CsrfInput): return start(req,body,'gmail')

    @app.post('/auth/logout')
    def logout(req:Request,body:CsrfInput):
        with lock:
            sid,_=csrf(req,body.csrf)
            sessions.pop(sid,None)
            for key,value in list(flows.items()):
                if value.sid==sid: flows.pop(key,None)
            response=HTMLResponse('logged_out')
            response.delete_cookie(cookie_name,path='/')
            return response

    @app.get('/mock/authorize',response_class=HTMLResponse)
    def mock_authorize(req:Request,state:str):
        if not isinstance(provider,MockProvider): raise HTTPException(404)
        with lock:
            pending(req,state)
            return page(req.cookies[cookie_name],state)

    @app.post('/mock/decision')
    def mock_decision(req:Request,body:MockDecision):
        if not isinstance(provider,MockProvider): raise HTTPException(404)
        with lock:
            csrf(req,body.csrf)
            _,flow,_=pending(req,body.state)
            if body.choice=='deny': params={'state':body.state,'error':'access_denied'}
            elif body.choice in ('a','b'): params={'state':body.state,'code':provider.issue_code(flow,body.choice)}
            else: raise HTTPException(400,'invalid_mock_choice')
            return {'callback_url':config.redirect_uri+'?'+urlencode(params)}

    @app.get('/auth/callback')
    def callback(req:Request,state:str='',code:str='',error:str=''):
        with lock:
            key,flow,current=pending(req,state)
            flows.pop(key,None) # Consume before exchange, including denial and invalid identity.
            if current.gmail_pending==key: current.gmail_pending=None
            response=RedirectResponse(config.base_url+'/',status_code=303)
            if error:
                current.last_error='authorization_denied'
                return response
            if not code: raise HTTPException(400,'authorization_code_required')
            tokens=None
            try:
                tokens=provider.exchange(code,flow.verifier,config.redirect_uri)
                if not isinstance(tokens,dict): raise AuthError('code_exchange_failed')
                if tokens.get('refresh_token'): raise AuthError('unexpected_refresh_token')
                scope=set(str(tokens.get('scope','')).replace('https://www.googleapis.com/auth/userinfo.email','email').split())
                if scope!=set(flow.scope.split()) or tokens.get('token_type','').lower()!='bearer': raise AuthError('unexpected_token_scope')
                identity=verified_identity(tokens.get('id_token',''),provider.keys(),config.client_id,flow.nonce)
                if flow.kind=='login':
                    # Federated namespace is new, never automatically bound to a demo/local user.
                    old=flow.sid
                    sid=new_session(identity)
                    sessions.pop(old,None)
                    for other,value in list(flows.items()):
                        if value.sid==old: flows.pop(other,None)
                    cookie(response,sid)
                else:
                    if not current.identity or identity['sub']!=flow.expected_sub or identity!=current.identity:
                        raise AuthError('different_google_account')
                    access=tokens.get('access_token')
                    if not isinstance(access,str) or not access: raise AuthError('gmail_profile_failed')
                    if provider.profile(access)!=identity['email']: raise AuthError('different_gmail_account')
                    current.gmail_status='checked'
            except AuthError as exc:
                current.last_error=str(exc) # All AuthErrors use fixed sanitized codes only.
            except Exception:
                current.last_error='provider_unavailable'
            finally:
                if isinstance(tokens,dict):
                    provider.discard(tokens.get('access_token'))
                    tokens.clear()
                tokens=None
            return response

    if home_enabled:
        from .google_home import install_home
        install_home(app,db_path,session,csrf,lock,clock=clock)
    return app


class SafeParser(argparse.ArgumentParser):
    def error(self,message):
        self.print_usage(sys.stderr)
        self.exit(2,'지원되지 않는 옵션입니다. 인증 정보는 명령줄 인수로 넣지 마세요.\n')


def main():
    parser=SafeParser(description='CHAM account pilot; mock by default')
    parser.add_argument('--mode',choices=['mock','google'],default='mock')
    parser.add_argument('--port',type=int,default=0)
    parser.add_argument('--client-id',default='synthetic-client')
    args=parser.parse_args()
    if args.port in (18768,18781,11434): raise SystemExit('protected_port')
    if args.mode=='google' and (not args.port or not args.client_id.endswith('.apps.googleusercontent.com')):
        raise SystemExit('google_mode_requires_explicit_registered_port_and_client_id')
    if args.mode=='google' and not sys.stdin.isatty():
        raise SystemExit('google_mode_requires_interactive_secret_prompt')
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    sock.bind(('127.0.0.1',args.port))
    config=Config(base_url='http://127.0.0.1:'+str(sock.getsockname()[1]),client_id=args.client_id)
    provider=MockProvider(args.client_id) if args.mode=='mock' else GoogleProvider(args.client_id,getpass.getpass('Google Web OAuth client secret (memory only): '))
    run=Path(tempfile.mkdtemp(prefix='cham-google-account-'))
    app=create_app(config,provider,run/'synthetic.sqlite3')
    print(json.dumps({'url':config.base_url,'redirect_uri':config.redirect_uri,'mode':provider.mode,'data':'fresh_synthetic_sqlite_only'}),flush=True)
    import uvicorn
    try: uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=sock.getsockname()[1],log_level='error',access_log=False)).run(sockets=[sock])
    finally: sock.close()

if __name__=='__main__': main()
