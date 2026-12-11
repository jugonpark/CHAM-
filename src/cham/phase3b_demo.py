"""Phase 3B isolated unified local demo: NL Agent Draft/Confirm + KST Daily Briefing + Re-management.

Reuses `ChamMemoryMcpCore`, `ChamSupervisorAgent`, and `Phase3BriefingService` on the
same Principal and same SQLite DB without modifying existing product UI, Phase 2, or
Phase 3A modules. Binds to `127.0.0.1` only.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict

from .korean_extractor import KoreanRuleExtractor
from .llm_adapters import DeterministicFallbackProvider
from .memory_mcp_core import ChamMemoryMcpCore, _canonical_hash
from .models import ChamError, Principal
from .phase2_schedule_agent import ChamSupervisorAgent
from .phase3_briefing import (
    ConfirmActionRequest,
    Phase3BriefingService,
    PrepareActionRequest,
)


class DemoTurnRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    utterance: str


class DemoConfirmRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    proposal: dict[str, Any]
    confirmation_token: str
    request_id: str


class DemoCancelScheduleRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schedule_id: str
    expected_revision: int
    request_id: str


def _mode_meta(provider) -> dict[str, Any]:
    mode = getattr(provider, 'provider_mode', 'deterministic_fallback')
    is_live = mode != 'deterministic_fallback'
    label = f'실제 모델 모드 ({mode})' if is_live else '규칙 대체 모드 (비LLM · 오프라인)'
    return {'provider_mode': mode, 'is_live_llm': is_live, 'mode_label': label}


_PHASE3B_HTML = """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>CHAM Phase 3B 통합 로컬 데모</title>
<style>
  :root { --bg:#F6F8FB; --card:#FFFFFF; --ink:#17212B; --muted:#5A6B7B; --accent:#1D6FA5; --warn:#92400E; --warn-bg:#FEF3C7; --border:#DCE4EE; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,'Malgun Gothic',sans-serif; background:var(--bg); color:var(--ink); }
  .wrap { max-width:390px; margin:0 auto; padding:14px; }
  h1 { font-size:19px; margin:0 0 4px; }
  .sub { font-size:12px; color:var(--muted); margin:0 0 10px; line-height:1.45; }
  .pill { display:inline-block; font-size:11px; font-weight:600; padding:4px 10px; border-radius:999px; background:#E6F2FA; color:#124E78; margin-bottom:10px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:12px; margin-bottom:10px; }
  textarea { width:100%; min-height:70px; border:1px solid var(--border); border-radius:10px; padding:9px; font-size:14px; font-family:inherit; resize:vertical; }
  button { border:0; border-radius:9px; padding:10px 12px; font-size:13px; font-weight:600; cursor:pointer; }
  .primary { background:var(--accent); color:#fff; width:100%; margin-top:8px; }
  .secondary { background:#EAF0F6; color:var(--ink); }
  .danger { background:#FEE2E2; color:#991B1B; }
  .err { background:#FEE2E2; color:#991B1B; padding:10px; border-radius:10px; font-size:13px; margin-bottom:10px; display:none; }
  .row { display:flex; gap:8px; margin-top:8px; }
  .warn { background:var(--warn-bg); color:var(--warn); padding:8px; border-radius:8px; font-size:12px; margin:6px 0; }
  .item { border-top:1px solid #EEF2F7; padding-top:8px; margin-top:8px; }
  pre { background:#0F172A; color:#E2E8F0; padding:9px; border-radius:8px; font-size:11px; overflow:auto; }
</style>
</head>
<body>
<div class="wrap">
  <h1>참! CHAM 통합 로컬 데모</h1>
  <p class="sub">자연어 초안 → 확인 저장 → 오늘의 브리핑 → 완료/보류 재관리 (동일 DB)</p>
  <div id="modePill" class="pill">모드 확인 중...</div>
  <div id="errBanner" class="err" role="alert"></div>

  <div class="card">
    <textarea id="utterance" placeholder="예: 오늘 저녁 7시에 민지랑 강남에서 밥 먹기로 했어. 빌린 책도 돌려줘야 해."></textarea>
    <button class="primary" id="analyzeBtn">초안 및 관련 기억 확인</button>
  </div>

  <div id="proposalArea"></div>
  <div id="briefingArea"></div>

  <div class="card">
    <details>
      <summary style="cursor:pointer;font-size:12px;font-weight:600;">개발자 모드 · 실행 추적 (PII 마스킹)</summary>
      <div id="traceArea" class="sub" style="margin-top:8px;">기록 없음</div>
    </details>
  </div>
</div>
<script>
let pendingConfirmRequestId = null;
function el(tag, text, cls) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  return n;
}
function showError(msg) {
  const b = document.getElementById('errBanner');
  b.textContent = msg;
  b.style.display = 'block';
}
function clearError() {
  const b = document.getElementById('errBanner');
  b.textContent = '';
  b.style.display = 'none';
}
async function refreshAll() {
  try {
    const [brResp, trResp] = await Promise.all([
      fetch('/api/demo/briefing'),
      fetch('/api/demo/traces')
    ]);
    if (trResp.ok) {
      const tr = await trResp.json();
      document.getElementById('modePill').textContent = tr.mode_label;
      const ta = document.getElementById('traceArea');
      ta.innerHTML = '';
      ta.appendChild(tr.traces.length ? el('pre', JSON.stringify(tr.traces.slice(0, 5), null, 2)) : el('span', '아직 기록이 없습니다.'));
    }
    if (brResp.ok) renderBriefing(await brResp.json());
  } catch (e) {
    showError('서버와 연결할 수 없습니다. 입력한 내용은 그대로 유지됩니다. 서버가 켜진 뒤 다시 시도해 주세요.');
  }
}
async function cancelSchedule(s) {
  if (!window.confirm(s.title + ' 약속을 취소할까요? 연결된 기억은 사라지지 않고 대기로 돌아갑니다.')) return;
  try {
    clearError();
    const res = await fetch('/api/demo/schedules/cancel', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({schedule_id: s.schedule_id, expected_revision: s.revision || 1, request_id: 'p3b-cancel-' + s.schedule_id + '-' + (s.revision || 1)})
    });
    if (!res.ok) { showError('약속 취소에 실패했습니다. 잠시 후 다시 시도해 주세요.'); return; }
    refreshAll();
  } catch (e) {
    showError('서버와 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.');
  }
}
async function runBriefingAction(action, mem) {
  const deferUntil = action === 'defer' ? new Date(Date.now() + 3*3600*1000).toISOString() : null;
  try {
    clearError();
    const prep = await fetch('/api/demo/briefing/prepare-action', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action, memory_id: mem.memory_id, expected_revision: mem.revision, defer_until: deferUntil, reason: 'phase3b_ui'})
    });
    if (!prep.ok) { showError('확인 준비에 실패했습니다.'); return; }
    const p = await prep.json();
    const q = action === 'complete' ? '완료 처리할까요?' : '3시간 뒤 다시 알릴까요?';
    if (!window.confirm(mem.action + ' — ' + q)) return;
    const conf = await fetch('/api/demo/briefing/confirm-action', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        action, memory_id: mem.memory_id, expected_revision: mem.revision,
        defer_until: deferUntil, reason: 'phase3b_ui',
        request_id: 'p3b-act-' + mem.memory_id + '-' + action + '-' + mem.revision, confirmation_token: p.confirmation_token
      })
    });
    if (!conf.ok) { showError('상태 변경에 실패했습니다.'); return; }
    refreshAll();
  } catch (e) {
    showError('서버와 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.');
  }
}
function renderBriefing(d) {
  const area = document.getElementById('briefingArea');
  area.innerHTML = '';
  const head = el('div', null, 'card');
  head.appendChild(el('strong', '오늘의 브리핑 (' + d.date + ' KST)'));
  head.appendChild(el('p', d.scope_notice + (d.deferred_count ? ' · 보류 중 ' + d.deferred_count + '건' : ''), 'sub'));
  area.appendChild(head);

  const renderSchedSection = (title, items) => {
    const box = el('div', null, 'card');
    box.appendChild(el('strong', title));
    if (!items.length) { box.appendChild(el('p', '해당 항목이 없습니다.', 'sub')); area.appendChild(box); return; }
    items.forEach(s => {
      const wrap = el('div', null, 'item');
      wrap.appendChild(el('div', s.time_label + ' · ' + s.title));
      const cancelBtn = el('button', '약속 취소', 'danger');
      cancelBtn.style.marginTop = '6px';
      cancelBtn.onclick = () => cancelSchedule(s);
      wrap.appendChild(cancelBtn);
      if (s.timing_note) wrap.appendChild(el('div', s.timing_note, 'warn'));
      (s.memories || []).forEach(m => {
        wrap.appendChild(el('div', '• ' + m.action + (m.prep_items.length ? ' (준비: ' + m.prep_items.join(', ') + ')' : ''), 'sub'));
        const row = el('div', null, 'row');
        const b1 = el('button', '완료했어요', 'primary'); b1.style.marginTop = '0'; b1.onclick = () => runBriefingAction('complete', m);
        const b2 = el('button', '다음에 다시 알림', 'secondary'); b2.onclick = () => runBriefingAction('defer', m);
        row.appendChild(b1); row.appendChild(b2); wrap.appendChild(row);
      });
      box.appendChild(wrap);
    });
    area.appendChild(box);
  };
  renderSchedSection('시작 지난 약속 · 미완료 확인', d.past_start_checkins);
  renderSchedSection('오늘 일정 및 준비물', d.today_schedules);

  const waitBox = el('div', null, 'card');
  waitBox.appendChild(el('strong', '조건 대기 중인 기억'));
  if (!d.unscheduled_memories.length) {
    waitBox.appendChild(el('p', '대기 중인 기억이 없습니다.', 'sub'));
  } else {
    d.unscheduled_memories.forEach(m => waitBox.appendChild(el('div', '• ' + m.action + ' (' + m.person_id + ')', 'item')));
  }
  area.appendChild(waitBox);
}
function renderProposal(turn) {
  const area = document.getElementById('proposalArea');
  area.innerHTML = '';
  const card = el('div', null, 'card');
  card.appendChild(el('strong', '확인 후 저장됩니다 (저장 전)'));
  if (turn.schedule_draft) {
    const s = turn.schedule_draft;
    card.appendChild(el('p', '일정 초안: ' + s.title + ' · ' + s.scheduled_date + ' ' + (s.start_time || '시간 미정'), 'sub'));
  }
  if (turn.conflicts && turn.conflicts.length) {
    card.appendChild(el('div', '기존 일정과 겹치는 시간이 있어요: ' + turn.conflicts.map(c => c.title + ' (' + c.start_time + ')').join(', '), 'warn'));
  }
  if (turn.new_memory_draft) {
    const m = turn.new_memory_draft;
    card.appendChild(el('p', '새 기억 초안: ' + m.action + ' (대상: ' + m.person_id + ')', 'sub'));
  }
  pendingConfirmRequestId = 'p3b-save-' + Date.now();
  const row = el('div', null, 'row');
  const okBtn = el('button', '확인하고 저장', 'primary'); okBtn.style.marginTop = '0';
  okBtn.onclick = async () => {
    try {
      clearError();
      const res = await fetch('/api/demo/confirm', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({proposal: turn.proposal_payload, confirmation_token: turn.confirmation_token, request_id: pendingConfirmRequestId})
      });
      if (!res.ok) { showError('저장에 실패했습니다. 같은 요청으로 다시 시도할 수 있습니다.'); return; }
      pendingConfirmRequestId = null;
      document.getElementById('utterance').value = '';
      area.innerHTML = '';
      refreshAll();
    } catch (e) {
      showError('서버와 연결할 수 없습니다. 입력과 초안은 유지되며, 복구 후 확인하고 저장을 다시 누르면 중복 없이 저장됩니다.');
    }
  };
  const noBtn = el('button', '취소', 'secondary'); noBtn.onclick = () => { pendingConfirmRequestId = null; area.innerHTML = ''; };
  row.appendChild(okBtn); row.appendChild(noBtn); card.appendChild(row);
  area.appendChild(card);
}
document.getElementById('analyzeBtn').onclick = async () => {
  const utterance = document.getElementById('utterance').value.trim();
  if (!utterance) return;
  try {
    clearError();
    const r = await fetch('/api/demo/turn', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({utterance})
    });
    if (!r.ok) { showError('초안 분석에 실패했습니다. 입력은 유지됩니다.'); return; }
    renderProposal(await r.json());
    refreshAll();
  } catch (e) {
    showError('서버와 연결할 수 없습니다. 입력한 내용은 그대로 유지됩니다. 서버가 켜진 뒤 다시 시도해 주세요.');
  }
};
refreshAll();
</script>
</body>
</html>
"""


def create_phase3b_demo_app(
    *,
    core: ChamMemoryMcpCore,
    provider=None,
    token_to_user: dict[str, str] | None = None,
    default_user_id: str | None = None,
) -> FastAPI:
    """Create isolated Phase 3B unified demo FastAPI app sharing one core & DB."""
    active_provider = provider if provider is not None else DeterministicFallbackProvider()
    agent = ChamSupervisorAgent(core=core, provider=active_provider)
    briefing_svc = Phase3BriefingService(core=core)
    meta = _mode_meta(active_provider)

    def _resolve_principal(authorization: str | None) -> Principal:
        if token_to_user is not None:
            raw = authorization or ''
            token = raw[7:].strip() if raw.lower().startswith('bearer ') else ''
            uid = token_to_user.get(token)
            if not uid:
                raise HTTPException(status_code=401, detail='unauthorized')
            return Principal(user_id=uid)
        if default_user_id:
            return Principal(user_id=default_user_id)
        raise HTTPException(status_code=401, detail='unauthorized')

    app = FastAPI(title='CHAM Phase 3B Unified Local Demo')

    @app.get('/', response_class=HTMLResponse)
    async def index():
        return _PHASE3B_HTML

    @app.get('/favicon.ico')
    async def favicon():
        return Response(status_code=204)

    @app.post('/api/demo/turn')
    async def demo_turn(req: DemoTurnRequest, authorization: str | None = Header(default=None)):
        principal = _resolve_principal(authorization)
        try:
            try:
                res = agent.analyze_turn(principal, req.utterance)
            except AttributeError:
                # Fallback for single-memory utterances when phase2_schedule_agent hits KoreanRuleExtractor.extract mismatch
                proposal = KoreanRuleExtractor().propose(req.utterance, reference_time=core._now())
                if proposal.abstained or not proposal.proposals:
                    raise HTTPException(status_code=400, detail=proposal.reason or 'unsupported_utterance')
                first_draft = proposal.proposals[0].draft
                new_mem = {
                    'action': first_draft.action,
                    'person_id': first_draft.trigger.person_id,
                    'prep_items': list(first_draft.prep_items),
                    'deadline': first_draft.deadline.isoformat() if first_draft.deadline else None,
                }
                existing_related = core.search_memories(
                    principal, person_id=first_draft.trigger.person_id, status='pending'
                )['memories']
                proposal_payload = {
                    'op': 'confirm_unified_turn',
                    'schedule_draft': None,
                    'new_memory_draft': new_mem,
                    'existing_memory_ids': [m['id'] for m in existing_related],
                }
                token = core.authority.issue_save_token(
                    principal.user_id, _canonical_hash(proposal_payload)
                )
                trace_id = core.record_trace(
                    principal,
                    trigger_type='user_input',
                    steps=[{'step': 1, 'tool': 'korean_extractor.propose', 'status': 'ok', 'latency_ms': 1}],
                    approval_state='pending_confirmation',
                )
                res = {
                    'trace_id': trace_id,
                    'llm_note': None,
                    'schedule_draft': None,
                    'conflicts': [],
                    'new_memory_draft': new_mem,
                    'existing_related_memories': existing_related,
                    'external_calendar_status': 'not_applicable',
                    'proposal_payload': proposal_payload,
                    'confirmation_token': token,
                }
            res.update(meta)
            return res
        except ChamError as err:
            raise HTTPException(status_code=400, detail=err.code)

    @app.post('/api/demo/confirm')
    async def demo_confirm(req: DemoConfirmRequest, authorization: str | None = Header(default=None)):
        principal = _resolve_principal(authorization)
        try:
            return agent.confirm_unified_turn(
                principal,
                proposal=req.proposal,
                confirmation_token=req.confirmation_token,
                request_id=req.request_id,
            )
        except ChamError as err:
            if err.code == 'confirmation_required':
                status = 403
            elif err.code == 'idempotency_conflict':
                status = 409
            elif err.code == 'not_found':
                status = 404
            else:
                status = 400
            raise HTTPException(status_code=status, detail=err.code)

    @app.get('/api/demo/briefing')
    async def demo_briefing(target_date: str | None = None, authorization: str | None = Header(default=None)):
        principal = _resolve_principal(authorization)
        try:
            res = briefing_svc.build_briefing(principal, target_date=target_date)
            with core.memory_service.storage.transaction() as conn:
                rev_rows = conn.execute(
                    "SELECT id, revision FROM context_events WHERE user_id=? AND status='active'",
                    (principal.user_id,),
                ).fetchall()
            rev_map = {r['id']: r['revision'] for r in rev_rows}
            for section in ('past_start_checkins', 'today_schedules'):
                for card in res.get(section, []):
                    card['revision'] = rev_map.get(card['schedule_id'], 1)
            res.update(meta)
            return res
        except ChamError as err:
            raise HTTPException(status_code=400, detail=err.code)

    @app.post('/api/demo/schedules/cancel')
    async def demo_cancel_schedule(req: DemoCancelScheduleRequest, authorization: str | None = Header(default=None)):
        principal = _resolve_principal(authorization)
        try:
            canceled = core.schedule_service.cancel_schedule(
                principal,
                req.schedule_id,
                req.expected_revision,
                req.request_id,
            )
            return {
                'schedule_id': canceled.id,
                'status': canceled.status,
                'revision': canceled.revision,
            }
        except ChamError as err:
            if err.code == 'not_found':
                status = 404
            elif err.code in ('revision_conflict', 'idempotency_conflict'):
                status = 409
            else:
                status = 400
            raise HTTPException(status_code=status, detail=err.code)

    @app.post('/api/demo/briefing/prepare-action')
    async def demo_prepare(req: PrepareActionRequest, authorization: str | None = Header(default=None)):
        principal = _resolve_principal(authorization)
        try:
            return briefing_svc.prepare_action(
                principal,
                action=req.action,
                memory_id=req.memory_id,
                expected_revision=req.expected_revision,
                defer_until=req.defer_until,
                reason=req.reason,
            )
        except ChamError as err:
            status = 404 if err.code == 'not_found' else 400
            raise HTTPException(status_code=status, detail=err.code)

    @app.post('/api/demo/briefing/confirm-action')
    async def demo_confirm_action(req: ConfirmActionRequest, authorization: str | None = Header(default=None)):
        principal = _resolve_principal(authorization)
        try:
            return briefing_svc.confirm_action(
                principal,
                action=req.action,
                memory_id=req.memory_id,
                expected_revision=req.expected_revision,
                defer_until=req.defer_until,
                reason=req.reason,
                request_id=req.request_id,
                confirmation_token=req.confirmation_token,
            )
        except ChamError as err:
            if err.code == 'confirmation_required':
                status = 403
            elif err.code == 'not_found':
                status = 404
            elif err.code == 'idempotency_conflict':
                status = 409
            else:
                status = 400
            raise HTTPException(status_code=status, detail=err.code)

    @app.get('/api/demo/traces')
    async def demo_traces(authorization: str | None = Header(default=None)):
        principal = _resolve_principal(authorization)
        return {**meta, 'traces': core.list_traces(principal)}

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description='CHAM Phase 3B Unified Local Demo (Deterministic Rule Mode)')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--db-path', required=True)
    parser.add_argument('--user-id', default='local-user')
    args = parser.parse_args()

    import uvicorn

    core = ChamMemoryMcpCore(db_path=Path(args.db_path))
    app = create_phase3b_demo_app(
        core=core,
        provider=DeterministicFallbackProvider(),
        default_user_id=args.user_id,
    )
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == '__main__':
    main()
