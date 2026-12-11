"""Minimal real MCP local stdio server (MCP Spec 2025-11-25) for CHAM Phase 4.

Guarantees:
- Stdout emits ONLY newline-delimited JSON-RPC 2.0 MCP messages.
- Stderr emits ONLY sanitized metadata logs (zero plaintext personal info or secrets).
- User scope (`Principal(user_id)`) is fixed at server startup and NEVER accepted from tool args.
- State-changing tools require an explicit local-host HMAC confirmation token AND live
  re-verification of target schedule status/revision before calling existing domain services.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import secrets
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import AwareDatetime, Field, ValidationError

from .korean_extractor import KST, KoreanRuleExtractor
from .models import (
    ChamError,
    Identifier,
    MemoryDraft,
    MemoryStatus,
    Model,
    Principal,
    Text,
    Trigger,
)
from .schedule_service import ScheduleService
from .service import MemoryService

MCP_PROTOCOL_VERSION = '2025-11-25'
DISAMBIGUATION_NOTE = '이름만 같은 서로 다른 사람은 이름만으로 식별할 수 없습니다. 실제 대상을 직접 확인해 주세요.'


class HostConfirmationAuthority:
    """Issues and verifies local-host confirmation tokens outside model control."""

    def __init__(self, secret: str) -> None:
        if not secret or len(secret) < 8:
            raise ValueError('confirmation secret must be at least 8 characters')
        self._secret = secret.encode('utf-8')

    def _sign(self, scope: str) -> str:
        return hmac.new(self._secret, scope.encode('utf-8'), hashlib.sha256).hexdigest()

    def issue_save_token(self, user_id: str, proposal_hash: str) -> str:
        return self._sign(f'save:{user_id}:{proposal_hash}')

    def verify_save_token(self, user_id: str, proposal_hash: str, token: str) -> bool:
        expected = self.issue_save_token(user_id, proposal_hash)
        return hmac.compare_digest(expected, token)

    def issue_completion_token(self, user_id: str, memory_id: str, expected_revision: int) -> str:
        return self._sign(f'complete:{user_id}:{memory_id}:{expected_revision}')

    def verify_completion_token(
        self, user_id: str, memory_id: str, expected_revision: int, token: str
    ) -> bool:
        expected = self.issue_completion_token(user_id, memory_id, expected_revision)
        return hmac.compare_digest(expected, token)


# --- Strict Pydantic Tool Input Models (extra='forbid' rejects user_id injection) ---

class ProposeMemoryArgs(Model):
    utterance: Text


class FindCandidatesArgs(Model):
    person_id: Identifier


class PrepareMemorySaveArgs(Model):
    action: Text
    person_id: Identifier
    prep_items: list[Text] = Field(default_factory=list, max_length=30)
    deadline: AwareDatetime | None = None
    target_schedule_id: Identifier | None = None
    target_schedule_revision: int | None = Field(default=None, ge=1)


class CommitConfirmedMemoryArgs(PrepareMemorySaveArgs):
    proposal_hash: Identifier
    confirmation_token: Identifier
    request_id: Identifier


class ListMemoriesArgs(Model):
    status: MemoryStatus = 'pending'


class InspectOpportunitiesArgs(Model):
    schedule_id: Identifier


class CommitMemoryCompletionArgs(Model):
    memory_id: Identifier
    expected_revision: int = Field(ge=1)
    reason: Text = '사용자 확인 완료'
    confirmation_token: Identifier
    request_id: Identifier


def _canonical_proposal_hash(args: PrepareMemorySaveArgs) -> str:
    payload = {
        'action': args.action,
        'person_id': args.person_id,
        'prep_items': list(args.prep_items),
        'deadline': args.deadline.isoformat() if args.deadline else None,
        'target_schedule_id': args.target_schedule_id,
        'target_schedule_revision': args.target_schedule_revision,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _fmt_time_kst(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(KST).strftime('%H:%M')


TOOL_SPECS: list[dict[str, Any]] = [
    {
        'name': 'propose_memory',
        'description': '읽기 전용: 한국어 한 문장에서 미확정 기억 초안을 추출합니다 (DB 쓰기 없음).',
        'inputSchema': {
            'type': 'object',
            'additionalProperties': False,
            'required': ['utterance'],
            'properties': {'utterance': {'type': 'string'}},
        },
    },
    {
        'name': 'find_schedule_candidates',
        'description': '읽기 전용: 현재 사용자의 활성·미래 일정 중 지정한 이름과 일치하는 후보만 조회합니다.',
        'inputSchema': {
            'type': 'object',
            'additionalProperties': False,
            'required': ['person_id'],
            'properties': {'person_id': {'type': 'string'}},
        },
    },
    {
        'name': 'prepare_memory_save',
        'description': '읽기 전용: 사용자 확인용 기억 저장 제안과 해시를 생성합니다 (DB 쓰기 없음).',
        'inputSchema': {
            'type': 'object',
            'additionalProperties': False,
            'required': ['action', 'person_id'],
            'properties': {
                'action': {'type': 'string'},
                'person_id': {'type': 'string'},
                'prep_items': {'type': 'array', 'items': {'type': 'string'}},
                'deadline': {'type': ['string', 'null']},
                'target_schedule_id': {'type': ['string', 'null']},
                'target_schedule_revision': {'type': ['integer', 'null']},
            },
        },
    },
    {
        'name': 'commit_confirmed_memory',
        'description': '호스트 확인 필수: 로컬 호스트 확인 토큰과 최신 일정 상태 재검증 후 기억을 저장합니다.',
        'inputSchema': {
            'type': 'object',
            'additionalProperties': False,
            'required': ['proposal_hash', 'action', 'person_id', 'confirmation_token', 'request_id'],
            'properties': {
                'proposal_hash': {'type': 'string'},
                'action': {'type': 'string'},
                'person_id': {'type': 'string'},
                'prep_items': {'type': 'array', 'items': {'type': 'string'}},
                'deadline': {'type': ['string', 'null']},
                'target_schedule_id': {'type': ['string', 'null']},
                'target_schedule_revision': {'type': ['integer', 'null']},
                'confirmation_token': {'type': 'string'},
                'request_id': {'type': 'string'},
            },
        },
    },
    {
        'name': 'list_memories',
        'description': '읽기 전용: 현재 사용자의 기억 목록을 상태별로 조회합니다.',
        'inputSchema': {
            'type': 'object',
            'additionalProperties': False,
            'properties': {'status': {'type': 'string', 'enum': ['pending', 'completed', 'canceled']}},
        },
    },
    {
        'name': 'inspect_opportunities',
        'description': '읽기 전용: 지정한 일정 ID에 매칭되는 현재 사용자의 기억을 조회합니다.',
        'inputSchema': {
            'type': 'object',
            'additionalProperties': False,
            'required': ['schedule_id'],
            'properties': {'schedule_id': {'type': 'string'}},
        },
    },
    {
        'name': 'commit_memory_completion',
        'description': '호스트 확인 필수: 로컬 호스트 확인 토큰 검증 후 기억을 완료 처리합니다.',
        'inputSchema': {
            'type': 'object',
            'additionalProperties': False,
            'required': ['memory_id', 'expected_revision', 'confirmation_token', 'request_id'],
            'properties': {
                'memory_id': {'type': 'string'},
                'expected_revision': {'type': 'integer'},
                'reason': {'type': 'string'},
                'confirmation_token': {'type': 'string'},
                'request_id': {'type': 'string'},
            },
        },
    },
]


class ChamMcpServer:
    """Stateful single-user-scoped local MCP server over stdio."""

    def __init__(
        self,
        db_path: Path,
        user_id: str,
        *,
        confirm_secret: str | None = None,
        clock: Callable[[], datetime] | None = None,
        stderr_writer: Callable[[str], None] | None = None,
    ) -> None:
        self.principal = Principal(user_id=user_id)
        self.clock = clock if clock is not None else (lambda: datetime.now(KST))
        self.memory_service = MemoryService(Path(db_path), clock=self.clock)
        self.schedule_service = ScheduleService(self.memory_service)
        self.extractor = KoreanRuleExtractor()
        self.authority = HostConfirmationAuthority(confirm_secret or secrets.token_hex(24))
        self._initialized = False
        self._stderr = stderr_writer or (lambda line: sys.stderr.write(line + '\n'))

    def _audit(self, event: str, **meta: Any) -> None:
        # Sanitized audit log: strictly metadata only, zero plaintext personal info.
        safe = {'event': event, **meta}
        self._stderr(json.dumps(safe, ensure_ascii=False))
        if hasattr(sys.stderr, 'flush'):
            sys.stderr.flush()

    def _verify_active_schedule_candidate(
        self, schedule_id: str, expected_revision: int | None, person_id: str
    ) -> dict[str, Any]:
        today_kst = self.clock().astimezone(KST).date()
        schedules = self.schedule_service.list_schedules(self.principal)
        found = next((s for s in schedules if s.id == schedule_id), None)
        if found is None:
            raise ChamError('stale_schedule_candidate')
        if found.status != 'active':
            raise ChamError('stale_schedule_candidate')
        if expected_revision is not None and found.revision != expected_revision:
            raise ChamError('stale_schedule_candidate')
        if found.scheduled_date is not None and found.scheduled_date < today_kst:
            raise ChamError('stale_schedule_candidate')
        if person_id not in found.people:
            raise ChamError('stale_schedule_candidate')
        return {
            'schedule_id': found.id,
            'revision': found.revision,
            'title': found.title,
            'scheduled_date': found.scheduled_date.isoformat() if found.scheduled_date else None,
            'start_time_kst': _fmt_time_kst(found.starts_at),
        }

    def _dispatch_tool(self, name: str, raw_args: dict[str, Any]) -> dict[str, Any]:
        if name == 'propose_memory':
            args = ProposeMemoryArgs.model_validate(raw_args)
            prop = self.extractor.propose(args.utterance, self.clock())
            return prop.model_dump(mode='json')

        if name == 'find_schedule_candidates':
            args = FindCandidatesArgs.model_validate(raw_args)
            today_kst = self.clock().astimezone(KST).date()
            all_scheds = self.schedule_service.list_schedules(self.principal)
            matched = [
                {
                    'schedule_id': s.id,
                    'revision': s.revision,
                    'title': s.title,
                    'scheduled_date': s.scheduled_date.isoformat() if s.scheduled_date else None,
                    'start_time_kst': _fmt_time_kst(s.starts_at),
                }
                for s in all_scheds
                if s.status == 'active'
                and (s.scheduled_date is None or s.scheduled_date >= today_kst)
                and args.person_id in s.people
            ]
            hint: Literal['wait', 'propose_single', 'ask_disambiguation']
            if len(matched) == 0:
                hint = 'wait'
            elif len(matched) == 1:
                hint = 'propose_single'
            else:
                hint = 'ask_disambiguation'
            return {
                'person_id': args.person_id,
                'candidate_count': len(matched),
                'decision_hint': hint,
                'disambiguation_note': DISAMBIGUATION_NOTE,
                'candidates': matched,
            }

        if name == 'prepare_memory_save':
            args = PrepareMemorySaveArgs.model_validate_json(json.dumps(raw_args, ensure_ascii=False))
            schedule_meta = None
            if args.target_schedule_id is not None:
                schedule_meta = self._verify_active_schedule_candidate(
                    args.target_schedule_id, args.target_schedule_revision, args.person_id
                )
            prop_hash = _canonical_proposal_hash(args)
            return {
                'status': 'awaiting_host_confirmation',
                'proposal_hash': prop_hash,
                'proposal_summary': {
                    'action': args.action,
                    'person_id': args.person_id,
                    'prep_items': list(args.prep_items),
                    'deadline': args.deadline.isoformat() if args.deadline else None,
                    'target_schedule': schedule_meta,
                },
                'disambiguation_note': DISAMBIGUATION_NOTE,
            }

        if name == 'commit_confirmed_memory':
            args = CommitConfirmedMemoryArgs.model_validate_json(json.dumps(raw_args, ensure_ascii=False))
            expected_hash = _canonical_proposal_hash(args)
            if args.proposal_hash != expected_hash:
                raise ChamError('confirmation_required')
            if not self.authority.verify_save_token(
                self.principal.user_id, args.proposal_hash, args.confirmation_token
            ):
                raise ChamError('confirmation_required')
            if args.target_schedule_id is not None:
                self._verify_active_schedule_candidate(
                    args.target_schedule_id, args.target_schedule_revision, args.person_id
                )
            draft = MemoryDraft(
                action=args.action,
                trigger=Trigger(kind='person_meeting', person_id=args.person_id),
                prep_items=list(args.prep_items),
                deadline=args.deadline,
                confirmed=True,
            )
            saved = self.memory_service.save_memory(self.principal, draft, args.request_id)
            opps = None
            if args.target_schedule_id is not None:
                opps = self.memory_service.find_opportunities(
                    self.principal, args.target_schedule_id
                ).model_dump(mode='json')
            return {
                'saved': saved.saved,
                'memory': saved.memory.model_dump(mode='json'),
                'opportunities': opps,
            }

        if name == 'list_memories':
            args = ListMemoriesArgs.model_validate(raw_args)
            items = self.memory_service.list_memories(self.principal, status=args.status)
            return {'memories': [m.model_dump(mode='json') for m in items]}

        if name == 'inspect_opportunities':
            args = InspectOpportunitiesArgs.model_validate(raw_args)
            res = self.memory_service.find_opportunities(self.principal, args.schedule_id)
            return res.model_dump(mode='json')

        if name == 'commit_memory_completion':
            args = CommitMemoryCompletionArgs.model_validate(raw_args)
            if not self.authority.verify_completion_token(
                self.principal.user_id, args.memory_id, args.expected_revision, args.confirmation_token
            ):
                raise ChamError('confirmation_required')
            mem = self.memory_service.resolve_memory(
                self.principal,
                args.memory_id,
                'completed',
                args.reason,
                args.expected_revision,
                args.request_id,
            )
            return {'memory': mem.model_dump(mode='json')}

        raise ChamError('unknown_tool')

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        if msg.get('jsonrpc') != '2.0':
            return {'jsonrpc': '2.0', 'id': msg.get('id'), 'error': {'code': -32600, 'message': 'invalid_request'}}

        method = msg.get('method')
        req_id = msg.get('id')

        # Notifications have no `id` and MUST NOT emit a response on stdout
        if method == 'notifications/initialized':
            self._initialized = True
            self._audit('mcp_initialized')
            return None

        if method == 'initialize':
            self._audit('mcp_initialize')
            return {
                'jsonrpc': '2.0',
                'id': req_id,
                'result': {
                    'protocolVersion': MCP_PROTOCOL_VERSION,
                    'capabilities': {'tools': {'listChanged': False}},
                    'serverInfo': {'name': 'cham-local-mcp', 'version': '0.1.0'},
                },
            }

        if not self._initialized:
            return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': -32002, 'message': 'not_initialized'}}

        if method == 'tools/list':
            self._audit('mcp_tools_list', count=len(TOOL_SPECS))
            return {'jsonrpc': '2.0', 'id': req_id, 'result': {'tools': TOOL_SPECS}}

        if method == 'tools/call':
            params = msg.get('params') or {}
            tool_name = str(params.get('name', ''))
            raw_args = params.get('arguments') or {}
            if not isinstance(raw_args, dict):
                return self._tool_error_response(req_id, tool_name, 'validation_error')
            try:
                payload = self._dispatch_tool(tool_name, raw_args)
                self._audit('mcp_tool_call', tool=tool_name, status='ok')
                return {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'result': {
                        'content': [{'type': 'text', 'text': json.dumps(payload, ensure_ascii=False)}],
                        'isError': False,
                    },
                }
            except ChamError as err:
                return self._tool_error_response(req_id, tool_name, err.code)
            except ValidationError:
                return self._tool_error_response(req_id, tool_name, 'validation_error')

        return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': -32601, 'message': 'method_not_found'}}

    def _tool_error_response(self, req_id: Any, tool_name: str, code: str) -> dict[str, Any]:
        self._audit('mcp_tool_call', tool=tool_name, status='error', error_code=code)
        body = {'isError': True, 'error_code': code}
        return {
            'jsonrpc': '2.0',
            'id': req_id,
            'result': {
                'content': [{'type': 'text', 'text': json.dumps(body, ensure_ascii=False)}],
                'isError': True,
            },
        }

    def serve_stdio(self) -> int:
        for line in sys.stdin:
            text = line.strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                resp = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'parse_error'}}
            else:
                resp = self.handle_message(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + '\n')
                sys.stdout.flush()
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='CHAM Phase 4 로컬 stdio MCP 서버')
    parser.add_argument('--db-path', type=Path, required=True)
    parser.add_argument('--user-id', type=str, required=True)
    parser.add_argument('--confirm-secret', type=str, default=None)
    parser.add_argument('--fixed-now', type=str, default=None)
    args = parser.parse_args(argv)

    clock = None
    if args.fixed_now:
        fixed_dt = datetime.fromisoformat(args.fixed_now)
        clock = lambda: fixed_dt

    server = ChamMcpServer(
        db_path=args.db_path,
        user_id=args.user_id,
        confirm_secret=args.confirm_secret,
        clock=clock,
    )
    return server.serve_stdio()


if __name__ == '__main__':
    sys.exit(main())
