"""Phase 2: Scenario B Supervisor Agent, Deterministic Conflict Detection, and External Calendar MCP Client."""

from __future__ import annotations

import json
import re
import subprocess
import time as pytime
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .agent_decider import AgentDecision, ModelDecisionProvider
from .korean_extractor import KoreanRuleExtractor
from .memory_mcp_core import ChamMemoryMcpCore, _canonical_hash
from .models import ChamError, Principal, ScheduleInput
from .service import _context

KST = ZoneInfo('Asia/Seoul')
_WEEKDAYS_KO = {'월': 0, '화': 1, '수': 2, '목': 3, '금': 4, '토': 5, '일': 6}
_DEFAULT_DURATION_MINUTES = 60

_PHASE2_ALLOWED_READ_TOOLS = [
    'search_memories',
    'get_pending_memories',
    'match_event_memories',
    'get_daily_briefing',
]


class ExternalCalendarEvent(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)

    external_id: str
    title: str
    scheduled_date: date
    start_time: time | None = None
    duration_minutes: int = Field(default=_DEFAULT_DURATION_MINUTES, ge=1, le=1440)
    people: list[str] = Field(default_factory=list)


class ExternalCalendarMcpClient:
    """Read-only stdio MCP client adapter for external Calendar MCP (e.g., nspady/google-calendar-mcp).

    Never crashes the core app if external MCP is unconfigured or unavailable;
    returns status='external_mcp_unavailable' for graceful degradation.
    """

    def __init__(
        self,
        *,
        command: list[str] | None = None,
        timeout: float = 5.0,
    ) -> None:
        self.command = command
        self.timeout = timeout

    def list_events_for_date(self, target_date: date) -> tuple[str, list[ExternalCalendarEvent]]:
        if not self.command:
            return 'not_configured', []
        try:
            proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding='utf-8',
            )
        except OSError:
            return 'external_mcp_unavailable', []

        try:
            assert proc.stdin and proc.stdout
            init_req = {
                'jsonrpc': '2.0',
                'id': 1,
                'method': 'initialize',
                'params': {
                    'protocolVersion': '2025-11-25',
                    'capabilities': {},
                    'clientInfo': {'name': 'cham-calendar-client', 'version': '0.1'},
                },
            }
            proc.stdin.write(json.dumps(init_req) + '\n')
            proc.stdin.write(json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized'}) + '\n')
            call_req = {
                'jsonrpc': '2.0',
                'id': 2,
                'method': 'tools/call',
                'params': {
                    'name': 'list_events',
                    'arguments': {'date': target_date.isoformat()},
                },
            }
            proc.stdin.write(json.dumps(call_req) + '\n')
            proc.stdin.flush()
            proc.stdin.close()
            out, _ = proc.communicate(timeout=self.timeout)
            events: list[ExternalCalendarEvent] = []
            for line in out.splitlines():
                line = line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                if msg.get('id') == 2 and 'result' in msg:
                    content = msg['result'].get('content') or []
                    if content and isinstance(content[0], dict) and 'text' in content[0]:
                        parsed = json.loads(content[0]['text'])
                        for raw in parsed.get('events', []):
                            events.append(ExternalCalendarEvent.model_validate(raw))
            return 'ok', events
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            return 'external_mcp_unavailable', []


def _interval_minutes(start: time, duration_minutes: int = _DEFAULT_DURATION_MINUTES) -> tuple[int, int]:
    start_m = start.hour * 60 + start.minute
    return start_m, start_m + duration_minutes


def detect_schedule_conflicts(
    *,
    core: ChamMemoryMcpCore,
    principal: Principal,
    scheduled_date: date,
    start_time: time | None,
    duration_minutes: int = _DEFAULT_DURATION_MINUTES,
    external_events: list[ExternalCalendarEvent] | None = None,
) -> list[dict[str, Any]]:
    """Deterministic time-overlap detector in Asia/Seoul (never guesses unstated times)."""
    if start_time is None:
        return []

    prop_start, prop_end = _interval_minutes(start_time, duration_minutes)
    conflicts: list[dict[str, Any]] = []
    user = principal.user_id

    with core.memory_service.storage.transaction() as conn:
        rows = conn.execute(
            "SELECT * FROM context_events WHERE user_id=? AND status='active' AND scheduled_date=?",
            (user, scheduled_date.isoformat()),
        ).fetchall()

    for row in rows:
        ev = _context(row)
        if ev.starts_at is None:
            continue
        local_dt = ev.starts_at.astimezone(KST)
        ev_start, ev_end = _interval_minutes(local_dt.time(), _DEFAULT_DURATION_MINUTES)
        if prop_start < ev_end and ev_start < prop_end:
            conflicts.append(
                {
                    'source': ev.source,
                    'schedule_id': ev.id,
                    'title': ev.title or '기존 일정',
                    'start_time': local_dt.strftime('%H:%M'),
                }
            )

    for ext in external_events or []:
        if ext.scheduled_date != scheduled_date or ext.start_time is None:
            continue
        ev_start, ev_end = _interval_minutes(ext.start_time, ext.duration_minutes)
        if prop_start < ev_end and ev_start < prop_end:
            conflicts.append(
                {
                    'source': 'external_calendar',
                    'schedule_id': ext.external_id,
                    'title': ext.title,
                    'start_time': ext.start_time.strftime('%H:%M'),
                }
            )

    return conflicts


def _parse_relative_date_kst(utterance: str, now_kst: datetime) -> date | None:
    today = now_kst.date()
    m_next = re.search(r'다음\s*주\s*([월화수목금토일])요일', utterance)
    if m_next:
        target_wd = _WEEKDAYS_KO[m_next.group(1)]
        monday_this_week = today - timedelta(days=today.weekday())
        return monday_this_week + timedelta(days=7 + target_wd)

    m_this = re.search(r'이번\s*주\s*([월화수목금토일])요일', utterance)
    if m_this:
        target_wd = _WEEKDAYS_KO[m_this.group(1)]
        monday_this_week = today - timedelta(days=today.weekday())
        return monday_this_week + timedelta(days=target_wd)

    if '모레' in utterance:
        return today + timedelta(days=2)
    if '내일' in utterance:
        return today + timedelta(days=1)
    if '오늘' in utterance:
        return today
    return None


def _parse_time_kst(utterance: str) -> time | None:
    m = re.search(r'(오전|오후|저녁|밤|아침)?\s*(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분)?', utterance)
    if not m:
        return None
    period, hour_s, min_s = m.group(1), m.group(2), m.group(3)
    hour = int(hour_s)
    minute = int(min_s) if min_s else 0
    if period in ('오후', '저녁', '밤') and 1 <= hour <= 11:
        hour += 12
    elif period in ('오전', '아침') and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour, minute)


