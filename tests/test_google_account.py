import hashlib
from pathlib import Path
import sys
import time
from urllib.parse import urlparse,parse_qs

import pytest
from fastapi.testclient import TestClient

sys.dont_write_bytecode=True
sys.path.insert(0,str(Path(__file__).parent))
if Path(__file__).with_name('google_account.py').exists():
    from google_account import Config, MockProvider, create_app
else:
    from cham.google_account import Config, MockProvider, create_app

BASE='http://127.0.0.1:53647'


@pytest.fixture
def setup(tmp_path):
    clock=[time.time()]
    provider=MockProvider('synthetic-client',clock=lambda:clock[0])
    app=create_app(Config(base_url=BASE,client_id='synthetic-client'),provider,tmp_path/'synthetic.sqlite3',clock=lambda:clock[0])
    return app,provider,clock


def client(app): return TestClient(app,base_url=BASE,follow_redirects=False)


def init(c):
    assert c.get('/').status_code==200
    return c.get('/api/account').json()


def begin(c,flow):
    state=c.get('/api/account').json()
    response=c.post('/auth/'+flow,json={'csrf':state['csrf']},headers={'Origin':BASE})
    assert response.status_code==200,response.text
    uri=response.json()['authorization_url']
    values={k:v[0] for k,v in parse_qs(urlparse(uri).query).items()}
    return uri,values


def approve(c,values,choice='a'):
    state=c.get('/api/account').json()
    response=c.post('/mock/decision',json={'csrf':state['csrf'],'state':values['state'],'choice':choice},headers={'Origin':BASE})
    assert response.status_code==200,response.text
    return response.json()['callback_url']


def login(c):
    init(c)
    _,values=begin(c,'login')
    callback=approve(c,values)
    assert c.get(callback).status_code==303
    assert c.get('/api/account').json()['logged_in']


def test_browser_entry_login_and_gmail_are_separate_scopes_and_states(setup):
    app,p,clock=setup
    with client(app) as c:
        first=init(c)
        assert not first['logged_in'] and first['gmail_status']=='not_checked'
        uri,values=begin(c,'login')
        assert set(values['scope'].split())=={'openid','email'}
        assert values['code_challenge_method']=='S256' and 'nonce' in values
        assert values.get('access_type')!='offline'
        callback=approve(c,values)
        assert c.get(callback).status_code==303
        state=c.get('/api/account').json()
        assert state['logged_in'] and state['gmail_status']=='not_checked' and p.profile_calls==0
        _,values=begin(c,'gmail')
        assert set(values['scope'].split())=={'openid','email','https://www.googleapis.com/auth/gmail.metadata'}
        assert c.get(approve(c,values)).status_code==303
        state=c.get('/api/account').json()
        assert state['gmail_status']=='checked' and p.profile_calls==1
        assert p.retained_access_tokens==0
        assert p.mail_calls==0
        assert c.get('/api/cham/memories').json()=={'memories':[]}


@pytest.mark.parametrize('claim,value',[
    ('iss','https://attacker.invalid'),('aud','wrong-client'),('exp',1),('nonce','wrong-nonce'),
    ('email_verified',False),('email_verified','true'),('sub',''),('iat',9999999999),
])
def test_invalid_verified_claims_do_not_log_in(setup,claim,value):
    app,p,_=setup
    p.claim_overrides={claim:value}
    with client(app) as c:
        init(c);_,values=begin(c,'login')
        response=c.get(approve(c,values))
        assert response.status_code==303
        state=c.get('/api/account').json()
        assert not state['logged_in'] and state['last_error']=='invalid_identity'
        assert p.retained_access_tokens==0


def test_wrong_signature_is_not_trusted(setup):
    app,p,_=setup
    p.bad_signature=True
    with client(app) as c:
        init(c);_,values=begin(c,'login')
        c.get(approve(c,values))
        assert not c.get('/api/account').json()['logged_in']


def test_state_expiry_and_replay_do_not_exchange_code(setup):
    app,p,clock=setup
    with client(app) as c:
        init(c);_,values=begin(c,'login');callback=approve(c,values)
        clock[0]+=301
        assert c.get(callback).status_code==400 and p.exchanges==0
        clock[0]-=301
        assert c.get(callback).status_code==400 and p.exchanges==0


def test_success_callback_is_single_use_and_cookie_rotates(setup):
    app,p,_=setup
    with client(app) as c:
        init(c);old=c.cookies.get('cham_account_sid')
        _,values=begin(c,'login');callback=approve(c,values)
        assert c.get(callback).status_code==303
        assert c.cookies.get('cham_account_sid')!=old
        assert c.get(callback).status_code==400 and p.exchanges==1


def test_cross_browser_state_is_not_accepted(setup):
    app,p,_=setup
    with client(app) as a,client(app) as b:
        init(a);init(b)
        _,values=begin(a,'login');callback=approve(a,values)
        assert b.get(callback).status_code==400 and p.exchanges==0
        assert a.get(callback).status_code==303
        assert not b.get('/api/account').json()['logged_in']


