from datetime import datetime

import pytest

from cham.korean_extractor import KST, KoreanRuleExtractor
from cham.models import Principal
from cham.service import MemoryService
from cham.workflow import ChamLocalApp


REF_NOW = datetime(2026, 12, 10, 10, 0, tzinfo=KST)


def test_dative_person_before_time_word_extracts_minji_not_daeume_and_keeps_deadline_null(tmp_path):
    """Bug 1: '민지한테 다음에 만나면 우산 돌려줘야지' -> person='민지' [0:2], deadline=None, 0 writes."""
    service = MemoryService(tmp_path / 'p2e_minji.sqlite3', clock=lambda: REF_NOW)
    app = ChamLocalApp(service)
    user = Principal(user_id='user-a')

    utterance = '민지한테 다음에 만나면 우산 돌려줘야지'
    prop = app.propose_from_text(utterance, REF_NOW)
    assert prop.abstained is False
    assert len(prop.proposals) == 1
    assert service.list_memories(user) == []

    item = prop.proposals[0]
    assert item.draft.confirmed is False
    assert item.draft.trigger.person_id == '민지'
    assert item.draft.action == '우산 돌려주기'
    assert item.draft.prep_items == ['우산']
    assert item.draft.deadline is None
    assert item.date_status == 'undecided'

    person_ev = next(ev for ev in item.evidence if ev.field == 'person')
    assert person_ev.value == '민지'
    assert person_ev.span.text == '민지'
    assert utterance[person_ev.span.start:person_ev.span.end] == '민지'


def test_mannal_ttae_extracts_person_meeting_trigger():
    """Bug 2: '민수 만날 때 우산 챙겨야지' -> person='민수', action='우산 챙기기', prep=['우산']."""
    extractor = KoreanRuleExtractor()
    utterance = '민수 만날 때 우산 챙겨야지'
    prop = extractor.propose(utterance, REF_NOW)
    assert prop.abstained is False
    assert len(prop.proposals) == 1

    item = prop.proposals[0]
    assert item.draft.confirmed is False
    assert item.draft.trigger.kind == 'person_meeting'
    assert item.draft.trigger.person_id == '민수'
    assert item.draft.action == '우산 챙기기'
    assert item.draft.prep_items == ['우산']
    assert item.draft.deadline is None
    assert item.date_status == 'undecided'

    person_ev = next(ev for ev in item.evidence if ev.field == 'person')
    assert utterance[person_ev.span.start:person_ev.span.end] == '민수'


def test_existing_minsu_rang_mannamyeon_still_works():
    extractor = KoreanRuleExtractor()
    utterance = '민수랑 만나면 책 돌려줘야지'
    prop = extractor.propose(utterance, REF_NOW)
    assert prop.abstained is False
    item = prop.proposals[0]
    assert item.draft.trigger.person_id == '민수'
    assert item.draft.action == '책 돌려주기'
    assert item.draft.prep_items == ['책']
    assert item.draft.deadline is None


@pytest.mark.parametrize(
    ('utterance', 'expected_kind'),
    [
        ('다음에 만나면 우산 돌려줘야지', 'ambiguous_person'),
        ('내일 만나면 우산 돌려줘야지', 'ambiguous_person'),
        ('그 친구 만날 때 우산 챙겨야지', 'ambiguous_person'),
        ('민수랑 민지 만나면 책 돌려줘야지', 'ambiguous_person'),
        ('민수 만날 때 우산 안 챙겨도 돼', 'negation'),
        ('마트 가면 샴푸 사야지', 'unsupported'),
    ],
)
def test_time_only_ambiguous_multi_person_negation_and_location_abstain(utterance, expected_kind):
    extractor = KoreanRuleExtractor()
    prop = extractor.propose(utterance, REF_NOW)
    assert prop.abstained is True
    assert prop.proposals == []
    assert any(c.kind == expected_kind for c in prop.clarifications)
