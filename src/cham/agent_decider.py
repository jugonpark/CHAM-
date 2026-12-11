"""Provider-agnostic model decision boundary & real stdio MCP subprocess client.

Security & Honesty Guarantees:
- Models are treated as UNTRUSTED: every decision is strictly schema-validated and checked
  against `MODEL_READ_ONLY_TOOLS` allowlist. Write tools (`commit_confirmed_memory`,
  `commit_memory_completion`) are unconditionally forbidden from direct model invocation.
- `max_steps` prevents infinite tool-call loops.
- `ScriptedFakeModelProvider` is an explicit test fake — NEVER a real LLM.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import Field, ValidationError, model_validator

from .mcp_stdio import MCP_PROTOCOL_VERSION
from .models import Model, Text

MODEL_READ_ONLY_TOOLS: frozenset[str] = frozenset({
    'propose_memory',
    'find_schedule_candidates',
    'prepare_memory_save',
    'list_memories',
    'inspect_opportunities',
})

HOST_ONLY_WRITE_TOOLS: frozenset[str] = frozenset({
    'commit_confirmed_memory',
    'commit_memory_completion',
})


class AgentDecision(Model):
    """Strict schema for untrusted model decision output."""

    kind: Literal['call_tool', 'propose_to_user', 'ask_user', 'wait']
    tool_name: str | None = None
    tool_args: dict[str, Any] = Field(default_factory=dict)
    message: Text | None = None

    @model_validator(mode='before')
    @classmethod
    def normalize_legacy_read_response(cls, value):
        """Keep the old provider read/response shapes; reject mixed or extra fields."""
        if not isinstance(value, dict) or 'kind' in value or 'decision' not in value:
            return value
        legacy_kind = value['decision']
        if legacy_kind not in ('call_tool', 'respond'):
            return value
        normalized = dict(value)
        normalized['kind'] = 'call_tool' if legacy_kind == 'call_tool' else 'wait'
        del normalized['decision']
        if legacy_kind == 'call_tool' and 'arguments' in normalized and 'tool_args' not in normalized:
            normalized['tool_args'] = normalized.pop('arguments')
        return normalized


class OrchestratorOutcome(Model):
    status: Literal['propose_to_user', 'ask_user', 'wait', 'blocked']
    message: str | None = None
    error_code: str | None = None
    steps_taken: int = Field(ge=0)
    trace: list[dict[str, Any]] = Field(default_factory=list)


class ModelDecisionProvider(Protocol):
    """Provider-agnostic interface for plugging in a real local/remote LLM later."""

    def decide(self, context: dict[str, Any], allowed_tools: list[str]) -> Any:
        ...


class ScriptedFakeModelProvider:
    """Deterministic injected fake for testing the decision boundary (NOT a real LLM)."""

    def __init__(self, script: list[dict[str, Any]]) -> None:
        self._script = list(script)
        self._idx = 0

    def decide(self, context: dict[str, Any], allowed_tools: list[str]) -> Any:
        if self._idx >= len(self._script):
            return {'kind': 'wait', 'message': '추가 판단 없음'}
        item = self._script[self._idx]
        self._idx += 1
        return item


class McpStdioClient:
    """Real process-to-process MCP stdio client over subprocess stdin/stdout pipes."""

    def __init__(
        self,
        *,
        db_path: Path,
        user_id: str,
        confirm_secret: str,
        fixed_now: str | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.user_id = user_id
        self.confirm_secret = confirm_secret
        self.fixed_now = fixed_now
        self._proc: subprocess.Popen[str] | None = None
        self._req_id = 0
        self._stderr_lines: list[str] = []
        self._stderr_thread: threading.Thread | None = None

    def __enter__(self) -> McpStdioClient:
        env = os.environ.copy()
        src_dir = str(Path(__file__).resolve().parents[1])
        env['PYTHONPATH'] = src_dir
        env['PYTHONIOENCODING'] = 'utf-8'
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        cmd = [
            sys.executable,
            '-m',
            'cham.mcp_stdio',
            '--db-path',
            str(self.db_path),
            '--user-id',
            self.user_id,
            '--confirm-secret',
            self.confirm_secret,
        ]
        if self.fixed_now:
            cmd.extend(['--fixed-now', self.fixed_now])

        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            env=env,
        )
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_thread.start()
        return self

    def _drain_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        for line in self._proc.stderr:
            self._stderr_lines.append(line)

    def read_stderr_so_far(self) -> str:
        return ''.join(self._stderr_lines)

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._proc is not None:
            if self._proc.stdin:
                self._proc.stdin.close()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=2)
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=2)

    def _send(self, payload: dict[str, Any], expect_response: bool = True) -> dict[str, Any] | None:
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + '\n')
        self._proc.stdin.flush()
        if not expect_response:
            return None
        line = self._proc.stdout.readline()
        if not line:
            raise RuntimeError(f'MCP stdio server closed unexpectedly. stderr={self.read_stderr_so_far()}')
        return json.loads(line)

    def initialize(self) -> dict[str, Any]:
        self._req_id += 1
        resp = self._send(
            {
                'jsonrpc': '2.0',
                'id': self._req_id,
                'method': 'initialize',
                'params': {
                    'protocolVersion': MCP_PROTOCOL_VERSION,
                    'capabilities': {},
                    'clientInfo': {'name': 'cham-local-host', 'version': '0.1.0'},
                },
            }
        )
        assert resp is not None and 'result' in resp
        self._send({'jsonrpc': '2.0', 'method': 'notifications/initialized'}, expect_response=False)
        return resp['result']

    def list_tools(self) -> list[dict[str, Any]]:
        self._req_id += 1
        resp = self._send({'jsonrpc': '2.0', 'id': self._req_id, 'method': 'tools/list', 'params': {}})
        assert resp is not None and 'result' in resp
        return resp['result']['tools']

    def call_tool_raw(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self._req_id += 1
        resp = self._send(
            {
                'jsonrpc': '2.0',
                'id': self._req_id,
                'method': 'tools/call',
                'params': {'name': name, 'arguments': arguments},
            }
        )
        assert resp is not None and 'result' in resp
        result = resp['result']
        text = result['content'][0]['text']
        parsed = json.loads(text)
        if result.get('isError'):
            return {'isError': True, 'error_code': parsed.get('error_code', 'tool_error')}
        return parsed

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        res = self.call_tool_raw(name, arguments)
        if res.get('isError'):
            raise RuntimeError(f"MCP tool '{name}' failed: {res.get('error_code')}")
        return res


class AgentOrchestrator:
    """Runs bounded read-only tool loop with an untrusted provider-agnostic model."""

    def __init__(
        self,
        client: McpStdioClient,
        provider: ModelDecisionProvider,
        *,
        max_steps: int = 4,
    ) -> None:
        self.client = client
        self.provider = provider
        self.max_steps = max(1, min(max_steps, 10))

    def run(self, utterance: str) -> OrchestratorOutcome:
        allowed_tools = sorted(MODEL_READ_ONLY_TOOLS)
        trace: list[dict[str, Any]] = []
        observations: list[dict[str, Any]] = []

        for step in range(1, self.max_steps + 1):
            raw_decision = self.provider.decide(
                {'utterance': utterance, 'observations': observations},
                allowed_tools,
            )
            try:
                decision = AgentDecision.model_validate(raw_decision)
            except ValidationError:
                return OrchestratorOutcome(
                    status='blocked',
                    error_code='invalid_model_decision',
                    steps_taken=step,
                    trace=trace,
                )

            if decision.kind == 'call_tool':
                tool = decision.tool_name or ''
                if tool in HOST_ONLY_WRITE_TOOLS:
                    return OrchestratorOutcome(
                        status='blocked',
                        error_code='write_tool_forbidden_for_model',
                        steps_taken=step,
                        trace=trace,
                    )
                if tool not in MODEL_READ_ONLY_TOOLS:
                    return OrchestratorOutcome(
                        status='blocked',
                        error_code='tool_not_allowed',
                        steps_taken=step,
                        trace=trace,
                    )
                result = self.client.call_tool_raw(tool, decision.tool_args)
                # Sanitized trace: tool name & status only
                trace.append({'step': step, 'tool': tool, 'is_error': bool(result.get('isError'))})
                observations.append({'tool': tool, 'result': result})
                continue

            return OrchestratorOutcome(
                status=decision.kind,
                message=decision.message,
                steps_taken=step,
                trace=trace,
            )

        return OrchestratorOutcome(
            status='blocked',
            error_code='loop_limit_exceeded',
            steps_taken=self.max_steps,
            trace=trace,
        )
