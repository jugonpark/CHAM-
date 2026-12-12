"""Synthetic submission service contract. No database/account/external service."""
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import uvicorn

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import server


def test_draft_is_rule_based_unconfirmed_and_unsupported_never_stores():
    result=server.preview_umbrella('민지 만나면 우산 돌려주기')
    assert result['mode']=='synthetic_read_only' and result['persist_write_count']==0
    assert result['proposals'][0]['draft']['confirmed'] is False
    assert result['proposals'][0]['draft']['trigger']['person_id']=='민지'
    assert result['proposals'][0]['draft']['deadline'] is None
    assert server.preview_umbrella('민수 만나면 책 돌려주기')['proposals']==[]


def test_fixed_states_keep_same_memory_and_never_mutate():
    active=server.inspect_umbrella('active')
    canceled=server.inspect_umbrella('canceled')
    replacement=server.inspect_umbrella('replacement')
    completed=server.inspect_umbrella('completed')
    assert active['now_items'] and not active['waiting_items']
    assert not canceled['now_items'] and canceled['waiting_items']
    assert replacement['now_items'] and replacement['context_id']!=active['context_id']
    assert not completed['now_items'] and not completed['waiting_items']
    assert len({r['memory_id'] for r in (active,canceled,replacement,completed)})==1
    for r in (active,canceled,replacement,completed):assert r['persist_write_count']==0
    assert server.inspect_umbrella('active')==active
    with pytest.raises(ValueError):server.inspect_umbrella('anything')


@contextmanager
def live():
    sock=socket.socket();sock.bind(('127.0.0.1',0))
    base='http://127.0.0.1:'+str(sock.getsockname()[1])
    runtime=uvicorn.Server(uvicorn.Config(server.app,log_level='critical',access_log=False))
    thread=threading.Thread(target=lambda:runtime.run(sockets=[sock]),daemon=True);thread.start()
    try:
        for _ in range(100):
            if runtime.started:break
            time.sleep(.05)
        assert runtime.started
        yield base
    finally:
        runtime.should_exit=True;thread.join(10);sock.close()
        assert not thread.is_alive()


def test_official_sdk_streamable_http_list_calls_and_no_write_tool(tmp_path):
    original=set(tmp_path.iterdir())
    with live() as base:
        assert httpx.get(base+'/healthz',trust_env=False).json()['status']=='ok'
        async def run():
            async with streamable_http_client(base+'/mcp') as (read,write,_):
                async with ClientSession(read,write) as session:
                    assert (await session.initialize()).serverInfo.name=='cham-synthetic-readonly'
                    listing=await session.list_tools()
                    assert {t.name for t in listing.tools}=={'preview_umbrella','inspect_umbrella'}
                    for tool in listing.tools:
                        assert tool.annotations.readOnlyHint and not tool.annotations.openWorldHint
                        assert 'user_id' not in tool.inputSchema.get('properties',{})
                    async def call(name,args):
                        r=await session.call_tool(name,args)
                        assert not r.isError
                        data=json.loads(next(c.text for c in r.content if c.type=='text'))
                        assert r.structuredContent==data
                        return data
                    draft=await call('preview_umbrella',{'utterance':'민지 만나면 우산 돌려주기'})
                    assert draft['proposals'][0]['draft']['confirmed'] is False
                    a=await call('inspect_umbrella',{'state':'active'})
                    c=await call('inspect_umbrella',{'state':'canceled'})
                    b=await call('inspect_umbrella',{'state':'replacement'})
                    d=await call('inspect_umbrella',{'state':'completed'})
                    assert a['now_items'] and not c['now_items'] and c['waiting_items']
                    assert b['now_items'] and not d['now_items'] and not d['waiting_items']
                    assert (await call('inspect_umbrella',{'state':'active'}))==a
                    assert (await session.call_tool('create_memory',{'action':'x'})).isError
                    assert (await session.call_tool('inspect_umbrella',{'state':'arbitrary'})).isError
        asyncio.run(run())
    assert set(tmp_path.iterdir())==original


def test_no_storage_auth_models_or_dynamic_io_imports_and_container_port():
    import ast
    code=Path(server.__file__).read_text(encoding='utf-8')
    names={n.module for n in ast.walk(ast.parse(code)) if isinstance(n,ast.ImportFrom)}
    assert 'cham.matching' in names and 'cham.korean_extractor' in names
    for forbidden in ('sqlite3','MemoryService','google_account','mcp_http','requests','subprocess','eval('):
        assert forbidden not in code
    docker=(Path(server.__file__).parent/'Dockerfile').read_text(encoding='utf-8')
    assert 'EXPOSE 8000' in docker and 'CHAM_CONTAINER=1' in docker


def test_actual_pc_entrypoint_uses_random_loopback_and_sdk_call():
    root=Path(server.__file__).parent
    env=dict(os.environ,PYTHONPATH=str(root/'src'),PYTHONDONTWRITEBYTECODE='1')
    env.pop('CHAM_CONTAINER',None)
    process=subprocess.Popen([sys.executable,'-X','utf8','-B','server.py'],cwd=root,env=env,
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8')
    try:
        launch=json.loads(process.stdout.readline())
        from urllib.parse import urlparse
        url=launch['url'];parsed=urlparse(url)
        assert parsed.hostname=='127.0.0.1' and parsed.port not in (8000,8080,18768,18781)
        async def run():
            for _ in range(100):
                try:
                    if httpx.get(url.replace('/mcp','/healthz'),trust_env=False).status_code==200:break
                except httpx.ConnectError:pass
                await asyncio.sleep(.05)
            async with streamable_http_client(url) as (read,write,_):
                async with ClientSession(read,write) as client:
                    await client.initialize()
                    result=await client.call_tool('inspect_umbrella',{'state':'replacement'})
                    assert not result.isError and result.structuredContent['now_items']
        asyncio.run(run())
    finally:
        process.terminate();process.communicate(timeout=10)
