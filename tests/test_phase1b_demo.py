from datetime import datetime

import pytest
from pydantic import ValidationError

from cham.cli_demo import main as cli_main
from cham.grounding import ExtractionProposal, FieldEvidence, ProposedMemory, SourceSpan
from cham.korean_extractor import KST, KoreanRuleExtractor
from cham.models import ChamError, MemoryDraft, Principal, Trigger
from cham.service import MemoryService
from cham.workflow import LOCAL_EVENT_NOTICE, ChamLocalApp


REF_NOW = datetime(2026, 12, 9, 10, 0, tzinfo=KST)  # 2026-12-09 (Wed) 10:00 KST


@pytest.fixture
def local_app(tmp_path):
    service = MemoryService(tmp_path / 'phase1b.sqlite3', clock=lambda: REF_NOW)
    return ChamLocalApp(service), service


def test_full_demo_lifecycle_with_grounding_cancel_rematch_and_complete(local_app):
    app, service = local_app
    user_a = Principal(user_id='user-a')

    # 1. Extract grounded, unconfirmed draft (no DB write)
    utterance = '민수 만나면 책 돌려줘야지'
    proposal = app.propose_from_text(utterance, REF_NOW)
    assert not proposal.abstained
    assert len(proposal.proposals) == 1
    assert service.list_memories(user_a) == []

    item = proposal.proposals[0]
    assert item.draft.confirmed is False
    assert item.draft.action == '책 돌려주기'
    assert item.draft.trigger.kind == 'person_meeting'
    assert item.draft.trigger.person_id == '민수'
    assert item.draft.prep_items == ['책']
    assert item.draft.deadline is None
    assert item.date_status == 'undecided'

    # Verify every evidence span matches the exact slice of the original utterance
    fields = {ev.field: ev for ev in item.evidence}
    assert {'person', 'action', 'prep_item'} <= set(fields)
    for ev in item.evidence:
        assert utterance[ev.span.start:ev.span.end] == ev.span.text

    # 2. Explicit user confirm (with optional edit) -> save
    saved = app.confirm_and_save(
        user_a,
        item,
        approved=True,
        edited_action='빌린 책 돌려주기',
        request_id='p1b-save-1',
    )
    assert saved.saved is True
    assert saved.status == 'saved'
    mem = saved.memory
    assert mem is not None
    assert mem.action == '빌린 책 돌려주기'
    assert mem.deadline is None
    assert mem.revision == 1

    # 3. Record local meeting event -> matched with why-now explanation & local notice
    m1 = app.record_local_meeting(
        user_a,
        people=['민수'],
        starts_at=datetime(2026, 12, 10, 12, 0, tzinfo=KST),
        ends_at=datetime(2026, 12, 10, 13, 0, tzinfo=KST),
        request_id='p1b-ctx-1',
    )
    assert m1.channel_notice == LOCAL_EVENT_NOTICE
    assert len(m1.opportunities) == 1
    opp = m1.opportunities[0]
    assert opp.memory_id == mem.id
    assert any('민수' in line for line in opp.why_now)
    assert any('2026-12-10 12:00 KST' in line for line in opp.why_now)
    assert any(LOCAL_EVENT_NOTICE in line for line in opp.why_now)

    # 4. Cancel meeting -> memory stays pending with same id & revision
    canceled = app.cancel_local_meeting(user_a, m1.context.id, m1.context.revision, 'p1b-cancel-1')
    assert canceled.status == 'canceled'
    still_pending = service.list_memories(user_a, status='pending')
    assert len(still_pending) == 1
    assert still_pending[0].id == mem.id
    assert still_pending[0].revision == 1

    # 5. New meeting with Minsu -> re-matches the EXACT same memory
    m2 = app.record_local_meeting(
        user_a,
        people=['민수'],
        starts_at=datetime(2026, 12, 11, 15, 0, tzinfo=KST),
        ends_at=datetime(2026, 12, 11, 16, 0, tzinfo=KST),
        request_id='p1b-ctx-2',
    )
    assert len(m2.opportunities) == 1
    assert m2.opportunities[0].memory_id == mem.id

    # 6. Complete memory -> no re-exposure on re-inspection
    completed = app.complete_memory(user_a, mem.id, mem.revision, 'p1b-done-1')
    assert completed.status == 'completed'
    assert completed.revision == 2
    after_done = app.inspect_local_meeting(user_a, m2.context)
    assert after_done.opportunities == []
    assert after_done.suppressed_count == 1


def test_date_correction_and_asia_seoul_reference_time():
    extractor = KoreanRuleExtractor()
    # Reference: 2026-12-09 (Wed) 10:00 KST -> next Tuesday is 2026-12-15
    utterance = '월요일 아니 화요일에 민수 만나면 책 돌려줘야지'
    prop = extractor.propose(utterance, REF_NOW)
    assert not prop.abstained
    assert len(prop.proposals) == 1
    item = prop.proposals[0]
    assert item.date_status == 'corrected'
    assert item.draft.deadline is not None
    kst_deadline = item.draft.deadline.astimezone(KST)
    assert (kst_deadline.year, kst_deadline.month, kst_deadline.day, kst_deadline.hour) == (2026, 12, 15, 9)
    assert any(ev.field == 'correction' and '월요일 -> 화요일' in ev.value for ev in item.evidence)

    # Correction with explicit time
    utterance_time = '월요일 말고 화요일 오후 3시 반에 민수 만나면 책 돌려줘야지'
    prop_time = extractor.propose(utterance_time, REF_NOW)
    kst_time = prop_time.proposals[0].draft.deadline.astimezone(KST)
    assert (kst_time.year, kst_time.month, kst_time.day, kst_time.hour, kst_time.minute) == (2026, 12, 15, 15, 30)


