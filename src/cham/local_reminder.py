"""Pure, deterministic local schedule reminder candidate calculator for CHAM.

Scope & boundaries:
- Standalone calculation module only: zero DB, HTTP API, UI, scheduler, push, or network calls.
- Accepts injected `now` (aware datetime) and synthetic/in-memory schedules, memories, and
  prior reminder records (or duck-typed `cham.models.Principal` / `ContextEvent` / `Memory`).
- Computes in-app reminder candidates strictly scoped to a single `user_id` principal.
- Enforces:
  1. Active, time-specified schedules only (`status == 'active'`, `source == 'local_schedule'`,
     `starts_at is not None`).
  2. Excludes undated/timeless (`starts_at is None`), canceled, completed/ended schedules, and
     non-pending (`completed` / `canceled`) memories.
  3. Invalidates/excludes stale prior reminders when schedule time changes
     (`reminder_generation` mismatch or `starts_at` drift).
  4. Deduplicates both repeated input schedules and already delivered/acknowledged reminders
     via deterministic `dedupe_key`.
  5. Strict principal (`user_id`) isolation across synthetic accounts A/B.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Iterable, Literal, Mapping
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

KST = ZoneInfo('Asia/Seoul')

Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
ScheduleStatus = Literal['active', 'canceled', 'completed']
MemoryStatus = Literal['pending', 'completed', 'canceled']
PriorReminderStatus = Literal['pending', 'delivered', 'acknowledged', 'invalidated']


class _StrictModel(BaseModel):
    model_config = ConfigDict(
        extra='forbid',
        frozen=True,
        revalidate_instances='always',
        hide_input_in_errors=True,
    )

    @field_validator('*')
    @classmethod
    def _normalize_aware_utc(cls, value: Any) -> Any:
        if isinstance(value, datetime) and value.tzinfo is not None:
            return value.astimezone(UTC)
        return value


class ReminderPrincipal(_StrictModel):
    user_id: Annotated[str, StringConstraints(min_length=1, max_length=200)]

    @field_validator('user_id')
    @classmethod
    def _exact_owner(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError('invalid_principal')
        return value


class ScheduleSnapshot(_StrictModel):
    """Normalized schedule input compatible with `cham.models.ContextEvent`."""

    id: Identifier
    user_id: Identifier
    title: Text | None = None
    event_type: str = 'person_meeting'
    source: str = 'local_schedule'
    status: ScheduleStatus = 'active'
    people: list[Identifier] = Field(default_factory=list, max_length=100)
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    revision: int = Field(default=1, ge=1)
    reminder_generation: int = Field(default=1, ge=1)


class MemorySnapshot(_StrictModel):
    """Normalized memory input compatible with `cham.models.Memory`."""

    id: Identifier
    user_id: Identifier
    action: Text
    person_id: Identifier
    trigger_kind: str = 'person_meeting'
    prep_items: list[Text] = Field(default_factory=list, max_length=30)
    status: MemoryStatus = 'pending'
    revision: int = Field(default=1, ge=1)


class PriorReminderRecord(_StrictModel):
    """Previously issued/acknowledged/pending reminder record for dedupe & staleness checks."""

    user_id: Identifier
    context_id: Identifier
    generation: int = Field(ge=1)
    lead_minutes: int = Field(default=0, ge=0, le=10080)
    due_at: AwareDatetime | None = None
    status: PriorReminderStatus = 'delivered'


class LinkedMemoryItem(_StrictModel):
    memory_id: Identifier
    memory_revision: int = Field(ge=1)
    action: Text
    person_id: Identifier
    prep_items: list[Text] = Field(default_factory=list)


class ReminderCandidate(_StrictModel):
    user_id: Identifier
    context_id: Identifier
    context_revision: int = Field(ge=1)
    reminder_generation: int = Field(ge=1)
    title: Text
    people: list[Identifier] = Field(default_factory=list)
    starts_at: AwareDatetime
    remind_at: AwareDatetime
    lead_minutes: int = Field(ge=0)
    dedupe_key: Identifier
    linked_memories: list[LinkedMemoryItem] = Field(default_factory=list)
    channel_notice: str = '앱 내부 리마인더 후보 (실제 푸시/외부 알림 아님)'


class ExcludedSchedule(_StrictModel):
    context_id: Identifier
    reason: str


class StaleReminder(_StrictModel):
    context_id: Identifier
    generation: int = Field(ge=1)
    reason: str


class ReminderPlan(_StrictModel):
    evaluated_at: AwareDatetime
    user_id: Identifier
    candidates: list[ReminderCandidate] = Field(default_factory=list)
    excluded: list[ExcludedSchedule] = Field(default_factory=list)
    stale_reminders: list[StaleReminder] = Field(default_factory=list)


def make_dedupe_key(
    user_id: str,
    context_id: str,
    reminder_generation: int,
    lead_minutes: int,
) -> str:
    """Deterministic key identifying one reminder slot for a schedule generation."""
    return f'{user_id}:{context_id}:gen{reminder_generation}:lead{lead_minutes}'


def _coerce_principal(principal: Any) -> ReminderPrincipal:
    if isinstance(principal, ReminderPrincipal):
        return principal
    if isinstance(principal, str):
        return ReminderPrincipal(user_id=principal)
    if isinstance(principal, Mapping):
        return ReminderPrincipal(user_id=principal['user_id'])
    return ReminderPrincipal(user_id=getattr(principal, 'user_id'))


def _coerce_schedule(item: Any) -> ScheduleSnapshot:
    if isinstance(item, ScheduleSnapshot):
        return item
    if isinstance(item, Mapping):
        data = {
            'id': item['id'],
            'user_id': item['user_id'],
            'title': item.get('title'),
            'event_type': item.get('event_type', 'person_meeting'),
            'source': item.get('source', 'local_schedule'),
            'status': item.get('status', 'active'),
            'people': list(item.get('people', [])),
            'starts_at': item.get('starts_at'),
            'ends_at': item.get('ends_at'),
            'revision': item.get('revision', 1),
            'reminder_generation': item.get('reminder_generation', 1),
        }
        return ScheduleSnapshot.model_validate(data)
    return ScheduleSnapshot(
        id=getattr(item, 'id'),
        user_id=getattr(item, 'user_id'),
        title=getattr(item, 'title', None),
        event_type=getattr(item, 'event_type', 'person_meeting'),
        source=getattr(item, 'source', 'local_schedule'),
        status=getattr(item, 'status', 'active'),
        people=list(getattr(item, 'people', [])),
        starts_at=getattr(item, 'starts_at', None),
        ends_at=getattr(item, 'ends_at', None),
        revision=getattr(item, 'revision', 1),
        reminder_generation=getattr(item, 'reminder_generation', 1),
    )


def _coerce_memory(item: Any) -> MemorySnapshot:
    if isinstance(item, MemorySnapshot):
        return item
    if isinstance(item, Mapping):
        trigger = item.get('trigger')
        person_id = item.get('person_id')
        trigger_kind = item.get('trigger_kind', 'person_meeting')
        if person_id is None and isinstance(trigger, Mapping):
            person_id = trigger['person_id']
            trigger_kind = trigger.get('kind', trigger_kind)
        return MemorySnapshot(
            id=item['id'],
            user_id=item['user_id'],
            action=item['action'],
            person_id=person_id,
            trigger_kind=trigger_kind,
            prep_items=list(item.get('prep_items', [])),
            status=item.get('status', 'pending'),
            revision=item.get('revision', 1),
        )
    trigger = getattr(item, 'trigger', None)
    person_id = getattr(item, 'person_id', None) or getattr(trigger, 'person_id')
    trigger_kind = getattr(item, 'trigger_kind', None) or getattr(trigger, 'kind', 'person_meeting')
    return MemorySnapshot(
        id=getattr(item, 'id'),
        user_id=getattr(item, 'user_id'),
        action=getattr(item, 'action'),
        person_id=person_id,
        trigger_kind=trigger_kind,
        prep_items=list(getattr(item, 'prep_items', [])),
        status=getattr(item, 'status', 'pending'),
        revision=getattr(item, 'revision', 1),
    )


def _coerce_prior(item: Any) -> PriorReminderRecord:
    if isinstance(item, PriorReminderRecord):
        return item
    if isinstance(item, Mapping):
        return PriorReminderRecord.model_validate(dict(item))
    return PriorReminderRecord(
        user_id=getattr(item, 'user_id'),
        context_id=getattr(item, 'context_id'),
        generation=getattr(item, 'generation'),
        lead_minutes=getattr(item, 'lead_minutes', 0),
        due_at=getattr(item, 'due_at', None),
        status=getattr(item, 'status', 'delivered'),
    )


def compute_reminder_candidates(
    principal: ReminderPrincipal | Mapping[str, Any] | Any,
    schedules: Iterable[ScheduleSnapshot | Mapping[str, Any] | Any],
    *,
    now: datetime,
    memories: Iterable[MemorySnapshot | Mapping[str, Any] | Any] = (),
    prior_reminders: Iterable[PriorReminderRecord | Mapping[str, Any] | Any] = (),
    lead_minutes: int = 30,
    grace_minutes: int = 60,
    require_linked_memory: bool = False,
) -> ReminderPlan:
    """Compute due in-app reminder candidates for `principal` at injected `now`.

    Window rule:
    - For an active, time-specified `local_schedule` starting at `starts_at`:
      `remind_at = starts_at - timedelta(minutes=lead_minutes)`
      `expires_at = ends_at if ends_at is not None else starts_at + timedelta(minutes=grace_minutes)`
    - The schedule is due when `remind_at <= now < expires_at`.

    Staleness rule:
    - Any prior reminder owned by `principal` whose schedule was canceled/completed, has no
      `starts_at`, no longer exists, has a different `reminder_generation`, or whose `due_at`
      drifted from the current `remind_at` is reported in `stale_reminders` and never blocks
      the current generation's candidate.
    """
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError('aware_now_required')
    if isinstance(lead_minutes, bool) or lead_minutes < 0 or lead_minutes > 10080:
        raise ValueError('invalid_lead_minutes')
    if isinstance(grace_minutes, bool) or grace_minutes < 0 or grace_minutes > 10080:
        raise ValueError('invalid_grace_minutes')

    owner = _coerce_principal(principal)
    now_utc = now.astimezone(UTC)

    # 1. Scope & deduplicate schedules to `owner` (highest revision wins if duplicate id appears).
    owned_schedules: dict[str, ScheduleSnapshot] = {}
    for raw in schedules:
        sch = _coerce_schedule(raw)
        if sch.user_id != owner.user_id:
            continue
        prev = owned_schedules.get(sch.id)
        if prev is None or (sch.revision, sch.reminder_generation) > (prev.revision, prev.reminder_generation):
            owned_schedules[sch.id] = sch

    # 2. Scope & deduplicate pending memories to `owner`.
    owned_pending_memories: dict[str, MemorySnapshot] = {}
    for raw in memories:
        mem = _coerce_memory(raw)
        if mem.user_id != owner.user_id:
            continue
        if mem.status != 'pending':
            continue
        prev = owned_pending_memories.get(mem.id)
        if prev is None or mem.revision > prev.revision:
            owned_pending_memories[mem.id] = mem

    # 3. Inspect prior reminders strictly scoped to `owner`.
    #    Detect stale reminders (old generation, canceled/completed/missing schedule, or drifted time)
    #    and record active dedupe keys that suppress duplicate emission.
    suppressed_keys: set[str] = set()
    stale_reminders: list[StaleReminder] = []
    seen_stale: set[tuple[str, int, str]] = set()

    for raw in prior_reminders:
        rec = _coerce_prior(raw)
        if rec.user_id != owner.user_id:
            continue
        if rec.status == 'invalidated':
            continue
        sch = owned_schedules.get(rec.context_id)
        stale_reason: str | None = None
        if sch is None:
            stale_reason = 'schedule_missing'
        elif sch.status != 'active':
            stale_reason = f'schedule_{sch.status}'
        elif sch.starts_at is None:
            stale_reason = 'schedule_time_unset'
        elif rec.generation != sch.reminder_generation:
            stale_reason = 'stale_generation'
        elif rec.due_at is not None:
            expected_remind_at = sch.starts_at - timedelta(minutes=rec.lead_minutes)
            if rec.due_at != expected_remind_at and rec.due_at != sch.starts_at:
                stale_reason = 'stale_time'

        if stale_reason is not None:
            marker = (rec.context_id, rec.generation, stale_reason)
            if marker not in seen_stale:
                seen_stale.add(marker)
                stale_reminders.append(
                    StaleReminder(
                        context_id=rec.context_id,
                        generation=rec.generation,
                        reason=stale_reason,
                    )
                )
            continue

        # Valid, current-generation prior reminder (pending/delivered/acknowledged) suppresses duplicates.
        suppressed_keys.add(
            make_dedupe_key(owner.user_id, rec.context_id, rec.generation, rec.lead_minutes)
        )

    # 4. Evaluate each owned schedule deterministically.
    candidates: list[ReminderCandidate] = []
    excluded: list[ExcludedSchedule] = []
    emitted_keys: set[str] = set()

    sorted_schedules = sorted(
        owned_schedules.values(),
        key=lambda s: (s.starts_at is None, s.starts_at or datetime.max.replace(tzinfo=UTC), s.id),
    )

    for sch in sorted_schedules:
        if sch.source != 'local_schedule':
            excluded.append(ExcludedSchedule(context_id=sch.id, reason='unsupported_source'))
            continue
        if sch.status != 'active':
            excluded.append(ExcludedSchedule(context_id=sch.id, reason=f'schedule_{sch.status}'))
            continue
        if sch.starts_at is None:
            excluded.append(ExcludedSchedule(context_id=sch.id, reason='time_unspecified'))
            continue

        remind_at = sch.starts_at - timedelta(minutes=lead_minutes)
        expires_at = (
            sch.ends_at
            if sch.ends_at is not None
            else sch.starts_at + timedelta(minutes=grace_minutes)
        )

        if now_utc < remind_at:
            excluded.append(ExcludedSchedule(context_id=sch.id, reason='not_due_yet'))
            continue
        if now_utc >= expires_at:
            excluded.append(ExcludedSchedule(context_id=sch.id, reason='window_expired'))
            continue

        dedupe_key = make_dedupe_key(
            owner.user_id, sch.id, sch.reminder_generation, lead_minutes
        )
        if dedupe_key in suppressed_keys or dedupe_key in emitted_keys:
            excluded.append(ExcludedSchedule(context_id=sch.id, reason='already_reminded'))
            continue

        linked = [
            LinkedMemoryItem(
                memory_id=mem.id,
                memory_revision=mem.revision,
                action=mem.action,
                person_id=mem.person_id,
                prep_items=list(mem.prep_items),
            )
            for mem in sorted(owned_pending_memories.values(), key=lambda m: m.id)
            if mem.trigger_kind == sch.event_type and mem.person_id in sch.people
        ]

        if require_linked_memory and not linked:
            excluded.append(ExcludedSchedule(context_id=sch.id, reason='no_pending_memory'))
            continue

        emitted_keys.add(dedupe_key)
        title = sch.title or (', '.join(sch.people) + ' 약속' if sch.people else '약속')
        candidates.append(
            ReminderCandidate(
                user_id=owner.user_id,
                context_id=sch.id,
                context_revision=sch.revision,
                reminder_generation=sch.reminder_generation,
                title=title,
                people=list(sch.people),
                starts_at=sch.starts_at,
                remind_at=remind_at,
                lead_minutes=lead_minutes,
                dedupe_key=dedupe_key,
                linked_memories=linked,
            )
        )

    return ReminderPlan(
        evaluated_at=now_utc,
        user_id=owner.user_id,
        candidates=candidates,
        excluded=excluded,
        stale_reminders=stale_reminders,
    )
