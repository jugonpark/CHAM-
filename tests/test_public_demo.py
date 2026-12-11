"""CLI -> HTTP -> signed synthetic login -> capture/save/read; no real accounts."""
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest


@pytest.mark.parametrize('port',[18768,18781,11434])
def test_public_demo_rejects_protected_ports(port):
    result=subprocess.run([sys.executable,'-B','-m','cham.demo','--port',str(port)],capture_output=True,text=True,timeout=15)
    assert result.returncode!=0 and 'protected_port' in result.stderr


def test_public_demo_cli_uses_mock_fresh_loopback_and_no_control_html(tmp_path):
    root=Path(__file__).resolve().parents[1]
    env=dict(os.environ,PYTHONPATH=str(root/'src'),PYTHONDONTWRITEBYTECODE='1')
    process=subprocess.Popen([sys.executable,'-X','utf8','-B','-m','cham.demo'],cwd=tmp_path,env=env,
                             stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8')
    try:
        queue=Queue()
        threading.Thread(target=lambda:queue.put(process.stdout.readline()),daemon=True).start()
        info=json.loads(queue.get(timeout=15))
        assert info['mode']=='mock_signed_oidc'
        assert urlparse(info['url']).hostname=='127.0.0.1'
        with httpx.Client(base_url=info['url'],trust_env=False,follow_redirects=False,timeout=5) as c:
            for attempt in range(30):
                try:
                    response=c.get('/')
                    break
                except httpx.ConnectError:
                    if attempt==29: raise
                    time.sleep(.05)
            assert response.status_code==200
            assert c.get('/pilot').status_code==404
            assert c.get('/mobile-preflight').status_code==404
            account=c.get('/api/account').json()
            h={'Origin':info['url']}
            start=c.post('/auth/login',json={'csrf':account['csrf']},headers=h)
            values={k:v[0] for k,v in parse_qs(urlparse(start.json()['authorization_url']).query).items()}
            callback=c.post('/mock/decision',json={'csrf':account['csrf'],'state':values['state'],'choice':'a'},headers=h).json()['callback_url']
            assert c.get(callback).status_code==303
            assert 'utteranceInput' in c.get('/').text
            account=c.get('/api/account').json()
            h.update({'X-CHAM-CSRF':account['csrf'],'X-CHAM-View':account['view_scope']})
            proposal=c.post('/api/propose',json={'utterance':'민지 만나면 우산 돌려줄래'},headers=h).json()['proposals'][0]
            assert c.get('/api/state',headers=h).json()['waiting_items']==[]
            body={'proposal':proposal,'approved':True,'request_id':'public-cli-synthetic'}
            assert c.post('/api/memories/confirm',json=body,headers=h).status_code==200
            assert c.post('/api/memories/confirm',json=body,headers=h).status_code==200
            assert len(c.get('/api/state',headers=h).json()['waiting_items'])==1
            assert account['gmail_status']=='not_checked'
    finally:
        process.terminate()
        try: process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill();process.wait(timeout=5)
