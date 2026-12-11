"""Phase 3 first vertical slice: Local KST Daily Briefing & Unfinished Memory Re-management.

Reuses `ChamMemoryMcpCore` (`get_daily_briefing`, `get_pending_memories`,
`complete_memory`, `defer_memory`) without duplicating domain/storage logic or
modifying existing product UI/DB/Phase 2 modules.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Literal
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict

from .memory_mcp_core import ChamMemoryMcpCore, _canonical_hash
from .models import ChamError, Principal

KST = ZoneInfo('Asia/Seoul')
PAST_START_TIMING_NOTE = '시작 시각이 지났지만 종료 여부는 자동 판단하지 않습니다. 직접 확인해 주세요.'


class PrepareActionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    action: Literal['complete', 'defer']
    memory_id: str
    expected_revision: int
    defer_until: str | None = None
    reason: str = 'user_briefing_action'


class ConfirmActionRequest(PrepareActionRequest):
    request_id: str
    confirmation_token: str


def _format_kst_time(iso_str: str | None) -> str:
    if not iso_str:
        return '시간 미정'
    dt = datetime.fromisoformat(iso_str)
    return dt.astimezone(KST).strftime('%H:%M')


class Phase3BriefingService:
    """Pull-based local KST briefing and explicit-confirmation memory re-management."""

    def __init__(self, *, core: ChamMemoryMcpCore) -> None:
        self.core = core

    def build_briefing(
        self,
        principal: Principal,
        *,
        target_date: str | None = None,
    ) -> dict[str, Any]:
        now_utc = self.core._now()
        raw = self.core.get_daily_briefing(principal, target_date=target_date)

        # Active (non-deferred) pending memories vs all pending memories
        all_pending = self.core.get_pending_memories(principal, include_deferred=True)['memories']
        active_pending = self.core.get_pending_memories(principal, include_deferred=False)['memories']
        active_by_id = {m['id']: m for m in active_pending}
        deferred_count = max(0, len(all_pending) - len(active_pending))

        past_start_checkins: list[dict[str, Any]] = []
        today_schedules: list[dict[str, Any]] = []
        seen_schedule_ids: set[str] = set()
        seen_memory_ids: set[str] = set()

        for sched in raw['schedule_items']:
            sched_id = sched['schedule_id']
            if sched_id in seen_schedule_ids:
                continue
            seen_schedule_ids.add(sched_id)

            starts_at_iso = sched.get('starts_at')
            starts_at_dt = datetime.fromisoformat(starts_at_iso) if starts_at_iso else None
            is_past_start = starts_at_dt is not None and starts_at_dt <= now_utc

            # Keep only active, non-deferred, not-yet-displayed memories
            deduped_memories: list[dict[str, Any]] = []
            for m in sched.get('matched_memories', []):
                mid = m['memory_id']
                if mid not in active_by_id or mid in seen_memory_ids:
                    continue
                seen_memory_ids.add(mid)
                full_mem = active_by_id[mid]
                deduped_memories.append(
                    {
                        'memory_id': mid,
                        'revision': full_mem['revision'],
                        'action': full_mem['action'],
                        'person_id': full_mem['trigger']['person_id'],
                        'prep_items': full_mem['prep_items'],
                        'evidence': m.get('evidence', []),
                    }
                )

            card = {
                'schedule_id': sched_id,
                'title': sched['title'],
                'scheduled_date': sched['scheduled_date'],
                'starts_at': starts_at_iso,
                'time_label': _format_kst_time(starts_at_iso),
                'people': sched.get('people', []),
                'memories': deduped_memories,
            }

            if is_past_start and deduped_memories:
                card['timing_note'] = PAST_START_TIMING_NOTE
                past_start_checkins.append(card)
            else:
                today_schedules.append(card)

        due_memories: list[dict[str, Any]] = []
        for dm in raw.get('due_memories', []):
            mid = dm['id']
            if mid not in active_by_id or mid in seen_memory_ids:
                continue
            seen_memory_ids.add(mid)
            due_memories.append(
                {
                    'memory_id': mid,
                    'revision': dm['revision'],
                    'action': dm['action'],
                    'person_id': dm['trigger']['person_id'],
                    'prep_items': dm['prep_items'],
                    'deadline': dm.get('deadline'),
                }
            )

        unscheduled_memories: list[dict[str, Any]] = []
        for um in raw.get('unscheduled_highlights', []):
            mid = um['memory_id']
            if mid not in active_by_id or mid in seen_memory_ids:
                continue
            seen_memory_ids.add(mid)
            full_mem = active_by_id[mid]
            unscheduled_memories.append(
                {
                    'memory_id': mid,
                    'revision': full_mem['revision'],
                    'action': full_mem['action'],
                    'person_id': full_mem['trigger']['person_id'],
                    'prep_items': full_mem['prep_items'],
                }
            )

        return {
            'date': raw['date'],
            'timezone': 'Asia/Seoul',
            'mode': 'local_pull_briefing',
            'scope_notice': '사용자가 직접 열어보는 로컬 브리핑입니다. 자동 푸시·외부 날씨·외부 캘린더는 포함되지 않습니다.',
            'past_start_checkins': past_start_checkins,
            'today_schedules': today_schedules,
            'due_memories': due_memories,
            'unscheduled_memories': unscheduled_memories,
            'deferred_count': deferred_count,
        }

    def prepare_action(
        self,
        principal: Principal,
        *,
        action: Literal['complete', 'defer'],
        memory_id: str,
        expected_revision: int,
        defer_until: str | None = None,
        reason: str = 'user_briefing_action',
    ) -> dict[str, Any]:
        """Prepare explicit confirmation token without mutating any state."""
        got = self.core.get_memory(principal, memory_id=memory_id)
        mem = got['memory']
        if mem['revision'] != expected_revision:
            raise ChamError('revision_conflict')
        if mem['status'] != 'pending':
            raise ChamError('invalid_transition')

        if action == 'complete':
            token = self.core.authority.issue_completion_token(
                principal.user_id,
                memory_id,
                expected_revision,
            )
        elif action == 'defer':
            payload = self.core.canonical_defer_payload(
                memory_id=memory_id,
                expected_revision=expected_revision,
                defer_until=defer_until,
                reason=reason,
            )
            token = self.core.authority.issue_save_token(
                principal.user_id,
                _canonical_hash(payload),
            )
        else:
            raise ChamError('validation_error')

        return {
            'action': action,
            'memory_id': memory_id,
            'expected_revision': expected_revision,
            'memory_action_text': mem['action'],
            'defer_until': defer_until,
            'reason': reason,
            'confirmation_token': token,
        }

    def confirm_action(
        self,
        principal: Principal,
        *,
        action: Literal['complete', 'defer'],
        memory_id: str,
        expected_revision: int,
        defer_until: str | None = None,
        reason: str = 'user_briefing_action',
        request_id: str,
        confirmation_token: str,
    ) -> dict[str, Any]:
        """Apply complete or defer ONLY with a valid host-issued confirmation token."""
        if action == 'complete':
            return self.core.complete_memory(
                principal,
                memory_id=memory_id,
                expected_revision=expected_revision,
                reason=reason,
                request_id=request_id,
                confirmation_token=confirmation_token,
            )
        if action == 'defer':
            return self.core.defer_memory(
                principal,
                memory_id=memory_id,
                expected_revision=expected_revision,
                defer_until=defer_until,
                reason=reason,
                request_id=request_id,
                confirmation_token=confirmation_token,
            )
        raise ChamError('validation_error')


_BRIEFING_HTML = """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>CHAM 오늘의 브리핑 (Phase 3 로컬)</title>
<style>
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,'Malgun Gothic',sans-serif; background:#F6F8FB; color:#17212B; }
  .wrap { max-width:440px; margin:0 auto; padding:16px; }
  h1 { font-size:20px; margin:0 0 4px; }
  .sub { font-size:12px; color:#5A6B7B; margin:0 0 14px; }
  .card { background:#fff; border:1px solid #DCE4EE; border-radius:12px; padding:12px; margin-bottom:10px; }
  .note { font-size:12px; color:#92400E; background:#FEF3C7; padding:8px; border-radius:8px; margin:6px 0; }
  .row { display:flex; gap:8px; margin-top:8px; }
  button { border:0; border-radius:8px; padding:8px 12px; font-size:13px; font-weight:600; cursor:pointer; }
  .ok { background:#1D6FA5; color:#fff; }
  .defer { background:#EAF0F6; color:#17212B; }
</style>
</head>
<body>
<div class="wrap">
  <h1>오늘의 브리핑</h1>
  <p class="sub" id="meta">로컬 브리핑을 불러오는 중...</p>
  <div id="root"></div>
</div>
<script>
function el(tag, text, cls) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  return n;
}
async function runAction(action, mem) {
  const deferUntil = action === 'defer' ? new Date(Date.now() + 3*3600*1000).toISOString() : null;
  const prep = await fetch('/api/briefing/prepare-action', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({action, memory_id: mem.memory_id, expected_revision: mem.revision, defer_until: deferUntil, reason: 'local_briefing_ui'})
  });
  if (!prep.ok) return;
  const p = await prep.json();
  const label = action === 'complete' ? '완료 처리할까요?' : '3시간 뒤 다시 알릴까요?';
  if (!window.confirm(mem.action + ' — ' + label)) return;
  await fetch('/api/briefing/confirm-action', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      action, memory_id: mem.memory_id, expected_revision: mem.revision,
      defer_until: deferUntil, reason: 'local_briefing_ui',
      request_id: 'br-' + Date.now(), confirmation_token: p.confirmation_token
    })
  });
  loadBriefing();
}
async function loadBriefing() {
  const r = await fetch('/api/briefing');
  const d = await r.json();
  document.getElementById('meta').textContent = d.date + ' (' + d.timezone + ') · ' + d.scope_notice;
  const root = document.getElementById('root');
  root.innerHTML = '';
  const renderSection = (title, items, isSchedule) => {
    const box = el('div', null, 'card');
    box.appendChild(el('strong', title));
    if (!items.length) { box.appendChild(el('p', '해당 항목이 없습니다.', 'sub')); root.appendChild(box); return; }
    items.forEach(item => {
      if (isSchedule) {
        box.appendChild(el('p', item.time_label + ' · ' + item.title));
        if (item.timing_note) box.appendChild(el('div', item.timing_note, 'note'));
        (item.memories || []).forEach(m => {
          box.appendChild(el('div', '• ' + m.action + (m.prep_items.length ? ' (준비: ' + m.prep_items.join(', ') + ')' : '')));
          const row = el('div', null, 'row');
          const b1 = el('button', '완료했어요', 'ok'); b1.onclick = () => runAction('complete', m);
          const b2 = el('button', '다음에 다시 알림', 'defer'); b2.onclick = () => runAction('defer', m);
          row.appendChild(b1); row.appendChild(b2); box.appendChild(row);
        });
      } else {
        box.appendChild(el('div', '• ' + item.action + ' (' + item.person_id + ')'));
      }
    });
    root.appendChild(box);
  };
  renderSection('시작 지난 약속 · 미완료 확인', d.past_start_checkins, true);
  renderSection('오늘 일정 및 준비물', d.today_schedules, true);
  renderSection('조건 대기 중인 기억', d.unscheduled_memories, false);
}
loadBriefing();
</script>
</body>
</html>
"""


def create_phase3_briefing_app(
    *,
    core: ChamMemoryMcpCore,
    user_id: str = 'local-user',
) -> FastAPI:
    svc = Phase3BriefingService(core=core)
    principal = Principal(user_id=user_id)
    app = FastAPI(title='CHAM Phase 3 Local Briefing')

    @app.get('/', response_class=HTMLResponse)
    async def index():
        return _BRIEFING_HTML

    @app.get('/api/briefing')
    async def get_briefing(target_date: str | None = None):
        try:
            return svc.build_briefing(principal, target_date=target_date)
        except ChamError as err:
            raise HTTPException(status_code=400, detail=err.code)

    @app.post('/api/briefing/prepare-action')
    async def prepare_action(req: PrepareActionRequest):
        try:
            return svc.prepare_action(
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

    @app.post('/api/briefing/confirm-action')
    async def confirm_action(req: ConfirmActionRequest):
        try:
            return svc.confirm_action(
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
            else:
                status = 400
            raise HTTPException(status_code=status, detail=err.code)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description='CHAM Phase 3 Local Briefing Demo Server')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--db-path', required=True)
    parser.add_argument('--user-id', default='local-user')
    args = parser.parse_args()

    import uvicorn

    core = ChamMemoryMcpCore(db_path=Path(args.db_path))
    app = create_phase3_briefing_app(core=core, user_id=args.user_id)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == '__main__':
    main()
