"""Phase 2B local-only mobile-first web MVP server backed by ChamLocalApp + SQLite.

Run locally:
  $env:PYTHONPATH = 'src'
  python -m cham.web_mvp --port 8765 --db-path data/demo_web.sqlite3

Security boundaries:
- Strictly binds to 127.0.0.1 only (rejects non-loopback hosts).
- Uses a dedicated demo SQLite file separated from personal data.
- Reuses ChamLocalApp + MemoryService without duplicating state in memory.
- Enforces mutual exclusion between `now_items` and `waiting_items` and deduplicates
  per `memory_id` even when multiple active sample meetings match.
"""

from __future__ import annotations

import copy
import argparse
import json
import sys
from datetime import datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from pydantic import ValidationError

from .local_reminder import compute_reminder_candidates
from .grounding import ProposedMemory
from .korean_extractor import KST
from .models import ChamError, ContextEvent, Principal
from .service import MemoryService
from .schedule_service import ScheduleService
from .web_ui import MOBILE_HTML
from .workflow import LOCAL_EVENT_NOTICE, ChamLocalApp

DEFAULT_WEB_USER_ID = 'local-web-demo-user'
_KO_WEEKDAYS = ('월', '화', '수', '목', '금', '토', '일')


def _fmt_kst_date_korean(dt: datetime) -> str:
    kst = dt.astimezone(KST)
    wd = _KO_WEEKDAYS[kst.weekday()]
    return f'{kst.year}년 {kst.month}월 {kst.day}일 ({wd})'


