"""Official MCP Python SDK (1.28.1) Streamable HTTP server for CHAM Memory MCP.

- Exposes all 10 standard CHAM Memory MCP tools over `/mcp` (Streamable HTTP).
- Enforces server-side Bearer authentication mapped to `Principal(user_id)`.
- Never exposes `user_id` in any tool JSON schema.
- Rejects unauthenticated requests with 401 Unauthorized (never falls back to default user).
"""

from __future__ import annotations

import argparse
import contextvars
import json
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from .memory_mcp_core import ChamMemoryMcpCore
from .models import ChamError, Principal

_CURRENT_PRINCIPAL: contextvars.ContextVar[Principal | None] = contextvars.ContextVar(
    'cham_mcp_http_principal', default=None
)


def _require_principal() -> Principal:
    principal = _CURRENT_PRINCIPAL.get()
    if principal is None:
        raise ChamError('unauthorized')
    return principal


def _wrap_call(fn, *args, **kwargs) -> str:
    try:
        data = fn(*args, **kwargs)
        return json.dumps({'ok': True, 'data': data}, ensure_ascii=False)
    except ChamError as err:
        return json.dumps({'ok': False, 'error_code': err.code}, ensure_ascii=False)


class _BearerAuthASGI:
    """ASGI middleware that binds Principal(user_id) from Authorization: Bearer <token>."""

    def __init__(self, app, token_to_user: dict[str, str]) -> None:
        self.app = app
        self.token_to_user = dict(token_to_user)

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get('headers', [])}
        auth_raw = headers.get(b'authorization', b'').decode('latin-1')
        token = auth_raw[7:].strip() if auth_raw.lower().startswith('bearer ') else ''
        user_id = self.token_to_user.get(token)
        if not user_id:
            body = json.dumps({'ok': False, 'error_code': 'unauthorized'}).encode('utf-8')
            await send(
                {
                    'type': 'http.response.start',
                    'status': 401,
                    'headers': [
                        (b'content-type', b'application/json'),
                        (b'content-length', str(len(body)).encode('ascii')),
                    ],
                }
            )
            await send({'type': 'http.response.body', 'body': body})
            return

        ctx_token = _CURRENT_PRINCIPAL.set(Principal(user_id=user_id))
        try:
            await self.app(scope, receive, send)
        finally:
            _CURRENT_PRINCIPAL.reset(ctx_token)