def test_google_denial_is_consumed_without_login_or_profile(setup):
    app,p,_=setup
    with client(app) as c:
        init(c);_,values=begin(c,'login');callback=approve(c,values,'deny')
        assert c.get(callback).status_code==303
        assert not c.get('/api/account').json()['logged_in']
        assert p.exchanges==0 and p.profile_calls==0
        assert c.get(callback).status_code==400


def test_gmail_requires_existing_login_and_explicit_same_origin_csrf(setup):
    app,p,_=setup
    with client(app) as c:
        state=init(c)
        assert c.post('/auth/gmail',json={'csrf':state['csrf']},headers={'Origin':BASE}).status_code==401
        assert c.post('/auth/login',json={'csrf':'wrong'},headers={'Origin':BASE}).status_code==403
        assert c.post('/auth/login',json={'csrf':state['csrf']},headers={'Origin':'http://127.0.0.1:12345'}).status_code==403


def test_gmail_other_google_sub_never_calls_profile_or_rebinds_principal(setup):
    app,p,_=setup
    with client(app) as c:
        login(c)
        _,values=begin(c,'gmail')
        c.get(approve(c,values,'b'))
        state=c.get('/api/account').json()
        assert state['logged_in'] and state['gmail_status']=='not_checked'
        assert state['last_error']=='different_google_account' and p.profile_calls==0


@pytest.mark.parametrize('status',[401,403])
def test_gmail_profile_auth_failure_is_one_shot(setup,status):
    app,p,_=setup
    p.profile_status=status
    with client(app) as c:
        login(c);_,values=begin(c,'gmail');c.get(approve(c,values))
        state=c.get('/api/account').json()
        assert state['gmail_status']=='not_checked' and state['last_error']=='gmail_profile_failed'
        assert p.profile_calls==1 and p.retained_access_tokens==0


def test_cross_account_profile_response_is_rejected(setup):
    app,p,_=setup
    p.wrong_profile=True
    with client(app) as c:
        login(c);_,values=begin(c,'gmail');c.get(approve(c,values))
        assert c.get('/api/account').json()['last_error']=='different_gmail_account'
        assert p.profile_calls==1 and p.retained_access_tokens==0


def test_gmail_concurrent_attempt_and_refresh_token_are_rejected(setup):
    app,p,_=setup
    with client(app) as c:
        login(c);_,values=begin(c,'gmail')
        state=c.get('/api/account').json()
        assert c.post('/auth/gmail',json={'csrf':state['csrf']},headers={'Origin':BASE}).status_code==409
        p.inject_refresh_token=True
        c.get(approve(c,values))
        assert c.get('/api/account').json()['last_error']=='unexpected_refresh_token'
        assert p.profile_calls==0 and p.retained_access_tokens==0


def test_no_automatic_binding_to_legacy_cham_principal(setup):
    app,p,_=setup
    core=app.state.memory
    from cham.models import Principal,MemoryDraft,Trigger
    core.save_memory(Principal(user_id='local-web-demo-user'),MemoryDraft(action='기존 사용자 가상 메모',trigger=Trigger(kind='person_meeting',person_id='민수'),confirmed=True),'legacy-fixture')
    with client(app) as c:
        login(c)
        assert c.get('/api/cham/memories').json()=={'memories':[]}
        assert len(core.list_memories(Principal(user_id='local-web-demo-user')))==1


def test_session_logout_invalidates_pending_gmail_callback(setup):
    app,p,_=setup
    with client(app) as c:
        login(c);_,values=begin(c,'gmail');callback=approve(c,values)
        state=c.get('/api/account').json()
        assert c.post('/auth/logout',json={'csrf':state['csrf']},headers={'Origin':BASE}).status_code==200
        assert c.get(callback).status_code in (400,401) and p.profile_calls==0


def test_loopback_cookie_and_response_do_not_expose_identity_details(setup):
    app,p,_=setup
    with client(app) as c:
        response=c.get('/')
        cookie=response.headers['set-cookie'].lower()
        assert 'httponly' in cookie and 'samesite=lax' in cookie and 'domain=' not in cookie
        assert response.headers['referrer-policy']=='no-referrer'
        login(c)
        text=c.get('/api/account').text
        assert '@' not in text and 'access_token' not in text and 'id_token' not in text


def test_non_loopback_configuration_is_not_allowed():
    with pytest.raises(ValueError): Config(base_url='http://0.0.0.0:53647',client_id='synthetic-client')


def test_cross_session_code_swap_fails_pkce(setup):
    app,p,_=setup
    from urllib.parse import urlencode
    with client(app) as a,client(app) as b:
        init(a);init(b)
        _,av=begin(a,'login');_,bv=begin(b,'login')
        approve(a,av);other=approve(b,bv)
        code=parse_qs(urlparse(other).query)['code'][0]
        a.get('/auth/callback?'+urlencode({'state':av['state'],'code':code}))
        state=a.get('/api/account').json()
        assert not state['logged_in'] and state['last_error']=='code_exchange_failed'


