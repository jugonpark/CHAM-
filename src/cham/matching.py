from datetime import datetime
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, TypeAdapter

from .models import ContextEvent, MatchDecision, Memory


def match_memory(memory: Memory, context: ContextEvent, now: datetime) -> MatchDecision:
    now = TypeAdapter(AwareDatetime).validate_python(now, strict=True)
    reason = None
    if memory.user_id != context.user_id:
        reason = 'user_mismatch'
    elif memory.status != 'pending':
        reason = f'memory_{memory.status}'
    elif context.status != 'active':
        reason = 'context_canceled'
    elif context.ends_at and context.ends_at <= now:
        reason = 'context_ended'
    elif context.source == 'local_schedule' and context.scheduled_date and context.scheduled_date < now.astimezone(ZoneInfo('Asia/Seoul')).date():
        reason = 'context_date_passed'
    elif context.event_type != memory.trigger.kind:
        reason = 'event_type_mismatch'
    elif memory.trigger.person_id not in context.people:
        reason = 'person_mismatch'
    if reason:
        return MatchDecision(matched=False, suppression_reason=reason)
    evidence = [f'확인한 사람 조건 일치: {memory.trigger.person_id}']
    if context.starts_at is None:
        evidence.append('준비 시각 미정')
    return MatchDecision(matched=True, evidence=evidence)
