"""Isolated Phase 2 Agent HTTP API + Mobile-friendly Proposal & Developer Trace UI.

Preserves `web_mvp.py` and `web_ui.py` untouched. Binds to `127.0.0.1` only.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict

from .llm_adapters import resolve_llm_provider
from .memory_mcp_core import ChamMemoryMcpCore
from .models import ChamError, Principal
from .phase2_schedule_agent import ChamSupervisorAgent, ExternalCalendarMcpClient


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    utterance: str


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    proposal: dict[str, Any]
    confirmation_token: str
    request_id: str


_AGENT_HTML = """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>CHAM AI Agent (Phase 2)</title>
<style>
  :root { --bg:#F6F8FB; --card:#FFFFFF; --ink:#17212B; --muted:#5A6B7B; --accent:#1D6FA5; --warn:#B45309; --warn-bg:#FEF3C7; --border:#DCE4EE; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,'Malgun Gothic',sans-serif; background:var(--bg); color:var(--ink); }
  .wrap { max-width:440px; margin:0 auto; padding:16px; }
  h1 { font-size:20px; margin:0 0 4px; }
  .sub { font-size:13px; color:var(--muted); margin:0 0 14px; }
  .pill { display:inline-block; font-size:12px; padding:4px 10px; border-radius:999px; background:#E6F2FA; color:#124E78; margin-bottom:12px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:14px; padding:14px; margin-bottom:12px; }
  textarea { width:100%; min-height:74px; border:1px solid var(--border); border-radius:10px; padding:10px; font-size:15px; resize:vertical; }
  button { border:0; border-radius:10px; padding:11px 14px; font-size:14px; font-weight:600; cursor:pointer; }
  .primary { background:var(--accent); color:#fff; width:100%; margin-top:8px; }
  .secondary { background:#EAF0F6; color:var(--ink); }
  .row { display:flex; gap:8px; margin-top:10px; }
  .warn { background:var(--warn-bg); color:var(--warn); padding:10px; border-radius:10px; font-size:13px; margin:8px 0; }
  .muted { color:var(--muted); font-size:13px; }
  pre { background:#0F172A; color:#E2E8F0; padding:10px; border-radius:10px; font-size:11px; overflow:auto; }
</style>
</head>
<body>
<div class="wrap">
  <h1>참! CHAM Agent</h1>
  <p class="sub">기억하는 것은 CHAM이, 일상은 사용자가.</p>
  <div id="modePill" class="pill">연결 상태 확인 중...</div>

  <div class="card">
    <textarea id="utterance" placeholder="예: 다음 주 금요일 저녁 7시에 민지랑 강남에서 밥 먹기로 했어. 빌린 책도 돌려줘야 해."></textarea>
    <button class="primary" id="analyzeBtn">초안 및 관련 기억 확인</button>
  </div>

  <div id="proposalArea"></div>

  <div class="card">
    <details id="devDetails">
      <summary style="cursor:pointer;font-weight:600;font-size:13px;">개발자 모드 · Agent / MCP 실행 추적</summary>
      <div id="traceArea" class="muted" style="margin-top:8px;">아직 실행 기록이 없습니다.</div>
    </details>
  </div>
</div>
<script>
let currentTurn = null;
function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}
async function loadTraces() {
  const r = await fetch('/api/agent/traces');
  const d = await r.json();
  document.getElementById('modePill').textContent = 'LLM 모드: ' + d.provider_mode;
  const area = document.getElementById('traceArea');
  area.innerHTML = '';
  if (!d.traces.length) { area.textContent = '아직 실행 기록이 없습니다.'; return; }
  const pre = el('pre', JSON.stringify(d.traces.slice(0, 5), null, 2));
  area.appendChild(pre);
}
function renderProposal(turn) {
  const area = document.getElementById('proposalArea');
  area.innerHTML = '';
  const card = el('div', null, 'card');
  card.appendChild(el('strong', '확인 후 저장됩니다 (아직 저장 전)'));
  if (turn.schedule_draft) {
    const s = turn.schedule_draft;
    card.appendChild(el('p', '일정 초안: ' + s.title + ' · ' + s.scheduled_date + ' ' + (s.start_time || '시간 미정')));
  }
  if (turn.conflicts && turn.conflicts.length) {
    const w = el('div', '기존 일정과 겹치는 시간이 있어요: ' + turn.conflicts.map(c => c.title + ' (' + c.start_time + ')').join(', '), 'warn');
    card.appendChild(w);
  }
  if (turn.new_memory_draft) {
    const m = turn.new_memory_draft;
    card.appendChild(el('p', '새 기억 초안: ' + m.action + ' (대상: ' + m.person_id + ')'));
  }
  if (turn.existing_related_memories && turn.existing_related_memories.length) {
    card.appendChild(el('p', '이전 기억을 찾았어요: ' + turn.existing_related_memories.map(m => m.action).join(', '), 'muted'));
  }
  const row = el('div', null, 'row');
  const okBtn = el('button', '확인하고 저장', 'primary');
  okBtn.style.marginTop = '0';
  okBtn.onclick = async () => {
    const res = await fetch('/api/agent/confirm', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        proposal: turn.proposal_payload,
        confirmation_token: turn.confirmation_token,
        request_id: 'ui-' + Date.now()
      })
    });
    const out = await res.json();
    area.innerHTML = '';
    const done = el('div', null, 'card');
    done.appendChild(el('strong', res.ok ? '확인 후 저장되었습니다.' : ('저장 실패: ' + (out.detail || '오류'))));
    area.appendChild(done);
    loadTraces();
  };
  const cancelBtn = el('button', '취소', 'secondary');
  cancelBtn.onclick = () => { area.innerHTML = ''; currentTurn = null; };
  row.appendChild(okBtn);
  row.appendChild(cancelBtn);
  card.appendChild(row);
  area.appendChild(card);
}
document.getElementById('analyzeBtn').onclick = async () => {
  const utterance = document.getElementById('utterance').value.trim();
  if (!utterance) return;
  const r = await fetch('/api/agent/turn', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({utterance})
  });
  currentTurn = await r.json();
  renderProposal(currentTurn);
  loadTraces();
};
loadTraces();
</script>
</body>
</html>
"""


def create_cham_agent_app(
    *,
    db_path: Path | str,
    user_id: str = 'local-user',
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    provider=None,
    external_calendar: ExternalCalendarMcpClient | None = None,
) -> FastAPI:
    core = ChamMemoryMcpCore(db_path=db_path, clock=clock)
    active_provider = provider if provider is not None else resolve_llm_provider()
    agent = ChamSupervisorAgent(
        core=core,
        provider=active_provider,
        external_calendar=external_calendar,
    )
    principal = Principal(user_id=user_id)

    app = FastAPI(title='CHAM Phase 2 Agent API')

    @app.get('/', response_class=HTMLResponse)
    async def index():
        return _AGENT_HTML

    @app.post('/api/agent/turn')
    async def analyze_turn(req: TurnRequest):
        try:
            return agent.analyze_turn(principal, req.utterance)
        except ChamError as err:
            raise HTTPException(status_code=400, detail=err.code)

    @app.post('/api/agent/confirm')
    async def confirm_turn(req: ConfirmRequest):
        try:
            return agent.confirm_unified_turn(
                principal,
                proposal=req.proposal,
                confirmation_token=req.confirmation_token,
                request_id=req.request_id,
            )
        except ChamError as err:
            status = 403 if err.code == 'confirmation_required' else 400
            raise HTTPException(status_code=status, detail=err.code)

    @app.get('/api/agent/briefing')
    async def briefing(target_date: str | None = None):
        try:
            return core.get_daily_briefing(principal, target_date=target_date)
        except ChamError as err:
            raise HTTPException(status_code=400, detail=err.code)

    @app.get('/api/agent/traces')
    async def traces():
        return {
            'provider_mode': getattr(active_provider, 'provider_mode', 'unknown'),
            'traces': core.list_traces(principal),
        }

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description='CHAM Phase 2 Agent Local Web Server')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8791)
    parser.add_argument('--db-path', default='data/cham_agent_demo.sqlite3')
    args = parser.parse_args()

    import uvicorn

    db_path = Path(args.db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    app = create_cham_agent_app(db_path=db_path)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == '__main__':
    main()