def _normalize_action(raw: str) -> str:
    text = raw.strip().rstrip('.!?')
    replacements = [
        (r'돌려줘야\s*(해|지|돼|됨)$', '돌려주기'),
        (r'돌려줄래$', '돌려주기'),
        (r'챙겨야\s*(해|지|돼)$', '챙기기'),
        (r'전해줘야\s*(해|지|돼)$', '전해주기'),
        (r'줘야\s*(해|지|돼)$', '주기'),
    ]
    for pat, repl in replacements:
        if re.search(pat, text):
            text = re.sub(pat, repl, text)
            break
    # Remove trailing "도" on object ("빌린 책도 돌려주기" -> "빌린 책 돌려주기")
    text = re.sub(r'([가-힣])도\s+', r'\1 ', text)
    return text.strip()


def _extract_prep_items(action: str) -> list[str]:
    items = []
    for kw in ('우산', '책', '노트북', '충전기', '자료', '서류', '지갑', '열쇠'):
        if kw in action and kw not in items:
            items.append(kw)
    return items


def parse_korean_scenario_b(utterance: str, now_utc: datetime) -> dict[str, Any]:
    """Deterministic Korean parser for combined schedule + memory utterances (never invents unstated times)."""
    now_kst = now_utc.astimezone(KST)
    sched_date = _parse_relative_date_kst(utterance, now_kst)
    sched_time = _parse_time_kst(utterance)

    person_match = re.search(r'([가-힣]{2,4})(?:이랑|랑|하고|과|와|한테)\s', utterance)
    person_id = person_match.group(1) if person_match else None
    if person_id in ('다음에', '나중에', '내일', '오늘', '모레', '저녁', '오후', '오전'):
        person_id = None

    place_match = re.search(r'([가-힣A-Za-z0-9]{2,12})에서\s', utterance)
    place = place_match.group(1) if place_match else None

    sentences = [s.strip() for s in re.split(r'[.!?]\s*|\n+', utterance.strip()) if s.strip()]
    schedule_draft = None
    new_memory_draft = None

    if sched_date is not None:
        title_parts = []
        if person_id:
            title_parts.append(f'{person_id} 약속')
        if place:
            title_parts.append(f'({place})')
        if not title_parts:
            title_parts.append(sentences[0][:40])
        schedule_draft = {
            'title': ' '.join(title_parts),
            'scheduled_date': sched_date.isoformat(),
            'start_time': sched_time.strftime('%H:%M') if sched_time else None,
            'people': [person_id] if person_id else [],
            'place': place,
        }

    # Check secondary sentence for embedded action/memory
    for sent in sentences[1:] if len(sentences) > 1 else []:
        if any(k in sent for k in ('돌려', '챙겨', '전해', '줘야', '가져')):
            action = _normalize_action(sent)
            if person_id:
                new_memory_draft = {
                    'action': action,
                    'person_id': person_id,
                    'prep_items': _extract_prep_items(action),
                    'deadline': None,
                }
            break

    # Fallback to Phase 1B KoreanRuleExtractor if single memory sentence
    if schedule_draft is None and new_memory_draft is None:
        extractor = KoreanRuleExtractor()
        res = extractor.propose(utterance, reference_time=now_utc)
        if not res.abstained and not res.clarifications and len(res.proposals) == 1:
            draft = res.proposals[0].draft
            person_id = draft.trigger.person_id
            new_memory_draft = {
                'action': draft.action,
                'person_id': draft.trigger.person_id,
                'prep_items': list(draft.prep_items),
                'deadline': draft.deadline.isoformat() if draft.deadline else None,
            }

    return {
        'schedule_draft': schedule_draft,
        'new_memory_draft': new_memory_draft,
        'person_id': person_id,
    }


