"""Phase 1B local application workflow wrapping the core MemoryService.

Enforces:
- Extraction is read-only; saving requires explicit user confirmation (`approved=True`).
- Rejection (`approved=False`) performs zero writes.
- Every context match clearly labels itself as a local input event (NOT a real push
  notification) and explains WHY the memory is surfaced now.
- Preserves core MemoryService user isolation (`Principal`) and idempotency (`request_id`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, Field

from .grounding import ExtractionProposal, ProposedMemory
from .korean_extractor import KST, KoreanRuleExtractor, UtteranceExtractor
from .models import (
    ContextEvent,
    ContextInput,
    Memory,
    MemoryDraft,
    Model,
    Principal,
    Text,
    Trigger,
)
from .service import MemoryService

LOCAL_EVENT_NOTICE = '로컬 입력 이벤트 (실제 푸시/외부 알림 아님)'


class ConfirmSaveOutcome(Model):
    saved: bool
    status: Literal['saved', 'rejected']
    memory: Memory | None = None
    message: Text


class OpportunityExplanation(Model):
    memory_id: Text
    memory_revision: int
    action: Text
    prep_items: list[Text] = Field(default_factory=list)
    why_now: list[Text] = Field(min_length=1)
    context_id: Text
    context_revision: int
    channel_notice: Text = LOCAL_EVENT_NOTICE


class LocalMeetingOutcome(Model):
    context: ContextEvent
    channel_notice: Text = LOCAL_EVENT_NOTICE
    opportunities: list[OpportunityExplanation] = Field(default_factory=list)
    suppressed_count: int = Field(ge=0)


class ChamLocalApp:
    """Thin Phase 1B orchestration facade over the existing MemoryService."""

    def __init__(
        self,
        service: MemoryService,
        extractor: UtteranceExtractor | None = None,
    ) -> None:
        self.service = service
        self.extractor: UtteranceExtractor = extractor or KoreanRuleExtractor()

    def propose_from_text(
        self,
        utterance: str,
        reference_time: datetime | None = None,
    ) -> ExtractionProposal:
        ref = reference_time if reference_time is not None else self.service.clock()
        return self.extractor.propose(utterance, ref)

    def confirm_and_save(
        self,
        principal: Principal,
        proposal: ProposedMemory,
        *,
        approved: bool,
        request_id: str,
        edited_action: str | None = None,
        edited_person_id: str | None = None,
        edited_prep_items: list[str] | None = None,
        edited_deadline: datetime | None = None,
        clear_deadline: bool = False,
    ) -> ConfirmSaveOutcome:
        if not approved:
            return ConfirmSaveOutcome(
                saved=False,
                status='rejected',
                memory=None,
                message='사용자 확인 거절로 기억을 저장하지 않았습니다.',
            )

        action = edited_action if edited_action is not None else proposal.draft.action
        person_id = (
            edited_person_id
            if edited_person_id is not None
            else proposal.draft.trigger.person_id
        )
        prep_items = (
            edited_prep_items
            if edited_prep_items is not None
            else list(proposal.draft.prep_items)
        )
        if clear_deadline:
            deadline = None
        elif edited_deadline is not None:
            deadline = edited_deadline
        else:
            deadline = proposal.draft.deadline

        confirmed_draft = MemoryDraft(
            action=action,
            trigger=Trigger(kind='person_meeting', person_id=person_id),
            prep_items=prep_items,
            deadline=deadline,
            confirmed=True,
        )
        result = self.service.save_memory(principal, confirmed_draft, request_id)
        return ConfirmSaveOutcome(
            saved=result.saved,
            status='saved',
            memory=result.memory,
            message=f"사용자 명시 확인 후 저장 완료 (id={result.memory.id}, rev={result.memory.revision}).",
        )

    def record_local_meeting(
        self,
        principal: Principal,
        *,
        people: list[str],
        starts_at: AwareDatetime | None,
        ends_at: AwareDatetime | None,
        request_id: str,
        observed_at: AwareDatetime | None = None,
    ) -> LocalMeetingOutcome:
        obs = observed_at if observed_at is not None else self.service.clock()
        context = self.service.record_context(
            principal,
            ContextInput(
                event_type='person_meeting',
                people=people,
                starts_at=starts_at,
                ends_at=ends_at,
                observed_at=obs,
            ),
            request_id,
        )
        return self.inspect_local_meeting(principal, context)

    def inspect_local_meeting(
        self,
        principal: Principal,
        context: ContextEvent,
    ) -> LocalMeetingOutcome:
        match_result = self.service.find_opportunities(principal, context.id)
        pending_by_id = {
            m.id: m for m in self.service.list_memories(principal, status='pending')
        }
        explanations: list[OpportunityExplanation] = []
        for cand in match_result.candidates:
            mem = pending_by_id.get(cand.memory_id)
            action = mem.action if mem else cand.memory_id
            why_now = list(cand.evidence)
            if context.starts_at is not None:
                kst_start = context.starts_at.astimezone(KST).strftime('%Y-%m-%d %H:%M KST')
                why_now.append(f'예정된 로컬 만남 시각: {kst_start}')
            if cand.prep_items:
                why_now.append(f"준비물 확인: {', '.join(cand.prep_items)}")
            why_now.append(f'채널 구분: {LOCAL_EVENT_NOTICE}')
            explanations.append(
                OpportunityExplanation(
                    memory_id=cand.memory_id,
                    memory_revision=cand.memory_revision,
                    action=action,
                    prep_items=list(cand.prep_items),
                    why_now=why_now,
                    context_id=cand.context_id,
                    context_revision=cand.context_revision,
                    channel_notice=LOCAL_EVENT_NOTICE,
                )
            )
        return LocalMeetingOutcome(
            context=context,
            channel_notice=LOCAL_EVENT_NOTICE,
            opportunities=explanations,
            suppressed_count=len(match_result.suppressed),
        )

    def cancel_local_meeting(
        self,
        principal: Principal,
        context_id: str,
        expected_revision: int,
        request_id: str,
    ) -> ContextEvent:
        return self.service.cancel_context(principal, context_id, expected_revision, request_id)

    def complete_memory(
        self,
        principal: Principal,
        memory_id: str,
        expected_revision: int,
        request_id: str,
        reason: str = '사용자 완료 확인',
    ) -> Memory:
        return self.service.resolve_memory(
            principal,
            memory_id,
            'completed',
            reason,
            expected_revision,
            request_id,
        )