def build_cham_fastmcp(core: ChamMemoryMcpCore) -> FastMCP:
    """Build official MCP SDK FastMCP instance with all 10 CHAM Memory tools."""
    mcp = FastMCP(
        name='cham-memory-mcp',
        instructions=(
            'CHAM Context-aware Human Action Memory MCP server. '
            'Write tools require host-issued confirmation tokens.'
        ),
        stateless_http=True,
        json_response=True,
    )

    @mcp.tool(description='Save a host-confirmed memory (optionally linked to a verified schedule).')
    def create_memory(
        action: str,
        person_id: str,
        request_id: str,
        confirmation_token: str,
        prep_items: list[str] | None = None,
        deadline: str | None = None,
        linked_schedule_id: str | None = None,
        expected_schedule_revision: int | None = None,
    ) -> str:
        return _wrap_call(
            core.create_memory,
            _require_principal(),
            action=action,
            person_id=person_id,
            prep_items=prep_items,
            deadline=deadline,
            linked_schedule_id=linked_schedule_id,
            expected_schedule_revision=expected_schedule_revision,
            request_id=request_id,
            confirmation_token=confirmation_token,
        )

    @mcp.tool(description='Search user memories by person, keyword, or status (read-only).')
    def search_memories(
        person_id: str | None = None,
        query: str | None = None,
        status: str = 'pending',
        limit: int = 20,
    ) -> str:
        return _wrap_call(
            core.search_memories,
            _require_principal(),
            person_id=person_id,
            query=query,
            status=status,
            limit=limit,
        )

    @mcp.tool(description='Get memory details, history, deferral, and event links (read-only).')
    def get_memory(memory_id: str) -> str:
        return _wrap_call(core.get_memory, _require_principal(), memory_id=memory_id)

    @mcp.tool(description='Update a pending memory after explicit host confirmation.')
    def update_memory(
        memory_id: str,
        expected_revision: int,
        request_id: str,
        confirmation_token: str,
        action: str | None = None,
        person_id: str | None = None,
        prep_items: list[str] | None = None,
        deadline: str | None = None,
        clear_deadline: bool = False,
    ) -> str:
        return _wrap_call(
            core.update_memory,
            _require_principal(),
            memory_id=memory_id,
            expected_revision=expected_revision,
            action=action,
            person_id=person_id,
            prep_items=prep_items,
            deadline=deadline,
            clear_deadline=clear_deadline,
            request_id=request_id,
            confirmation_token=confirmation_token,
        )

    @mcp.tool(description='Mark a pending memory as completed after explicit host confirmation.')
    def complete_memory(
        memory_id: str,
        expected_revision: int,
        request_id: str,
        confirmation_token: str,
        reason: str = 'user_confirmed_complete',
    ) -> str:
        return _wrap_call(
            core.complete_memory,
            _require_principal(),
            memory_id=memory_id,
            expected_revision=expected_revision,
            reason=reason,
            request_id=request_id,
            confirmation_token=confirmation_token,
        )

    @mcp.tool(description='Defer a pending memory to a later opportunity without completing it.')
    def defer_memory(
        memory_id: str,
        expected_revision: int,
        request_id: str,
        confirmation_token: str,
        defer_until: str | None = None,
        reason: str = 'deferred_by_user',
    ) -> str:
        return _wrap_call(
            core.defer_memory,
            _require_principal(),
            memory_id=memory_id,
            expected_revision=expected_revision,
            defer_until=defer_until,
            reason=reason,
            request_id=request_id,
            confirmation_token=confirmation_token,
        )

    @mcp.tool(description='List pending memories for the authenticated user (read-only).')
    def get_pending_memories(include_deferred: bool = True) -> str:
        return _wrap_call(
            core.get_pending_memories,
            _require_principal(),
            include_deferred=include_deferred,
        )

    @mcp.tool(description='Match pending memories against an internal schedule_id or external event_context.')
    def match_event_memories(
        schedule_id: str | None = None,
        event_context: dict[str, Any] | None = None,
    ) -> str:
        return _wrap_call(
            core.match_event_memories,
            _require_principal(),
            schedule_id=schedule_id,
            event_context=event_context,
        )

    @mcp.tool(description='Explicitly link a pending memory to an active schedule after host confirmation.')
    def link_memory_to_event(
        memory_id: str,
        schedule_id: str,
        expected_memory_revision: int,
        expected_schedule_revision: int,
        request_id: str,
        confirmation_token: str,
    ) -> str:
        return _wrap_call(
            core.link_memory_to_event,
            _require_principal(),
            memory_id=memory_id,
            schedule_id=schedule_id,
            expected_memory_revision=expected_memory_revision,
            expected_schedule_revision=expected_schedule_revision,
            request_id=request_id,
            confirmation_token=confirmation_token,
        )

    @mcp.tool(description='Generate a structured daily briefing for a KST date (read-only).')
    def get_daily_briefing(target_date: str | None = None) -> str:
        return _wrap_call(
            core.get_daily_briefing,
            _require_principal(),
            target_date=target_date,
        )

    return mcp


def create_cham_mcp_http_app(
    *,
    core: ChamMemoryMcpCore,
    token_to_user: dict[str, str],
):
    """Create ASGI app serving official MCP Streamable HTTP at `/mcp` with Bearer auth."""
    mcp = build_cham_fastmcp(core)
    return _BearerAuthASGI(mcp.streamable_http_app(), token_to_user)


def main() -> None:
    parser = argparse.ArgumentParser(description='CHAM Memory MCP Streamable HTTP server')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8790)
    parser.add_argument('--db-path', required=True)
    parser.add_argument('--token', required=True, help='Bearer token for local testing')
    parser.add_argument('--user-id', default='local-user')
    args = parser.parse_args()

    import uvicorn

    core = ChamMemoryMcpCore(db_path=Path(args.db_path))
    app = create_cham_mcp_http_app(core=core, token_to_user={args.token: args.user_id})
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == '__main__':
    main()