class ChamSupervisorAgent:
    """Single Supervisor Agent combining LLM reasoning with deterministic MCP & conflict checks."""

    def __init__(
        self,
        *,
        core: ChamMemoryMcpCore,
        provider: ModelDecisionProvider,
        external_calendar: ExternalCalendarMcpClient | None = None,
        max_steps: int = 3,
    ) -> None:
        self.core = core
        self.provider = provider
        self.external_calendar = external_calendar or ExternalCalendarMcpClient()
        self.max_steps = max_steps

    def _run_llm_read_step(
        self,
        principal: Principal,
        utterance: str,
        parsed: dict[str, Any],
        steps: list[dict[str, Any]],
    ) -> str | None:
        provider_mode = getattr(self.provider, 'provider_mode', 'unknown')
        if provider_mode == 'deterministic_fallback':
            return None

        history: list[dict[str, Any]] = []
        llm_summary: str | None = None
        for step_idx in range(1, self.max_steps + 1):
            t0 = pytime.perf_counter()
            raw_decision = self.provider.decide(
                {
                    'utterance': utterance,
                    'parsed_hint': parsed,
                    'history': history,
                },
                list(_PHASE2_ALLOWED_READ_TOOLS),
            )
            elapsed_ms = int((pytime.perf_counter() - t0) * 1000)
            try:
                decision = AgentDecision.model_validate(raw_decision)
            except ValidationError as exc:
                raise ChamError('invalid_model_decision') from exc

            if decision.kind == 'call_tool':
                tool_name = decision.tool_name or ''
                if tool_name not in _PHASE2_ALLOWED_READ_TOOLS:
                    steps.append({'step': step_idx, 'tool': 'blocked_tool', 'status': 'blocked', 'latency_ms': elapsed_ms})
                    raise ChamError('write_tool_forbidden_for_model')
                tool_res = self._exec_read_tool(principal, tool_name, decision.tool_args)
                history.append({'tool': tool_name, 'result_keys': sorted(tool_res.keys())})
                steps.append({'step': step_idx, 'tool': tool_name, 'status': 'ok', 'latency_ms': elapsed_ms})
                continue

            llm_summary = decision.message
            steps.append({'step': step_idx, 'tool': f'llm:{provider_mode}', 'status': 'ok', 'latency_ms': elapsed_ms})
            break

        return llm_summary

    def _exec_read_tool(self, principal: Principal, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name == 'search_memories':
            return self.core.search_memories(
                principal,
                person_id=args.get('person_id'),
                query=args.get('query'),
            )
        if tool_name == 'get_pending_memories':
            return self.core.get_pending_memories(principal)
        if tool_name == 'get_daily_briefing':
            return self.core.get_daily_briefing(principal, target_date=args.get('target_date'))
        if tool_name == 'match_event_memories':
            return self.core.match_event_memories(
                principal,
                schedule_id=args.get('schedule_id'),
                event_context=args.get('event_context'),
            )
        return {'status': 'noop'}

    def analyze_turn(self, principal: Principal, utterance: str) -> dict[str, Any]:
        """Analyze natural language turn, check conflicts & existing memories, and return confirmation draft."""
        now_utc = self.core._now()
        steps: list[dict[str, Any]] = []
        parsed = parse_korean_scenario_b(utterance, now_utc)

        llm_note = self._run_llm_read_step(principal, utterance, parsed, steps)

        schedule_draft = parsed['schedule_draft']
        new_memory_draft = parsed['new_memory_draft']
        person_id = parsed['person_id']

        ext_status = 'not_applicable'
        external_events: list[ExternalCalendarEvent] = []
        conflicts: list[dict[str, Any]] = []
        if schedule_draft is not None:
            day = date.fromisoformat(schedule_draft['scheduled_date'])
            t0 = pytime.perf_counter()
            ext_status, external_events = self.external_calendar.list_events_for_date(day)
            steps.append(
                {
                    'step': len(steps) + 1,
                    'tool': 'external_calendar.list_events',
                    'status': ext_status,
                    'latency_ms': int((pytime.perf_counter() - t0) * 1000),
                }
            )
            start_t = (
                time.fromisoformat(schedule_draft['start_time'])
                if schedule_draft['start_time']
                else None
            )
            conflicts = detect_schedule_conflicts(
                core=self.core,
                principal=principal,
                scheduled_date=day,
                start_time=start_t,
                external_events=external_events,
            )

        existing_related: list[dict[str, Any]] = []
        if person_id:
            t0 = pytime.perf_counter()
            search_res = self.core.search_memories(principal, person_id=person_id, status='pending')
            existing_related = search_res['memories']
            steps.append(
                {
                    'step': len(steps) + 1,
                    'tool': 'memory_mcp.search_memories',
                    'status': 'ok',
                    'latency_ms': int((pytime.perf_counter() - t0) * 1000),
                }
            )

        proposal_payload = {
            'op': 'confirm_unified_turn',
            'schedule_draft': schedule_draft,
            'new_memory_draft': new_memory_draft,
            'existing_memory_ids': [m['id'] for m in existing_related],
        }
        confirmation_token = self.core.authority.issue_save_token(
            principal.user_id,
            _canonical_hash(proposal_payload),
        )

        trace_id = self.core.record_trace(
            principal,
            trigger_type='user_input',
            steps=steps,
            approval_state='pending_confirmation',
        )

        return {
            'trace_id': trace_id,
            'provider_mode': getattr(self.provider, 'provider_mode', 'unknown'),
            'llm_note': llm_note,
            'schedule_draft': schedule_draft,
            'conflicts': conflicts,
            'new_memory_draft': new_memory_draft,
            'existing_related_memories': existing_related,
            'external_calendar_status': ext_status,
            'proposal_payload': proposal_payload,
            'confirmation_token': confirmation_token,
        }

    def confirm_unified_turn(
        self,
        principal: Principal,
        *,
        proposal: dict[str, Any],
        confirmation_token: str,
        request_id: str,
    ) -> dict[str, Any]:
        """Commit user-confirmed schedule + new memory + links to existing memories."""
        user_id = principal.user_id
        if not self.core.authority.verify_save_token(user_id, _canonical_hash(proposal), confirmation_token):
            raise ChamError('confirmation_required')

        schedule_id: str | None = None
        schedule_rev: int | None = None
        sched_draft = proposal.get('schedule_draft')
        if sched_draft is not None:
            start_t = time.fromisoformat(sched_draft['start_time']) if sched_draft.get('start_time') else None
            created_sched = self.core.schedule_service.create_schedule(
                principal,
                ScheduleInput(
                    title=sched_draft['title'],
                    scheduled_date=date.fromisoformat(sched_draft['scheduled_date']),
                    start_time=start_t,
                    people=sched_draft.get('people') or [],
                ),
                f'{request_id}:schedule',
            )
            schedule_id = created_sched.id
            schedule_rev = created_sched.revision

        linked_memory_ids: list[str] = []
        new_memory_id: str | None = None
        mem_draft = proposal.get('new_memory_draft')
        if mem_draft is not None:
            save_payload = self.core.canonical_create_payload(
                action=mem_draft['action'],
                person_id=mem_draft['person_id'],
                prep_items=mem_draft.get('prep_items') or [],
                deadline=mem_draft.get('deadline'),
                linked_schedule_id=schedule_id,
                expected_schedule_revision=schedule_rev,
            )
            save_tok = self.core.authority.issue_save_token(user_id, _canonical_hash(save_payload))
            saved = self.core.create_memory(
                principal,
                action=mem_draft['action'],
                person_id=mem_draft['person_id'],
                prep_items=mem_draft.get('prep_items') or [],
                deadline=mem_draft.get('deadline'),
                linked_schedule_id=schedule_id,
                expected_schedule_revision=schedule_rev,
                request_id=f'{request_id}:memory',
                confirmation_token=save_tok,
            )
            new_memory_id = saved['memory_id']
            if schedule_id is not None:
                linked_memory_ids.append(new_memory_id)

        if schedule_id is not None and schedule_rev is not None:
            for idx, existing_id in enumerate(proposal.get('existing_memory_ids') or []):
                got = self.core.get_memory(principal, memory_id=existing_id)
                mem = got['memory']
                if mem['status'] != 'pending':
                    continue
                link_payload = self.core.canonical_link_payload(
                    memory_id=existing_id,
                    schedule_id=schedule_id,
                    expected_memory_revision=mem['revision'],
                    expected_schedule_revision=schedule_rev,
                )
                link_tok = self.core.authority.issue_save_token(user_id, _canonical_hash(link_payload))
                self.core.link_memory_to_event(
                    principal,
                    memory_id=existing_id,
                    schedule_id=schedule_id,
                    expected_memory_revision=mem['revision'],
                    expected_schedule_revision=schedule_rev,
                    request_id=f'{request_id}:link:{idx}',
                    confirmation_token=link_tok,
                )
                linked_memory_ids.append(existing_id)

        return {
            'schedule_id': schedule_id,
            'new_memory_id': new_memory_id,
            'linked_memory_ids': linked_memory_ids,
        }