def test_google_provider_uses_only_pinned_https_endpoints_with_injected_mock_transport():
    import httpx
    if Path(__file__).with_name('google_account.py').exists():
        from google_account import GoogleProvider
    else: from cham.google_account import GoogleProvider
    seen=[]
    def handler(request):
        seen.append((request.method,str(request.url)))
        if request.url.path=='/token':
            fields=parse_qs(request.content.decode())
            assert fields['code_verifier']==['synthetic-verifier']
            assert fields['grant_type']==['authorization_code']
            assert fields['redirect_uri']==[BASE+'/auth/callback']
            assert 'refresh_token' not in fields
            return httpx.Response(200,json={'token_type':'Bearer'})
        if request.url.path=='/oauth2/v3/certs': return httpx.Response(200,json={'keys':[]})
        assert request.url.path=='/gmail/v1/users/me/profile'
        assert dict(request.url.params)=={'fields':'emailAddress'}
        assert request.content==b''
        return httpx.Response(200,json={'emailAddress':'synthetic-a@example.test'})
    provider=GoogleProvider('synthetic-client','synthetic-not-a-real-secret',transport=httpx.MockTransport(handler))
    provider.exchange('synthetic-code','synthetic-verifier',BASE+'/auth/callback')
    provider.keys()
    assert provider.profile('synthetic-access')=='synthetic-a@example.test'
    assert seen==[('POST','https://oauth2.googleapis.com/token'),('GET','https://www.googleapis.com/oauth2/v3/certs'),
                  ('GET','https://gmail.googleapis.com/gmail/v1/users/me/profile?fields=emailAddress')]


def test_jwt_wrong_algorithm_is_rejected_without_using_claims():
    import jwt
    if Path(__file__).with_name('google_account.py').exists():
        from google_account import verified_identity,AuthError
    else: from cham.google_account import verified_identity,AuthError
    encoded=jwt.encode({'iss':'https://accounts.google.com'},'synthetic-test-key-of-at-least-32-characters',algorithm='HS256',headers={'kid':'synthetic-rsa-key'})
    with pytest.raises(AuthError,match='invalid_identity'):
        verified_identity(encoded,{'keys':[]},'synthetic-client','synthetic-nonce')


def test_extra_granted_scope_is_rejected_without_profile(setup):
    app,p,_=setup
    exchange=p.exchange
    def extra(*args):
        value=exchange(*args)
        value['scope']+=' https://mail.google.com/'
        return value
    p.exchange=extra
    with client(app) as c:
        init(c);_,values=begin(c,'login');c.get(approve(c,values))
        state=c.get('/api/account').json()
        assert not state['logged_in'] and state['last_error']=='unexpected_token_scope'
        assert p.retained_access_tokens==0 and p.profile_calls==0


def test_google_accounts_have_independent_new_principal_data(setup):
    app,p,_=setup
    if Path(__file__).with_name('google_account.py').exists():
        from google_account import principal_for
    else: from cham.google_account import principal_for
    from cham.models import MemoryDraft,Trigger
    with client(app) as a,client(app) as b:
        login(a)
        init(b);_,bv=begin(b,'login');b.get(approve(b,bv,'b'))
        app.state.memory.save_memory(principal_for('synthetic-sub-a'),MemoryDraft(action='가상 A 전용 메모',trigger=Trigger(kind='person_meeting',person_id='민수'),confirmed=True),'user-a-synthetic')
        assert len(a.get('/api/cham/memories').json()['memories'])==1
        assert b.get('/api/cham/memories').json()=={'memories':[]}


def test_expired_pending_gmail_can_be_replaced_by_an_explicit_new_attempt(setup):
    app,p,clock=setup
    with client(app) as c:
        login(c);_,first=begin(c,'gmail')
        clock[0]+=301
        _,second=begin(c,'gmail')
        assert first['state']!=second['state']
        assert c.get(approve(c,second)).status_code==303
        assert c.get('/api/account').json()['gmail_status']=='checked'


def test_expired_login_session_is_not_authenticated(setup):
    app,p,clock=setup
    with client(app) as c:
        login(c);clock[0]+=1201
        assert c.get('/api/account').status_code==401
        assert c.get('/api/cham/memories').status_code==401


def test_cli_rejects_unrecognized_credential_argument_without_echo():
    import subprocess
    script=Path(__file__).with_name('google_account.py')
    if not script.exists():
        import cham.google_account
        script=Path(cham.google_account.__file__)
    result=subprocess.run([sys.executable,'-X','utf8','-B',str(script),'--access-token','DO_NOT_ECHO_SYNTHETIC_MARKER'],capture_output=True,text=True,encoding='utf-8')
    assert result.returncode==2
    assert 'DO_NOT_ECHO_SYNTHETIC_MARKER' not in result.stdout+result.stderr
