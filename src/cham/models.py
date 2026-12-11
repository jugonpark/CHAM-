from datetime import UTC, date, datetime, time
from typing import Annotated, Literal

from pydantic import (AwareDatetime, BaseModel, ConfigDict, Field,
                      StringConstraints, field_validator, model_validator)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
MemoryStatus = Literal['pending', 'completed', 'canceled']
Outcome = Literal['completed', 'canceled']


class ChamError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Model(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', frozen=True,
                              revalidate_instances='always', hide_input_in_errors=True)

    @field_validator('*')
    @classmethod
    def utc_times(cls, value):
        return value.astimezone(UTC) if isinstance(value, datetime) and value.tzinfo else value


class Principal(Model):
    user_id: Annotated[str, StringConstraints(min_length=1, max_length=200)]

    @field_validator('user_id')
    @classmethod
    def exact_owner(cls, value):
        if value != value.strip():
            raise ValueError('invalid_principal')
        return value


class Trigger(Model):
    kind: Literal['person_meeting']
    person_id: Identifier


class MemoryDraft(Model):
    action: Text
    trigger: Trigger
    prep_items: list[Text] = Field(default_factory=list, max_length=30)
    deadline: AwareDatetime | None = None
    confirmed: bool = False


class ContextInput(Model):
    event_type: Literal['person_meeting', 'location_visit']
    people: list[Identifier] = Field(default_factory=list, max_length=100)
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    observed_at: AwareDatetime
    source: Literal['sample', 'local_schedule'] = 'sample'
    title: Text | None = None
    scheduled_date: date | None = None
    timezone: Literal['Asia/Seoul'] = 'Asia/Seoul'
    reminder_generation: int = Field(default=1, ge=1)

    @model_validator(mode='after')
    def valid_interval(self):
        if self.starts_at and self.ends_at and self.ends_at < self.starts_at:
            raise ValueError('invalid_interval')
        return self


class ScheduleInput(Model):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    scheduled_date: date
    start_time: time | None = None
    people: list[Identifier] = Field(default_factory=list, max_length=1)

    @field_validator('start_time')
    @classmethod
    def local_time_only(cls, value):
        if value is not None and value.tzinfo is not None:
            raise ValueError('local_kst_time_required')
        if value is not None and (value.second or value.microsecond):
            raise ValueError('minute_precision_required')
        return value


class InAppNotice(Model):
    id: Identifier
    user_id: Identifier
    context_id: Identifier
    generation: int
    due_at: AwareDatetime
    status: Literal['pending','acknowledged','invalidated']
    created_at: AwareDatetime
    acknowledged_at: AwareDatetime | None
    title: Text
    scheduled_date: date


class Memory(Model):
    id: Identifier
    user_id: Identifier
    action: Text
    trigger: Trigger
    prep_items: list[Text]
    deadline: AwareDatetime | None
    confirmation_state: Literal['confirmed'] = 'confirmed'
    status: MemoryStatus
    revision: int = Field(ge=1)
    completed_at: AwareDatetime | None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class ContextEvent(ContextInput):
    id: Identifier
    user_id: Identifier
    status: Literal['active', 'canceled']
    revision: int = Field(ge=1)


class SaveResult(Model):
    memory: Memory
    saved: bool


class Candidate(Model):
    memory_id: Identifier
    memory_revision: int
    context_id: Identifier
    context_revision: int
    evidence: list[Text]
    prep_items: list[Text]


class MatchDecision(Model):
    matched: bool
    evidence: list[Text] = Field(default_factory=list)
    suppression_reason: str | None = None


class Suppressed(Model):
    memory_id: Identifier
    reason: Text


class MatchResult(Model):
    candidates: list[Candidate]
    suppressed: list[Suppressed]


class Request(Model):
    request_id: Identifier


class Resolution(Model):
    outcome: Outcome
    reason: Text
    expected_revision: int = Field(ge=1)


class Revision(Model):
    expected_revision: int = Field(ge=1)


class MemoryFilter(Model):
    status: MemoryStatus = 'pending'
