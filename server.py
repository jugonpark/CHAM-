"""Public synthetic-only MCP. No personal memory service or mutable user state."""
from __future__ import annotations

from datetime import datetime
import json
import os
import socket
from typing import Annotated, Any, Literal
from typing_extensions import TypedDict
from zoneinfo import ZoneInfo

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.responses import JSONResponse
import uvicorn

from cham.korean_extractor import KoreanRuleExtractor
from cham.matching import match_memory
from cham.models import ContextEvent, Memory, Trigger

NOW=datetime(2026,12,12,14,40,tzinfo=ZoneInfo('Asia/Seoul'))
State=Literal['active','canceled','replacement','completed']
NOTICE='고정 가상 우산 사례입니다. 실제 기록·일정·알림을 저장하거나 변경하지 않습니다.'


class PreviewResult(TypedDict):
    mode: Literal['synthetic_read_only']
    notice: str
    persist_write_count: Literal[0]
    proposals: list[dict[str,Any]]
    clarifications: list[dict[str,Any]]
    abstained: bool
    reason: str|None


class StateResult(TypedDict):
    mode: Literal['synthetic_read_only']
    notice: str
    state: State
    memory_id: str
    memory_status: Literal['pending','completed']
    context_id: str
    context_status: Literal['active','canceled']
    now_items: list[dict[str,Any]]
    waiting_items: list[dict[str,Any]]
    evidence: list[str]
    suppression_reason: str|None
    explanation: str
    persist_write_count: Literal[0]
    model_calls: Literal[0]


def preview_umbrella(utterance: Annotated[str,Field(min_length=1,max_length=1000)]) -> PreviewResult:
    """가상 문장 '민지 만나면 우산 돌려주기'의 미확정 초안만 확인. 저장하지 않음."""
    if not isinstance(utterance,str) or not 1<=len(utterance)<=1000:
        raise ValueError('synthetic_input_length')
    result=KoreanRuleExtractor().propose(utterance,NOW).model_dump(mode='json')
    if any(p['draft']['trigger']['person_id']!='민지' or '우산' not in p['draft']['action']
           for p in result['proposals']):
        result.update(proposals=[],abstained=True,reason='synthetic_umbrella_scenario_only')
    return {'mode':'synthetic_read_only','notice':NOTICE,'persist_write_count':0,
            'proposals':result['proposals'],'clarifications':result['clarifications'],
            'abstained':result['abstained'],'reason':result['reason']}


def inspect_umbrella(state: State='active') -> StateResult:
    """가상 약속 상태(active/취소 canceled/새 약속 replacement/완료 completed)별 우산 기억을 조회. 상태를 실제 변경하지 않음."""
    if state not in ('active','canceled','replacement','completed'):
        raise ValueError('unsupported_synthetic_state')
    memory=Memory(id='demo-umbrella-1',user_id='synthetic-demo',action='우산 돌려주기',
        trigger=Trigger(kind='person_meeting',person_id='민지'),prep_items=['우산'],deadline=None,
        status='completed' if state=='completed' else 'pending',revision=2 if state=='completed' else 1,
        completed_at=NOW if state=='completed' else None,created_at=NOW,updated_at=NOW)
    context=ContextEvent(id='demo-meeting-b' if state=='replacement' else 'demo-meeting-a',
        user_id='synthetic-demo',event_type='person_meeting',people=['민지'],observed_at=NOW,
        starts_at=NOW.replace(hour=15),source='local_schedule',title='가상 민지 약속',
        scheduled_date=NOW.date(),status='canceled' if state=='canceled' else 'active',revision=1)
    decision=match_memory(memory,context,NOW)
    item={'memory_id':memory.id,'action':memory.action,'person_id':'민지','prep_items':['우산']}
    explanations={
        'active':'가상 활성 약속에 우산 기억이 연결돼요.',
        'canceled':'가상 약속만 취소되어 우산 기억은 대기해요.',
        'replacement':'새 가상 약속에 동일한 우산 기억이 다시 연결돼요.',
        'completed':'완료된 가상 기억은 챙길 일과 대기에 다시 나오지 않아요.'}
    return {'mode':'synthetic_read_only','notice':NOTICE,'state':state,'memory_id':memory.id,
        'memory_status':memory.status,'context_id':context.id,'context_status':context.status,
        'now_items':[item] if decision.matched else [],
        'waiting_items':[item] if memory.status=='pending' and not decision.matched else [],
        'evidence':list(decision.evidence),'suppression_reason':decision.suppression_reason,
        'explanation':explanations[state],'persist_write_count':0,'model_calls':0}


# This public, stateless synthetic service deliberately has no personal/authenticated tool set.
mcp=FastMCP('cham-synthetic-readonly',host='0.0.0.0',stateless_http=True,json_response=True,
    instructions='합성 우산 데모의 읽기 전용 도구 두 개만 제공합니다. 저장·실제 취소·외부 알림으로 설명하지 마세요.')
READ_ONLY=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True,openWorldHint=False)
mcp.tool(annotations=READ_ONLY,structured_output=True)(preview_umbrella)
mcp.tool(annotations=READ_ONLY,structured_output=True)(inspect_umbrella)


@mcp.custom_route('/healthz',methods=['GET'])
async def healthz(request):
    return JSONResponse({'status':'ok','mode':'synthetic_read_only','transport':'streamable_http',
        'endpoint':'/mcp','persistent_storage':False,'model_calls':0})


app=mcp.streamable_http_app()

if __name__=='__main__':
    if os.environ.get('CHAM_CONTAINER')=='1':
        uvicorn.run(app,host='0.0.0.0',port=8000,log_level='warning',access_log=False)
    else:
        sock=socket.socket();sock.bind(('127.0.0.1',0))
        print(json.dumps({'url':'http://127.0.0.1:'+str(sock.getsockname()[1])+'/mcp',
                          'mode':'synthetic_read_only'}),flush=True)
        try:uvicorn.Server(uvicorn.Config(app,log_level='warning',access_log=False)).run(sockets=[sock])
        finally:sock.close()