@pytest.mark.parametrize(
    'utterance',
    [
        '다음에 민수 만나면 책 돌려줘야지',
        '언젠가 민수 만나면 책 돌려줘야지',
        '민수 만나면 책 돌려줘야지',
    ],
)
def test_undecided_date_stays_null(utterance):
    extractor = KoreanRuleExtractor()
    prop = extractor.propose(utterance, REF_NOW)
    assert not prop.abstained
    assert prop.proposals[0].draft.deadline is None
    assert prop.proposals[0].date_status == 'undecided'


@pytest.mark.parametrize(
    ('utterance', 'expected_kind'),
    [
        ('그 친구 만나면 책 돌려줘야지', 'ambiguous_person'),
        ('선배 만나면 서류 전해줘야지', 'ambiguous_person'),
        ('만약 시간이 남으면 민수 만나면 책 돌려줘야지', 'hypothetical'),
        ('혹시 민수 만나면 책 돌려줘야지', 'hypothetical'),
        ('민수 만나도 책 안 돌려줘도 돼', 'negation'),
        ('민수 만나면 책 주지 마', 'negation'),
        ('마트 가면 샴푸 사야지', 'unsupported'),
        ('시험 끝나면 운동할 거야', 'unsupported'),
        ('오늘 날씨 좋다', 'unsupported'),
    ],
)
def test_edge_cases_abstain_with_clarification_and_never_produce_draft(utterance, expected_kind):
    extractor = KoreanRuleExtractor()
    prop = extractor.propose(utterance, REF_NOW)
    assert prop.abstained is True
    assert prop.proposals == []
    assert any(c.kind == expected_kind for c in prop.clarifications)


def test_confirmation_rejection_never_writes_to_db(local_app):
    app, service = local_app
    user_a = Principal(user_id='user-a')
    prop = app.propose_from_text('민수 만나면 책 돌려줘야지', REF_NOW)

    outcome = app.confirm_and_save(
        user_a,
        prop.proposals[0],
        approved=False,
        request_id='p1b-reject-1',
    )
    assert outcome.saved is False
    assert outcome.status == 'rejected'
    assert outcome.memory is None
    assert service.list_memories(user_a) == []


def test_proposal_model_forbids_pre_confirmed_draft():
    utterance = '민수 만나면 책 돌려줘야지'
    with pytest.raises(ValidationError):
        ProposedMemory(
            draft=MemoryDraft(
                action='책 돌려주기',
                trigger=Trigger(kind='person_meeting', person_id='민수'),
                confirmed=True,
            ),
            evidence=[
                FieldEvidence(
                    field='person',
                    value='민수',
                    span=SourceSpan(text='민수', start=0, end=2),
                )
            ],
            source_utterance=utterance,
        )


def test_user_isolation_and_idempotency_through_local_app(local_app):
    app, service = local_app
    user_a = Principal(user_id='user-a')
    user_b = Principal(user_id='user-b')

    prop = app.propose_from_text('민수 만나면 책 돌려줘야지', REF_NOW)
    first = app.confirm_and_save(user_a, prop.proposals[0], approved=True, request_id='same-req')
    replay = app.confirm_and_save(user_a, prop.proposals[0], approved=True, request_id='same-req')
    assert first.memory.id == replay.memory.id
    assert len(service.list_memories(user_a)) == 1

    # Same request_id with different edited payload -> idempotency_conflict
    with pytest.raises(ChamError) as conflict:
        app.confirm_and_save(
            user_a,
            prop.proposals[0],
            approved=True,
            edited_action='다른 책 돌려주기',
            request_id='same-req',
        )
    assert conflict.value.code == 'idempotency_conflict'

    # User B cannot access User A's context or memory
    meeting = app.record_local_meeting(
        user_a,
        people=['민수'],
        starts_at=datetime(2026, 12, 10, 12, 0, tzinfo=KST),
        ends_at=datetime(2026, 12, 10, 13, 0, tzinfo=KST),
        request_id='ctx-a-1',
    )
    with pytest.raises(ChamError) as not_found:
        app.inspect_local_meeting(user_b, meeting.context)
    assert not_found.value.code == 'not_found'


def test_replaceable_extractor_adapter(tmp_path):
    class StubExtractor:
        def propose(self, utterance: str, reference_time: datetime) -> ExtractionProposal:
            return ExtractionProposal(
                utterance=utterance,
                reference_time=reference_time,
                abstained=True,
                reason='stub_abstain',
            )

    service = MemoryService(tmp_path / 'stub.sqlite3', clock=lambda: REF_NOW)
    app = ChamLocalApp(service, extractor=StubExtractor())
    res = app.propose_from_text('민수 만나면 책 돌려줘야지')
    assert res.abstained is True
    assert res.reason == 'stub_abstain'


def test_cli_scripted_demo_runs_cleanly(tmp_path, capsys):
    db_file = tmp_path / 'cli_demo.sqlite3'
    rc = cli_main(['--scripted-demo', '--db-path', str(db_file)])
    assert rc == 0
    out = capsys.readouterr().out
    assert '로컬 입력 이벤트 (실제 푸시/외부 알림 아님)' in out
    assert '원문 근거(source grounding)' in out
    assert '재매칭 성공' in out
    assert '재노출 없음' in out
    assert 'user-b의 user-a 이벤트 조회 -> 차단됨 (error=not_found)' in out
