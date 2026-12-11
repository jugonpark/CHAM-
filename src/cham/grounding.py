"""Source-text grounding and proposal models for Phase 1B.

Inspired conceptually by Google LangExtract's CharInterval/Extraction separation
(Apache-2.0, design reference only — zero external code copied, zero LLM dependency).
Every proposed memory keeps `draft.confirmed = False` so extraction alone can never
mutate persistent storage.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from .models import MemoryDraft, Model, Text

EvidenceField = Literal['action', 'person', 'deadline', 'prep_item', 'correction']
DateStatus = Literal['resolved', 'undecided', 'corrected']
ClarificationKind = Literal[
    'ambiguous_person',
    'hypothetical',
    'negation',
    'unsupported',
    'ambiguous_date',
]


class SourceSpan(Model):
    """Exact character slice inside the user's original utterance."""

    text: Text
    start: int = Field(ge=0)
    end: int = Field(ge=1)

    @model_validator(mode='after')
    def valid_bounds(self):
        if self.end <= self.start:
            raise ValueError('invalid_span_bounds')
        if self.end - self.start != len(self.text):
            raise ValueError('span_length_mismatch')
        return self


class FieldEvidence(Model):
    """Links an extracted field back to the exact source span."""

    field: EvidenceField
    value: Text
    span: SourceSpan
    note: Text | None = None


class ProposedMemory(Model):
    """Unconfirmed memory draft paired with source-text grounding."""

    draft: MemoryDraft
    evidence: list[FieldEvidence] = Field(min_length=1)
    source_utterance: Text
    date_status: DateStatus = 'undecided'
    has_explicit_time: bool = False

    @model_validator(mode='after')
    def must_be_unconfirmed_and_grounded(self):
        if self.draft.confirmed:
            raise ValueError('proposal_must_not_be_confirmed')
        for item in self.evidence:
            sliced = self.source_utterance[item.span.start:item.span.end]
            if sliced != item.span.text:
                raise ValueError('evidence_span_mismatch')
        return self


class ClarificationItem(Model):
    """Question or abstention reason when extraction cannot safely produce a draft."""

    kind: ClarificationKind
    message: Text
    span: SourceSpan | None = None


class ExtractionProposal(Model):
    """Read-only result of proposing memories from a single utterance."""

    utterance: Text
    reference_time: AwareDatetime
    proposals: list[ProposedMemory] = Field(default_factory=list)
    clarifications: list[ClarificationItem] = Field(default_factory=list)
    abstained: bool = False
    reason: Text | None = None
