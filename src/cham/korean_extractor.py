"""Constrained, external-API-free Korean rule-based extractor and replaceable adapter.

Design principles:
- Replaceable input adapter (`UtteranceExtractor` Protocol) so an LLM/MCP extractor
  can later replace or augment `KoreanRuleExtractor` without touching core storage.
- Reference-time & `Asia/Seoul` deterministic date resolution + Korean self-correction
  (e.g., '월요일 아니 화요일', '월요일 말고 화요일').
- Precision over over-triggering: ambiguous people, hypotheticals, negations, and
  unsupported trigger kinds abstain or ask a clarification question instead of
  fabricating a draft.
- Proposals ALWAYS emit `confirmed=False`.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from .grounding import (
    ClarificationItem,
    DateStatus,
    ExtractionProposal,
    FieldEvidence,
    ProposedMemory,
    SourceSpan,
)
from .models import MemoryDraft, Trigger

KST = ZoneInfo('Asia/Seoul')

_WEEKDAY_MAP: dict[str, int] = {
    '월요일': 0,
    '화요일': 1,
    '수요일': 2,
    '목요일': 3,
    '금요일': 4,
    '토요일': 5,
    '일요일': 6,
}

_RELATIVE_DAY_OFFSETS: dict[str, int] = {
    '오늘': 0,
    '내일': 1,
    '모레': 2,
}

_NEGATION_RE = re.compile(
    r'(?:안\s*(?:돌려줘도|줘도|해도|가도|갈|할|살|만날|보낼)|'
    r'안\s*[가-힣]+도\s*돼|'
    r'[가-힣]+지\s*(?:마|말|않)|'
    r'안\s*해도\s*돼|필요\s*없어|취소할게|안\s*할래|안\s*할\s*거야)'
)

_HYPOTHETICAL_RE = re.compile(
    r'(?:만약|혹시|시간(?:이)?\s*(?:남으면|되면)|여유(?:가)?\s*(?:있으면|되면)|'
    r'생각\s*나면|기분\s*내키면|가능하면|할\s*수도)'
)

_MEETING_VERB_PATTERN = r'(?:만나(?:면|서|게\s*되면|거든|자마자)|만날\s*때)'

_AMBIGUOUS_PERSON_RE = re.compile(
    rf'(?<![가-힣])(그\s*친구|그\s*사람|그\s*애|걔|얘|누구|친구|동료|선배|후배|팀원|상사|교수님|선생님)'
    rf'(?:을|를|이랑|랑|하고|과|와|한테|에게)?\s*(?:(?:다음에|나중에|언젠가|오늘|내일|모레)\s+)?{_MEETING_VERB_PATTERN}'
)

_MEETING_CLAUSE_RE = re.compile(_MEETING_VERB_PATTERN)

_DIRECT_PERSON_TAIL_RE = re.compile(
    r'(?<![가-힣])([가-힣]{2,4}?)(?:을|를|이랑|랑|하고|과|와)?\s*$'
)

_MULTI_PERSON_TAIL_RE = re.compile(
    r'(?<![가-힣])([가-힣]{2,4}?)(?:이랑|랑|하고|와|과|,)\s*([가-힣]{2,4}?)(?:을|를|이랑|랑|하고|과|와)?\s*$'
)

_PARTICLE_PERSON_RE = re.compile(
    r'(?<![가-힣])([가-힣]{2,4}?)(?:한테|에게|께|이랑|랑|하고)'
)

_DATE_TOKEN_PATTERN = (
    r'(?:(?:이번\s*주|다음\s*주)\s*)?(?:월요일|화요일|수요일|목요일|금요일|토요일|일요일)'
    r'|오늘|내일|모레'
)

_CORRECTION_RE = re.compile(
    rf'(?P<from>{_DATE_TOKEN_PATTERN})\s*(?:은|는|이|가|에)?\s*'
    rf'(?:아니(?:라|고)?|말고|대신(?:에)?)\s*'
    rf'(?P<to>{_DATE_TOKEN_PATTERN})'
)

_SINGLE_DATE_RE = re.compile(rf'(?P<token>{_DATE_TOKEN_PATTERN})')

_TIME_RE = re.compile(
    r'(?:(?P<ampm>오전|오후|아침|점심|저녁|밤)\s*)?(?P<hour>\d{1,2})시(?:\s*(?:(?P<half>반)|(?P<minute>\d{1,2})분))?'
)

_UNDECIDED_DATE_RE = re.compile(r'(?:다음에|언젠가|나중에|추후에|조만간)')

_KNOWN_PREP_ITEMS: tuple[str, ...] = (
    '책', '노트북', '충전기', '우산', '서류', '열쇠', '선물', '지갑', '카드', '신분증', '이어폰', '여권',
)

_NON_PERSON_PREFIXES = frozenset({
    '오늘', '내일', '모레', '다음', '다음에', '이번', '주말', '주말에',
    '나중', '나중에', '언젠', '언젠가', '조만간', '추후', '추후에',
    '이따', '이따가', '그때', '잠시', '오전', '오후', '아침', '점심', '저녁', '밤',
    '이번주', '다음주',
    '월요일', '화요일', '수요일', '목요일', '금요일', '토요일', '일요일',
    '학교', '회사', '마트', '카페', '병원', '집', '만약', '혹시',
    '여기', '거기', '저기', '우연히', '다시', '먼저', '같이', '함께', '따로',
})

_NON_PERSON_SUFFIX_WORDS = frozenset({'친구', '사람', '동료', '선배', '후배', '누구', '팀원', '상사', '교수', '선생'})


def _is_non_person_token(word: str) -> bool:
    if word in _NON_PERSON_PREFIXES or word in _NON_PERSON_SUFFIX_WORDS:
        return True
    if word.endswith(('에', '은', '는', '도', '쯤')) and word[:-1] in _NON_PERSON_PREFIXES:
        return True
    if _UNDECIDED_DATE_RE.fullmatch(word) or _SINGLE_DATE_RE.fullmatch(word):
        return True
    return False


def _extract_single_person_before_meeting(prefix: str) -> tuple[str, str | None, tuple[int, int] | None]:
    """Return ('ok'|'multi'|'missing', person_name, (start, end)) for a single concrete person."""
    multi = _MULTI_PERSON_TAIL_RE.search(prefix)
    if multi:
        first, second = multi.group(1), multi.group(2)
        if not _is_non_person_token(first) and not _is_non_person_token(second):
            return 'multi', None, None

    direct = _DIRECT_PERSON_TAIL_RE.search(prefix)
    if direct:
        name = direct.group(1)
        if not _is_non_person_token(name):
            return 'ok', name, (direct.start(1), direct.end(1))

    particle_candidates: list[tuple[str, tuple[int, int]]] = []
    for match in _PARTICLE_PERSON_RE.finditer(prefix):
        name = match.group(1)
        if _is_non_person_token(name):
            continue
        particle_candidates.append((name, (match.start(1), match.end(1))))

    if len(particle_candidates) == 1:
        name, span_bounds = particle_candidates[0]
        return 'ok', name, span_bounds
    if len(particle_candidates) >= 2:
        return 'multi', None, None
    return 'missing', None, None


class UtteranceExtractor(Protocol):
    """Replaceable input adapter contract for CHAM memory proposals."""

    def propose(self, utterance: str, reference_time: datetime) -> ExtractionProposal:
        ...


def _make_span(utterance: str, start: int, end: int) -> SourceSpan:
    return SourceSpan(text=utterance[start:end], start=start, end=end)


def _resolve_date_token(token: str, ref_kst: datetime) -> datetime:
    cleaned = re.sub(r'\s+', ' ', token.strip())
    if cleaned in _RELATIVE_DAY_OFFSETS:
        target = ref_kst + timedelta(days=_RELATIVE_DAY_OFFSETS[cleaned])
        return target.replace(hour=9, minute=0, second=0, microsecond=0)

    next_week = cleaned.startswith('다음 주')
    this_week = cleaned.startswith('이번 주')
    weekday_str = cleaned.replace('다음 주', '').replace('이번 주', '').strip()
    target_wd = _WEEKDAY_MAP[weekday_str]
    current_wd = ref_kst.weekday()

    if next_week:
        # Next calendar week (Monday-start): days until next Monday + target weekday
        days_to_next_monday = 7 - current_wd
        delta_days = days_to_next_monday + target_wd
    elif this_week:
        delta_days = target_wd - current_wd
    else:
        delta_days = (target_wd - current_wd) % 7
        if delta_days == 0:
            delta_days = 7

    target = ref_kst + timedelta(days=delta_days)
    return target.replace(hour=9, minute=0, second=0, microsecond=0)


def _apply_optional_time(base_kst: datetime, utterance: str, search_from: int) -> tuple[datetime, int | None]:
    tail = utterance[search_from:]
    match = _TIME_RE.search(tail)
    if not match:
        return base_kst, None
    hour = int(match.group('hour'))
    ampm = match.group('ampm')
    if ampm in {'오후', '저녁', '밤'} and 1 <= hour < 12:
        hour += 12
    elif ampm in {'오전', '아침'} and hour == 12:
        hour = 0
    minute = 30 if match.group('half') else (int(match.group('minute')) if match.group('minute') else 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return base_kst, None
    return base_kst.replace(hour=hour, minute=minute, second=0, microsecond=0), search_from + match.end()


def _normalize_action(raw_action: str) -> str:
    text = raw_action.strip().rstrip('.!?~')
    replacements = (
        (r'돌려줘야지$', '돌려주기'),
        (r'돌려줘야\s*해$', '돌려주기'),
        (r'돌려줄게$', '돌려주기'),
        (r'돌려주자$', '돌려주기'),
        (r'전해줘야지$', '전해주기'),
        (r'전해줘야\s*해$', '전해주기'),
        (r'건네줘야지$', '건네주기'),
        (r'줘야지$', '주기'),
        (r'줘야\s*해$', '주기'),
        (r'챙겨야지$', '챙기기'),
        (r'챙겨야\s*해$', '챙기기'),
        (r'사야지$', '사기'),
        (r'사야\s*해$', '사기'),
        (r'물어봐야지$', '물어보기'),
        (r'물어봐야\s*해$', '물어보기'),
        (r'확인해야지$', '확인하기'),
        (r'확인해야\s*해$', '확인하기'),
        (r'해야지$', '하기'),
        (r'해야\s*해$', '하기'),
        (r'할\s*거야$', '하기'),
        (r'할게$', '하기'),
    )
    for pattern, repl in replacements:
        updated = re.sub(pattern, repl, text)
        if updated != text:
            return updated.strip()
    return text


def _extract_prep_items(action_slice: str, slice_offset: int, utterance: str) -> tuple[list[str], list[FieldEvidence]]:
    items: list[str] = []
    evidences: list[FieldEvidence] = []
    for item in _KNOWN_PREP_ITEMS:
        match = re.search(rf'(?<![가-힣]){re.escape(item)}(?![가-힣])', action_slice)
        if match:
            items.append(item)
            start = slice_offset + match.start()
            end = slice_offset + match.end()
            evidences.append(
                FieldEvidence(
                    field='prep_item',
                    value=item,
                    span=_make_span(utterance, start, end),
                    note='발화에 명시된 준비물',
                )
            )
    return items, evidences


class KoreanRuleExtractor:
    """Constrained Korean rule-based extractor with source-text grounding.

    Supports Phase 1's `person_meeting` trigger while safely handling:
    - negation (부정) -> abstain + clarification
    - hypothetical (가정) -> abstain + clarification
    - ambiguous person (애매한 사람) -> abstain + clarification
    - date self-correction (월요일 아니 화요일) -> corrected deadline + evidence
    - undecided date (다음에/언젠가/생략) -> deadline=None
    - unsupported triggers/chitchat -> abstain + clarification
    """

    def propose(self, utterance: str, reference_time: datetime) -> ExtractionProposal:
        if reference_time.tzinfo is None:
            raise ValueError('reference_time must be timezone-aware')
        ref_kst = reference_time.astimezone(KST)
        raw = utterance.strip()
        if not raw:
            return ExtractionProposal(
                utterance='(빈 입력)',
                reference_time=ref_kst,
                abstained=True,
                reason='empty_input',
                clarifications=[
                    ClarificationItem(kind='unsupported', message='기억할 행동과 조건을 입력해 주세요.')
                ],
            )

        # 1. Negation gate (부정)
        neg_match = _NEGATION_RE.search(raw)
        if neg_match:
            return ExtractionProposal(
                utterance=raw,
                reference_time=ref_kst,
                abstained=True,
                reason='negation_detected',
                clarifications=[
                    ClarificationItem(
                        kind='negation',
                        message='부정/불필요 표현이 감지되어 새 기억을 만들지 않았습니다. 기존 기억을 취소하려면 명시적으로 취소해 주세요.',
                        span=_make_span(raw, neg_match.start(), neg_match.end()),
                    )
                ],
            )

        # 2. Hypothetical gate (가정)
        hyp_match = _HYPOTHETICAL_RE.search(raw)
        if hyp_match:
            return ExtractionProposal(
                utterance=raw,
                reference_time=ref_kst,
                abstained=True,
                reason='hypothetical_detected',
                clarifications=[
                    ClarificationItem(
                        kind='hypothetical',
                        message='가정/불확실 표현이 포함되어 확정 초안을 만들지 않았습니다. 실제 기억으로 저장할까요?',
                        span=_make_span(raw, hyp_match.start(), hyp_match.end()),
                    )
                ],
            )

        # 3. Ambiguous person gate (애매한 사람)
        amb_match = _AMBIGUOUS_PERSON_RE.search(raw)
        if amb_match:
            return ExtractionProposal(
                utterance=raw,
                reference_time=ref_kst,
                abstained=True,
                reason='ambiguous_person',
                clarifications=[
                    ClarificationItem(
                        kind='ambiguous_person',
                        message=f"'{amb_match.group(1)}'이(가) 누구인지 구체적인 이름을 알려 주셔야 사람 조건으로 저장할 수 있습니다.",
                        span=_make_span(raw, amb_match.start(1), amb_match.end(1)),
                    )
                ],
            )

        # 4. Person-meeting trigger extraction
        clause_match = _MEETING_CLAUSE_RE.search(raw)
        if clause_match is None:
            return ExtractionProposal(
                utterance=raw,
                reference_time=ref_kst,
                abstained=True,
                reason='unsupported_trigger_or_format',
                clarifications=[
                    ClarificationItem(
                        kind='unsupported',
                        message=(
                            '현재 Phase 1B 로컬 엔진은 구체적인 사람과의 만남 조건'
                            "(예: '민수 만나면 책 돌려줘야지', '민수 만날 때 우산 챙겨야지')만 자동 초안으로 지원합니다. "
                            '장소/이벤트 종료 등 다른 조건은 확인 질문 후 확장 단계에서 처리합니다.'
                        ),
                    )
                ],
            )

        prefix = raw[:clause_match.start()]
        person_status, person_id, person_bounds = _extract_single_person_before_meeting(prefix)
        if person_status == 'multi':
            return ExtractionProposal(
                utterance=raw,
                reference_time=ref_kst,
                abstained=True,
                reason='multiple_people_ambiguous',
                clarifications=[
                    ClarificationItem(
                        kind='ambiguous_person',
                        message='여러 사람이 함께 언급되어 대상을 임의로 추측하지 않았습니다. 만날 사람 이름을 하나로 지정해 주세요.',
                    )
                ],
            )
        if person_status != 'ok' or person_id is None or person_bounds is None:
            return ExtractionProposal(
                utterance=raw,
                reference_time=ref_kst,
                abstained=True,
                reason='missing_person_name',
                clarifications=[
                    ClarificationItem(
                        kind='ambiguous_person',
                        message='누구를 만날 때인지 구체적인 사람 이름이 없어 초안을 만들지 않았습니다. 만날 사람 이름을 함께 적어 주세요.',
                    )
                ],
            )

        person_span = _make_span(raw, person_bounds[0], person_bounds[1])

        # Extract action slice after the meeting condition
        after_start = clause_match.end()
        after_raw = raw[after_start:]
        leading_ws = len(after_raw) - len(after_raw.lstrip(' ,'))
        action_start = after_start + leading_ws
        action_raw = raw[action_start:].strip()
        if not action_raw:
            return ExtractionProposal(
                utterance=raw,
                reference_time=ref_kst,
                abstained=True,
                reason='missing_action',
                clarifications=[
                    ClarificationItem(
                        kind='unsupported',
                        message=f"'{person_id}'을(를) 만났을 때 무엇을 해야 하는지 행동을 알려 주세요.",
                        span=person_span,
                    )
                ],
            )

        action_end = action_start + len(action_raw)
        action_span = _make_span(raw, action_start, action_end)
        normalized_action = _normalize_action(action_raw)

        evidences: list[FieldEvidence] = [
            FieldEvidence(
                field='person',
                value=person_id,
                span=person_span,
                note='만남 조건(person_meeting)의 대상 인물',
            ),
            FieldEvidence(
                field='action',
                value=normalized_action,
                span=action_span,
                note='만남 시 수행할 행동',
            ),
        ]

        # Prep items explicitly named in the action phrase
        prep_items, prep_evidences = _extract_prep_items(action_raw, action_start, raw)
        evidences.extend(prep_evidences)

        # 5. Date resolution & self-correction (Asia/Seoul)
        deadline: datetime | None = None
        date_status: DateStatus = 'undecided'
        has_explicit_time = False

        corr_match = _CORRECTION_RE.search(raw)
        if corr_match:
            from_tok = corr_match.group('from')
            to_tok = corr_match.group('to')
            resolved_kst = _resolve_date_token(to_tok, ref_kst)
            resolved_kst, time_end = _apply_optional_time(resolved_kst, raw, corr_match.end('to'))
            has_explicit_time = time_end is not None
            deadline = resolved_kst
            date_status = 'corrected'
            corr_end = time_end if time_end is not None else corr_match.end()
            evidences.append(
                FieldEvidence(
                    field='correction',
                    value=f'{from_tok} -> {to_tok}',
                    span=_make_span(raw, corr_match.start(), corr_end),
                    note=f"정정 표현 반영 (Asia/Seoul 기준: {resolved_kst.isoformat()})",
                )
            )
            evidences.append(
                FieldEvidence(
                    field='deadline',
                    value=resolved_kst.isoformat(),
                    span=_make_span(raw, corr_match.start('to'), corr_match.end('to')),
                    note='정정 후 확정 후보 기한(Asia/Seoul)',
                )
            )
        else:
            date_match = _SINGLE_DATE_RE.search(raw)
            if date_match and not _UNDECIDED_DATE_RE.search(raw[:date_match.start()]):
                tok = date_match.group('token')
                resolved_kst = _resolve_date_token(tok, ref_kst)
                resolved_kst, time_end = _apply_optional_time(resolved_kst, raw, date_match.end())
                has_explicit_time = time_end is not None
                deadline = resolved_kst
                date_status = 'resolved'
                span_end = time_end if time_end is not None else date_match.end()
                evidences.append(
                    FieldEvidence(
                        field='deadline',
                        value=resolved_kst.isoformat(),
                        span=_make_span(raw, date_match.start(), span_end),
                        note='기준 시각(Asia/Seoul) 기반 상대 날짜 해석',
                    )
                )

        draft = MemoryDraft(
            action=normalized_action,
            trigger=Trigger(kind='person_meeting', person_id=person_id),
            prep_items=prep_items,
            deadline=deadline,
            confirmed=False,
        )
        proposed = ProposedMemory(
            draft=draft,
            evidence=evidences,
            source_utterance=raw,
            date_status=date_status,
            has_explicit_time=has_explicit_time,
        )
        return ExtractionProposal(
            utterance=raw,
            reference_time=ref_kst,
            proposals=[proposed],
            clarifications=[],
            abstained=False,
        )