def _fmt_kst(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    kst = dt.astimezone(KST)
    date_part = _fmt_kst_date_korean(kst)
    ampm = '오전' if kst.hour < 12 else '오후'
    hour12 = kst.hour % 12 or 12
    return f'{date_part} {ampm} {hour12}시 {kst.minute:02d}분'


def _build_proposal_web_payload(proposal: ProposedMemory) -> dict[str, Any]:
    data = proposal.model_dump(mode='json')
    deadline_dt = proposal.draft.deadline

    if deadline_dt is None:
        deadline_info = {
            'mode': 'none',
            'date_hint_korean': None,
            'display_label': '기한: 미정 (원문에 날짜 없음)',
            'save_notice': '원문에 없는 날짜·시간은 자동으로 정하지 않습니다. 필요하면 아래에서 직접 선택할 수 있습니다.',
            'input_value': '',
            'will_save_deadline': False,
        }
    elif not proposal.has_explicit_time:
        date_hint = _fmt_kst_date_korean(deadline_dt)
        deadline_info = {
            'mode': 'date_only',
            'date_hint_korean': date_hint,
            'display_label': f'날짜 힌트: {date_hint} · 시간 미정',
            'save_notice': '시간을 직접 선택하지 않으면 임의 시각을 넣지 않고 기한 미정으로 저장합니다.',
            'input_value': '',
            'will_save_deadline': False,
        }
    else:
        kst_dt = deadline_dt.astimezone(KST)
        korean_dt = _fmt_kst(kst_dt)
        deadline_info = {
            'mode': 'datetime',
            'date_hint_korean': _fmt_kst_date_korean(kst_dt),
            'display_label': f'기한 후보: {korean_dt}',
            'save_notice': '아래에서 일시를 수정하거나 [기한 지우기]로 기한 미정으로 바꿀 수 있습니다.',
            'input_value': kst_dt.strftime('%Y-%m-%dT%H:%M'),
            'will_save_deadline': True,
        }

    field_labels = {
        'person': '사람 조건',
        'action': '할 일',
        'prep_item': '준비물',
        'correction': '날짜 정정',
        'deadline': '기한 후보',
    }
    display_evidence: list[str] = []
    for ev in proposal.evidence:
        if ev.field == 'deadline' and deadline_dt is not None:
            if not proposal.has_explicit_time:
                val_txt = f"{_fmt_kst_date_korean(deadline_dt)} (시간 미정)"
                label = '날짜 힌트'
            else:
                val_txt = _fmt_kst(deadline_dt) or ev.value
                label = '기한 후보'
        else:
            label = field_labels.get(ev.field, ev.field)
            val_txt = ev.value
        display_evidence.append(
            f"{label}: {val_txt} ← '{ev.span.text}' [{ev.span.start}:{ev.span.end}]"
        )

    data['deadline_info'] = deadline_info
    data['display_evidence'] = display_evidence
    return data


def _load_user_contexts(service: MemoryService, user_id: str) -> list[ContextEvent]:
    with service.storage.transaction(write=False) as conn:
        rows = conn.execute(
            'SELECT * FROM context_events WHERE user_id=? ORDER BY observed_at, id',
            (user_id,),
        ).fetchall()
    result: list[ContextEvent] = []
    for row in rows:
        data = dict(row)
        data['people'] = json.loads(data.pop('people_json'))
        result.append(ContextEvent.model_validate_json(json.dumps(data)))
    return result


class WebMvpController:
    """Connects HTTP JSON endpoints to ChamLocalApp + MemoryService."""

    def __init__(
        self,
        db_path: Path,
        *,
        user_id: str = DEFAULT_WEB_USER_ID,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.principal = Principal(user_id=user_id)
        self.service = MemoryService(
            self.db_path,
            clock=clock if clock is not None else (lambda: datetime.now(KST)),
        )
        self.app = ChamLocalApp(self.service)
        self.schedules = ScheduleService(self.service)

    def get_home_state(self) -> dict[str, Any]:
        # A request-local engine facade freezes business time without mutating the shared controller.
        now_utc = self.service._now()
        service = copy.copy(self.service)
        service.clock = lambda: now_utc
        app = ChamLocalApp(service)
        schedules = ScheduleService(service)
        pending = service.list_memories(self.principal, status='pending')
        contexts = _load_user_contexts(service, self.principal.user_id)
        active_contexts = [c for c in contexts if c.status == 'active']
        canceled_contexts = [c for c in contexts if c.status == 'canceled']

        canceled_people: set[str] = set()
        for ctx in canceled_contexts:
            canceled_people.update(ctx.people)

        # Evaluate real engine matching across all active sample meetings, grouped by memory_id
        matched_by_memory: dict[str, list[dict[str, Any]]] = {}
        matched_counts_by_ctx: dict[str, int] = {}
        matched_ids_by_ctx: dict[str, set[str]] = {}
        for ctx in active_contexts:
            outcome = app.inspect_local_meeting(self.principal, ctx)
            matched_counts_by_ctx[ctx.id] = len(outcome.opportunities)
            matched_ids_by_ctx[ctx.id] = {opp.memory_id for opp in outcome.opportunities}
            for opp in outcome.opportunities:
                matched_by_memory.setdefault(opp.memory_id, []).append(
                    {
                        'context_id': ctx.id,
                        'context_revision': ctx.revision,
                        'source': ctx.source,
                        'title': ctx.title,
                        'people': list(ctx.people),
                        'starts_at_kst': _fmt_kst(ctx.starts_at),
                        'why_now': list(opp.why_now),
                    }
                )

        now_items: list[dict[str, Any]] = []
        waiting_items: list[dict[str, Any]] = []

        # Strict mutual exclusion & deduplication: each pending memory_id appears at most ONCE
        for mem in pending:
            matches = matched_by_memory.get(mem.id)
            if matches:
                now_items.append(
                    {
                        'memory_id': mem.id,
                        'memory_revision': mem.revision,
                        'action': mem.action,
                        'person_id': mem.trigger.person_id,
                        'prep_items': list(mem.prep_items),
                        'deadline_kst': _fmt_kst(mem.deadline),
                        'reconnected': mem.trigger.person_id in canceled_people,
                        'matched_contexts': matches,
                    }
                )
            else:
                waiting_items.append(
                    {
                        'memory_id': mem.id,
                        'memory_revision': mem.revision,
                        'action': mem.action,
                        'person_id': mem.trigger.person_id,
                        'prep_items': list(mem.prep_items),
                        'deadline_kst': _fmt_kst(mem.deadline),
                        'had_canceled_meeting': mem.trigger.person_id in canceled_people,
                    }
                )

        active_meetings = [
            {
                'context_id': ctx.id,
                'context_revision': ctx.revision,
                'people': list(ctx.people),
                'starts_at_kst': _fmt_kst(ctx.starts_at),
                'matched_count': matched_counts_by_ctx.get(ctx.id, 0),
            }
            for ctx in active_contexts if ctx.source == 'sample'
        ]

        today = service._now().astimezone(KST).date()
        schedule_views = []
        groups = {'today': [], 'upcoming': [], 'past': []}
        for ctx in schedules.list_schedules(self.principal):
            if ctx.status != 'active':
                continue
            linked = [{'memory_id': m.id, 'memory_revision': m.revision, 'action': m.action,
                       'prep_items': list(m.prep_items)} for m in pending if m.id in matched_ids_by_ctx.get(ctx.id,set())]
            view = {**ctx.model_dump(mode='json'),
                    'start_time': ctx.starts_at.astimezone(KST).strftime('%H:%M') if ctx.starts_at else None,
                    'starts_at_kst': _fmt_kst(ctx.starts_at), 'linked_memories': linked}
            schedule_views.append(view)
            group = 'today' if ctx.scheduled_date == today else 'upcoming' if ctx.scheduled_date > today else 'past'
            groups[group].append(view)
        people = sorted({m.trigger.person_id for m in pending} | {p for ctx in contexts for p in ctx.people})
        notices = [n.model_dump(mode='json') for n in schedules.list_notices(self.principal)]

        # Read-only projection: at most 1 pre-meeting reminder card (30m before .. just before start).
        # Never writes to DB, schedules, or memories; strictly scoped to `self.principal` and single server clock.
        reminder_plan = compute_reminder_candidates(
            self.principal,
            [c for c in contexts if c.starts_at is not None and now_utc < c.starts_at],
            now=now_utc,
            memories=pending,
            lead_minutes=30,
            grace_minutes=0,
            require_linked_memory=True,
        )
        briefing_reminder: dict[str, Any] | None = None
        if reminder_plan.candidates:
            top = reminder_plan.candidates[0]
            minutes_until = max(1, int((top.starts_at - now_utc).total_seconds() // 60))
            briefing_reminder = {
                'context_id': top.context_id,
                'context_revision': top.context_revision,
                'reminder_generation': top.reminder_generation,
                'title': top.title,
                'people': list(top.people),
                'starts_at': top.starts_at.isoformat(),
                'evaluated_at': now_utc.isoformat(),
                'starts_at_kst': _fmt_kst(top.starts_at),
                'start_time': top.starts_at.astimezone(KST).strftime('%H:%M'),
                'minutes_until_start': minutes_until,
                'dedupe_key': top.dedupe_key,
                'channel_notice': '홈 브리핑 카드 · 푸시 아님',
                'linked_memories': [m.model_dump(mode='json') for m in top.linked_memories],
            }

        return {
            'briefing_reminder': briefing_reminder,
            'notice': LOCAL_EVENT_NOTICE,
            'now_items': now_items,
            'waiting_items': waiting_items,
            'active_meetings': active_meetings,
            'today': today.isoformat(),
            'schedules': schedule_views,
            'schedule_groups': groups,
            'people_options': people,
            'show_schedule_example': not schedule_views,
            'inapp_notices': notices,
            'counts': {
                'now': len(now_items),
                'waiting': len(waiting_items),
                'active_meetings': len(active_meetings),
                'canceled_meetings': len(canceled_contexts),
            },
        }

    def create_schedule(self, payload):
        event = self.schedules.create_schedule(self.principal,payload.get('schedule',{}),payload.get('request_id'))
        return {'schedule':event.model_dump(mode='json')}

    def update_schedule(self, payload):
        event = self.schedules.update_schedule(self.principal,payload.get('context_id'),payload.get('schedule',{}),
                                               payload.get('expected_revision'),payload.get('request_id'))
        return {'schedule':event.model_dump(mode='json')}

    def cancel_schedule(self, payload):
        event = self.schedules.cancel_schedule(self.principal,payload.get('context_id'),
                                               payload.get('expected_revision'),payload.get('request_id'))
        return {'schedule':event.model_dump(mode='json')}

    def refresh_notices(self, payload):
        self.schedules.refresh_notices(self.principal)
        return {'refreshed':True}

    def acknowledge_notice(self, payload):
        notice = self.schedules.acknowledge_notice(self.principal,payload.get('notice_id'),payload.get('request_id'))
        return {'notice':notice.model_dump(mode='json')}

    def propose(self, payload: dict[str, Any]) -> dict[str, Any]:
        utterance = str(payload.get('utterance', ''))
        proposal = self.app.propose_from_text(utterance)
        result = proposal.model_dump(mode='json')
        result['proposals'] = [_build_proposal_web_payload(p) for p in proposal.proposals]
        return result

    def confirm_memory(self, payload: dict[str, Any]) -> dict[str, Any]:
        raw_prop = payload.get('proposal')
        if not isinstance(raw_prop, dict):
            raise ChamError('validation_error')
        cleaned_prop = {
            k: v for k, v in raw_prop.items() if k not in {'deadline_info', 'display_evidence'}
        }
        proposal = ProposedMemory.model_validate_json(json.dumps(cleaned_prop, ensure_ascii=False))
        approved = bool(payload.get('approved', False))
        request_id = str(payload.get('request_id') or f'web-save-{uuid4()}')
        edited_action = payload.get('edited_action')
        edited_person_id = payload.get('edited_person_id')
        edited_prep_items = payload.get('edited_prep_items')
        clear_deadline = bool(payload.get('clear_deadline', False))

        raw_edited_deadline = payload.get('edited_deadline')
        edited_deadline: datetime | None = None
        if not clear_deadline and raw_edited_deadline:
            parsed = datetime.fromisoformat(str(raw_edited_deadline))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=KST)
            edited_deadline = parsed
        elif not clear_deadline and not proposal.has_explicit_time:
            # Never silently persist an arbitrary clock time when only a date was spoken.
            clear_deadline = True

        outcome = self.app.confirm_and_save(
            self.principal,
            proposal,
            approved=approved,
            request_id=request_id,
            edited_action=edited_action,
            edited_person_id=edited_person_id,
            edited_prep_items=edited_prep_items,
            edited_deadline=edited_deadline,
            clear_deadline=clear_deadline,
        )
        return outcome.model_dump(mode='json')

    def add_sample_meeting(self, payload: dict[str, Any]) -> dict[str, Any]:
        person = str(payload.get('person', '')).strip()
        if not person:
            raise ChamError('validation_error')
        raw_start = payload.get('starts_at')
        starts_at: datetime | None = None
        ends_at: datetime | None = None
        if raw_start:
            parsed = datetime.fromisoformat(str(raw_start))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=KST)
            starts_at = parsed
            ends_at = parsed + timedelta(hours=1)
        request_id = str(payload.get('request_id') or f'web-meet-{uuid4()}')
        outcome = self.app.record_local_meeting(
            self.principal,
            people=[person],
            starts_at=starts_at,
            ends_at=ends_at,
            request_id=request_id,
        )
        return outcome.model_dump(mode='json')

    def cancel_sample_meeting(self, payload: dict[str, Any]) -> dict[str, Any]:
        context_id = str(payload.get('context_id', ''))
        samples = {c.id for c in _load_user_contexts(self.service,self.principal.user_id) if c.source=='sample'}
        if context_id not in samples:
            raise ChamError('not_found')
        expected_revision = int(payload.get('expected_revision', 0))
        request_id = str(payload.get('request_id') or f'web-cancel-{uuid4()}')
        ctx = self.app.cancel_local_meeting(
            self.principal,
            context_id,
            expected_revision,
            request_id,
        )
        return {'context': ctx.model_dump(mode='json')}

    def complete_memory(self, payload: dict[str, Any]) -> dict[str, Any]:
        memory_id = str(payload.get('memory_id', ''))
        expected_revision = int(payload.get('expected_revision', 0))
        request_id = str(payload.get('request_id') or f'web-done-{uuid4()}')
        mem = self.app.complete_memory(
            self.principal,
            memory_id,
            expected_revision,
            request_id,
        )
        return {'memory': mem.model_dump(mode='json')}


def create_web_server(
    db_path: Path,
    *,
    host: str = '127.0.0.1',
    port: int = 8765,
    clock: Callable[[], datetime] | None = None,
) -> ThreadingHTTPServer:
    if host != '127.0.0.1':
        raise ValueError('CHAM Phase 2B 로컬 웹 서버는 127.0.0.1 로만 바인딩할 수 있습니다.')

    controller = WebMvpController(db_path=db_path, clock=clock)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep local console/test output clean

        def _send_bytes(self, status: int, content_type: str, data: bytes) -> None:
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, status: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self._send_bytes(status, 'application/json; charset=utf-8', raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0:
                return {}
            if length > 200_000:
                raise ChamError('validation_error')
            raw = self.rfile.read(length)
            data = json.loads(raw.decode('utf-8'))
            if not isinstance(data, dict):
                raise ChamError('validation_error')
            return data

        def do_GET(self) -> None:  # noqa: N802
            if self.path == '/assets/cham-sparrow-96.png':
                try:
                    data = Path(__file__).with_name('assets').joinpath('cham-sparrow-96.png').read_bytes()
                except OSError:
                    self._send_json(HTTPStatus.NOT_FOUND, {'error': 'not_found'})
                    return
                self._send_bytes(HTTPStatus.OK, 'image/png', data)
                return
            if self.path == '/' or self.path.startswith('/?'):
                self._send_bytes(HTTPStatus.OK, 'text/html; charset=utf-8', MOBILE_HTML.encode('utf-8'))
                return
            if self.path == '/api/state':
                try:
                    self._send_json(HTTPStatus.OK, controller.get_home_state())
                except ChamError as err:
                    self._send_json(HTTPStatus.BAD_REQUEST, {'error': err.code})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {'error': 'not_found'})

        def do_POST(self) -> None:  # noqa: N802
            routes = {
                '/api/propose': controller.propose,
                '/api/memories/confirm': controller.confirm_memory,
                '/api/meetings': controller.add_sample_meeting,
                '/api/meetings/cancel': controller.cancel_sample_meeting,
                '/api/memories/complete': controller.complete_memory,
                '/api/schedules': controller.create_schedule,
                '/api/schedules/update': controller.update_schedule,
                '/api/schedules/cancel': controller.cancel_schedule,
                '/api/notices/refresh': controller.refresh_notices,
                '/api/notices/ack': controller.acknowledge_notice,
            }
            handler_fn = routes.get(self.path)
            if handler_fn is None:
                self._send_json(HTTPStatus.NOT_FOUND, {'error': 'not_found'})
                return
            try:
                payload = self._read_json()
                result = handler_fn(payload)
                self._send_json(HTTPStatus.OK, result)
            except (ChamError, ValidationError, ValueError, json.JSONDecodeError) as err:
                code = err.code if isinstance(err, ChamError) else 'validation_error'
                status = (HTTPStatus.CONFLICT if code in {'revision_conflict','idempotency_conflict'} else
                          HTTPStatus.SERVICE_UNAVAILABLE if code in {'storage_busy','storage_error'} else HTTPStatus.BAD_REQUEST)
                self._send_json(status, {'error': code, 'message': f'처리 실패 ({code})'})

    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='CHAM Phase 2B 로컬 모바일 웹 MVP (127.0.0.1 전용)')
    parser.add_argument('--port', type=int, default=8765, help='바인딩 포트 (기본: 8765)')
    parser.add_argument('--db-path', type=Path, default=None, help='일정 전용 SQLite 경로 (기본: data/cham_local_schedule.sqlite3)')
    args = parser.parse_args(argv)

    db_path = args.db_path or Path(__file__).resolve().parents[2] / 'data' / 'cham_local_schedule.sqlite3'

    server = create_web_server(db_path=db_path, host='127.0.0.1', port=args.port)
    actual_port = server.server_address[1]
    print(f'CHAM 로컬 모바일 웹 MVP 실행 중: http://127.0.0.1:{actual_port}')
    print(f'로컬 일정 DB: {db_path}')
    print('종료하려면 Ctrl+C를 누르세요.')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\n서버를 종료합니다.')
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
