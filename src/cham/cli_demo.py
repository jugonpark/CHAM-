"""Lightweight runnable local CLI demo for CHAM Phase 1B.

Usage:
  $env:PYTHONPATH = 'src'
  python -m cham.cli_demo --scripted-demo
  python -m cham.cli_demo --interactive
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from .korean_extractor import KST
from .models import ChamError, Principal
from .service import MemoryService
from .workflow import LOCAL_EVENT_NOTICE, ChamLocalApp


def _fmt_deadline(dt: datetime | None) -> str:
    if dt is None:
        return '미정 (null)'
    return dt.astimezone(KST).strftime('%Y-%m-%d %H:%M KST')


def _print_proposal(app: ChamLocalApp, utterance: str, ref_time: datetime):
    proposal = app.propose_from_text(utterance, ref_time)
    print(f'\n[입력 발화] "{utterance}" (기준 시각: {_fmt_deadline(ref_time)})')
    if proposal.abstained or not proposal.proposals:
        print(f'  -> 초안 생성 기권 (abstained=True, reason={proposal.reason})')
        for c in proposal.clarifications:
            span_txt = f" [원문 근거: '{c.span.text}' ({c.span.start}:{c.span.end})]" if c.span else ''
            print(f'  -> 확인/안내 [{c.kind}]: {c.message}{span_txt}')
        return proposal

    for idx, item in enumerate(proposal.proposals, start=1):
        d = item.draft
        print(f'  -> 초안 #{idx} (confirmed={d.confirmed}, date_status={item.date_status})')
        print(f'     할 일(action): {d.action}')
        print(f'     조건(trigger): {d.trigger.kind} / person_id={d.trigger.person_id}')
        print(f'     준비물(prep_items): {d.prep_items}')
        print(f'     기한(deadline): {_fmt_deadline(d.deadline)}')
        print('     원문 근거(source grounding):')
        for ev in item.evidence:
            note = f' ({ev.note})' if ev.note else ''
            print(
                f"       - {ev.field}={ev.value} <- '{ev.span.text}' "
                f'[{ev.span.start}:{ev.span.end}]{note}'
            )
    return proposal


def run_scripted_demo(db_path: Path | None = None) -> int:
    """Execute the deterministic end-to-end Phase 1B local demonstration."""
    temp_dir = None
    if db_path is None:
        temp_dir = tempfile.TemporaryDirectory(prefix='cham_phase1b_demo_')
        db_path = Path(temp_dir.name) / 'demo.sqlite3'

    try:
        ref_now = datetime(2026, 12, 9, 10, 0, tzinfo=KST)
        service = MemoryService(db_path, clock=lambda: ref_now)
        app = ChamLocalApp(service)
        user_a = Principal(user_id='demo-user-a')
        user_b = Principal(user_id='demo-user-b')

        print('=== CHAM Phase 1B 로컬 실행 데모 ===')
        print(f'[안내] 이 데모의 모든 상황 매칭은 {LOCAL_EVENT_NOTICE}입니다.')
        print(f'[DB 경로] {db_path}')

        # Step 1: Core utterance -> grounded unconfirmed draft
        print('\n--- 1단계: 자연어 발화 -> 원문 근거 포함 초안 (미저장) ---')
        prop = _print_proposal(app, '민수 만나면 책 돌려줘야지', ref_now)
        assert len(prop.proposals) == 1
        assert len(service.list_memories(user_a)) == 0
        print('  [검증] 초안 단계 DB 저장 건수: 0건 (모델/추출기 판단만으로 상태 변경 금지)')

        # Step 2: Explicit user confirmation -> save
        print('\n--- 2단계: 사용자 명시 확인 후 저장 ---')
        save_outcome = app.confirm_and_save(
            user_a,
            prop.proposals[0],
            approved=True,
            request_id='demo-save-1',
        )
        mem = save_outcome.memory
        assert mem is not None
        print(f'  [저장 완료] id={mem.id}, status={mem.status}, rev={mem.revision}, deadline={_fmt_deadline(mem.deadline)}')

        # Step 3: Local meeting event with Minsu -> match + why shown now
        print('\n--- 3단계: 민수 약속 등록 (로컬 입력 이벤트) 및 매칭 근거 표시 ---')
        meeting1 = app.record_local_meeting(
            user_a,
            people=['민수'],
            starts_at=datetime(2026, 12, 10, 12, 0, tzinfo=KST),
            ends_at=datetime(2026, 12, 10, 13, 0, tzinfo=KST),
            request_id='demo-ctx-1',
        )
        print(f'  [이벤트] id={meeting1.context.id} | {meeting1.channel_notice}')
        for opp in meeting1.opportunities:
            print(f'  [매칭됨] 기억={opp.action} (id={opp.memory_id}, rev={opp.memory_revision})')
            for reason in opp.why_now:
                print(f'    * 왜 지금 보여주는지: {reason}')

        # Step 4: Cancel appointment -> memory preserved as pending
        print('\n--- 4단계: 민수 약속 취소 -> 기억 유지 확인 ---')
        canceled = app.cancel_local_meeting(
            user_a,
            meeting1.context.id,
            expected_revision=meeting1.context.revision,
            request_id='demo-cancel-1',
        )
        pending_after_cancel = service.list_memories(user_a, status='pending')
        print(f'  [약속 취소] context_id={canceled.id}, status={canceled.status}, rev={canceled.revision}')
        print(f'  [기억 유지] pending 기억 수={len(pending_after_cancel)}, 동일 id={pending_after_cancel[0].id}')

        # Step 5: New appointment with Minsu -> re-match SAME memory
        print('\n--- 5단계: 새 민수 약속 등록 -> 동일 기억 재매칭 ---')
        meeting2 = app.record_local_meeting(
            user_a,
            people=['민수'],
            starts_at=datetime(2026, 12, 11, 15, 0, tzinfo=KST),
            ends_at=datetime(2026, 12, 11, 16, 0, tzinfo=KST),
            request_id='demo-ctx-2',
        )
        assert len(meeting2.opportunities) == 1
        assert meeting2.opportunities[0].memory_id == mem.id
        print(
            f'  [재매칭 성공] 새 약속 id={meeting2.context.id} -> '
            f'동일 기억 id={meeting2.opportunities[0].memory_id} ({meeting2.opportunities[0].action})'
        )
        for reason in meeting2.opportunities[0].why_now:
            print(f'    * 근거: {reason}')

        # Step 6: Complete memory -> no re-exposure
        print('\n--- 6단계: 완료 처리 -> 재노출 없음 확인 ---')
        done = app.complete_memory(
            user_a,
            mem.id,
            expected_revision=mem.revision,
            request_id='demo-complete-1',
        )
        after_done = app.inspect_local_meeting(user_a, meeting2.context)
        print(f'  [완료됨] memory_id={done.id}, status={done.status}, rev={done.revision}')
        print(
            f'  [재조회] 후보={len(after_done.opportunities)}건, '
            f'억제={after_done.suppressed_count}건 (재노출 없음)'
        )

        # Step 7: Edge cases & User Isolation showcase
        print('\n--- 7단계: 엣지 케이스 및 격리 확인 ---')
        corr_prop = _print_proposal(app, '월요일 아니 화요일에 민수 만나면 책 돌려줘야지', ref_now)
        rejected = app.confirm_and_save(
            user_a,
            corr_prop.proposals[0],
            approved=False,
            request_id='demo-reject-1',
        )
        print(f'  [확인 거절] saved={rejected.saved}, status={rejected.status} ({rejected.message})')

        _print_proposal(app, '그 친구 만나면 책 돌려줘야지', ref_now)
        _print_proposal(app, '만약 시간이 남으면 민수 만나면 책 돌려줘야지', ref_now)
        _print_proposal(app, '민수 만나도 책 안 돌려줘도 돼', ref_now)
        _print_proposal(app, '마트 가면 샴푸 사야지', ref_now)

        # Cross-user isolation check
        try:
            service.find_opportunities(user_b, meeting2.context.id)
        except ChamError as err:
            print(f'\n  [사용자 격리] user-b의 user-a 이벤트 조회 -> 차단됨 (error={err.code})')

        print('\n=== 데모 정상 종료 ===')
        return 0
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


def run_interactive_cli(db_path: Path | None = None) -> int:
    """Minimal interactive local CLI loop (no external API/network)."""
    temp_dir = None
    if db_path is None:
        temp_dir = tempfile.TemporaryDirectory(prefix='cham_phase1b_cli_')
        db_path = Path(temp_dir.name) / 'interactive.sqlite3'

    try:
        ref_now = datetime.now(KST)
        service = MemoryService(db_path, clock=lambda: datetime.now(KST))
        app = ChamLocalApp(service)
        user = Principal(user_id='local-cli-user')
        req_seq = 0

        print('=== CHAM Phase 1B 로컬 CLI ===')
        print(f'[안내] {LOCAL_EVENT_NOTICE}. 외부 API 호출 없음.')
        print('명령: 발화 입력 | /meet <이름> | /cancel <context_id> <rev> | /done <memory_id> <rev> | /list | /quit')

        while True:
            try:
                line = input('\nCHAM> ').strip()
            except EOFError:
                break
            if not line:
                continue
            if line in {'/quit', '/exit'}:
                break
            if line == '/list':
                for m in service.list_memories(user, status='pending'):
                    print(f'  - {m.id} (rev={m.revision}): {m.action} | 조건={m.trigger.person_id} | 기한={_fmt_deadline(m.deadline)}')
                continue
            if line.startswith('/meet '):
                person = line[6:].strip()
                req_seq += 1
                outcome = app.record_local_meeting(
                    user,
                    people=[person],
                    starts_at=None,
                    ends_at=None,
                    request_id=f'cli-meet-{req_seq}',
                )
                print(f'  [{outcome.channel_notice}] context_id={outcome.context.id} (rev={outcome.context.revision})')
                if not outcome.opportunities:
                    print('  매칭된 기억이 없습니다.')
                for opp in outcome.opportunities:
                    print(f'  -> {opp.action} (id={opp.memory_id}, rev={opp.memory_revision}) | 근거: {"; ".join(opp.why_now)}')
                continue
            if line.startswith('/cancel '):
                parts = line.split()
                if len(parts) != 3:
                    print('  사용법: /cancel <context_id> <revision>')
                    continue
                req_seq += 1
                ev = app.cancel_local_meeting(user, parts[1], int(parts[2]), f'cli-cancel-{req_seq}')
                print(f'  약속 취소 완료: {ev.id} (status={ev.status}, rev={ev.revision}) — 기억은 pending 유지')
                continue
            if line.startswith('/done '):
                parts = line.split()
                if len(parts) != 3:
                    print('  사용법: /done <memory_id> <revision>')
                    continue
                req_seq += 1
                mem = app.complete_memory(user, parts[1], int(parts[2]), f'cli-done-{req_seq}')
                print(f'  완료 처리됨: {mem.id} (status={mem.status}, rev={mem.revision})')
                continue

            prop = _print_proposal(app, line, ref_now)
            if prop.proposals:
                ans = input('저장할까요? [y=확인 / n=거절]: ').strip().lower()
                req_seq += 1
                res = app.confirm_and_save(
                    user,
                    prop.proposals[0],
                    approved=(ans == 'y'),
                    request_id=f'cli-save-{req_seq}',
                )
                print(f'  -> {res.message}')
        return 0
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='CHAM Phase 1B 로컬 실행 데모')
    parser.add_argument('--scripted-demo', action='store_true', help='전체 시연 시나리오를 자동 실행합니다.')
    parser.add_argument('--interactive', action='store_true', help='대화형 로컬 CLI를 시작합니다.')
    parser.add_argument('--db-path', type=Path, default=None, help='사용할 SQLite 파일 경로(생략 시 임시 파일 사용).')
    args = parser.parse_args(argv)

    if args.interactive:
        return run_interactive_cli(args.db_path)
    return run_scripted_demo(args.db_path)


if __name__ == '__main__':
    sys.exit(main())
