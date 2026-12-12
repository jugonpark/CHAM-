"""Mobile-first plain HTML/CSS/JS UI for CHAM Phase 2B local web MVP.

Security & UX guarantees:
- Zero external CDN/framework dependencies.
- Never uses `innerHTML`; all user-provided text is rendered via `textContent`.
- Explicitly labels sample meetings as virtual local test events (no real calendar/push).
- One-hand mobile layout (`max-width: 430px`, >=44px touch targets).
"""

from __future__ import annotations

MOBILE_HTML = r"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <title>CHAM — 로컬 모바일 데모</title>
  <style>
    :root {
      --bg: #f8f4eb;
      --surface: #fffcf5;
      --surface-soft: #efe8da;
      --ink: #292820;
      --muted: #655f52;
      --accent: #314c3a;
      --accent-hover: #243c2c;
      --accent-soft: #e7ede2;
      --warn-bg: #fff5e6;
      --warn-ink: #8a4b00;
      --danger: #b42318;
      --danger-soft: #fef3f2;
      --border: #e6dbca;
      --radius: 20px;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: #eae2d5;
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Malgun Gothic", "Noto Sans KR", sans-serif;
      line-height: 1.45;
      -webkit-font-smoothing: antialiased;
    }
    .phone-frame {
      max-width: 430px;
      min-height: 100vh;
      margin: 0 auto;
      background: var(--bg);
      padding: 24px clamp(16px, 5vw, 24px) max(32px, env(safe-area-inset-bottom));
      box-shadow: 0 8px 32px rgba(0, 0, 0, 0.08);
    }
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 10px;
    }
    .brand {
      font-size: 18px;
      font-weight: 800;
      letter-spacing: -0.02em;
      color: var(--accent);
    }
    .demo-tag {
      font-size: 11px;
      font-weight: 700;
      padding: 4px 8px;
      border-radius: 999px;
      background: var(--warn-bg);
      color: var(--warn-ink);
    }
    .notice-banner {
      background: var(--warn-bg);
      color: var(--warn-ink);
      border: 1px solid #f5d8a8;
      border-radius: 10px;
      padding: 9px 11px;
      font-size: 12px;
      margin-bottom: 12px;
    }
    .toast {
      display: none;
      background: var(--ink);
      color: #fff;
      border-radius: 10px;
      padding: 10px 12px;
      font-size: 13px;
      margin-bottom: 12px;
    }
    .toast.show { display: block; }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 14px;
      margin-bottom: 12px;
    }
    .section-title {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin: 0 0 10px;
      font-size: 15px;
      font-weight: 700;
    }
    .count-pill {
      font-size: 12px;
      font-weight: 700;
      background: var(--surface-soft);
      color: var(--ink);
      padding: 2px 9px;
      border-radius: 999px;
    }
    .count-pill.active {
      background: var(--accent-soft);
      color: var(--accent);
    }
    label.field-label {
      display: block;
      font-size: 12px;
      font-weight: 700;
      color: var(--muted);
      margin: 8px 0 4px;
    }
    input[type="text"], input[type="datetime-local"] {
      width: 100%;
      min-height: 44px;
      padding: 10px 12px;
      border: 1px solid var(--border);
      border-radius: 10px;
      font-size: 15px;
      background: #fff;
      color: var(--ink);
    }
    input:focus {
      outline: 2px solid var(--accent);
      border-color: var(--accent);
    }
    .btn-row {
      display: flex;
      gap: 8px;
      margin-top: 10px;
      flex-wrap: wrap;
    }
    button {
      min-height: 44px;
      padding: 10px 14px;
      border-radius: 10px;
      border: 1px solid transparent;
      font-size: 14px;
      font-weight: 700;
      cursor: pointer;
      flex: 1;
    }
    .btn-primary {
      background: var(--accent);
      color: #fff;
    }
    .btn-primary:hover { background: var(--accent-hover); }
    .btn-secondary {
      background: var(--surface-soft);
      color: var(--ink);
      border-color: var(--border);
    }
    .btn-outline-accent {
      background: var(--accent-soft);
      color: var(--accent);
      border-color: #b7ddd0;
      width: 100%;
    }
    .btn-danger-soft {
      background: var(--danger-soft);
      color: var(--danger);
      border-color: #fecdca;
    }
    .helper {
      font-size: 12px;
      color: var(--muted);
      margin: 6px 0 0;
    }
    .hidden { display: none; }
    .draft-box {
      border: 2px solid var(--accent);
      background: #fbfdfc;
    }
    .evidence-list {
      margin: 8px 0 0;
      padding-left: 16px;
      font-size: 12px;
      color: var(--muted);
    }
    .clarification-box {
      background: var(--warn-bg);
      border: 1px solid #f5d8a8;
      border-radius: 10px;
      padding: 10px 12px;
      margin-top: 10px;
      font-size: 13px;
      color: var(--warn-ink);
    }
    .item-card {
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 12px;
      margin-bottom: 10px;
      background: #fff;
    }
    .item-card.now-card {
      border-left: 4px solid var(--accent);
    }
    .badge-row {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-bottom: 6px;
    }
    .badge {
      font-size: 11px;
      font-weight: 700;
      padding: 3px 8px;
      border-radius: 999px;
      background: var(--surface-soft);
      color: var(--muted);
    }
    .badge.accent {
      background: var(--accent-soft);
      color: var(--accent);
    }
    .badge.warn {
      background: var(--warn-bg);
      color: var(--warn-ink);
    }
    .item-title {
      font-size: 16px;
      font-weight: 800;
      margin: 2px 0 6px;
    }
    .why-box {
      background: var(--bg);
      border-radius: 8px;
      padding: 8px 10px;
      font-size: 12.5px;
      margin: 6px 0 8px;
    }
    .why-heading {
      font-weight: 700;
      color: var(--accent);
      margin-bottom: 4px;
    }
    .why-list {
      margin: 0;
      padding-left: 16px;
    }
    .empty-state {
      font-size: 13px;
      color: var(--muted);
      background: var(--bg);
      border-radius: 10px;
      padding: 12px;
    }
    .meeting-row {
      border-top: 1px dashed var(--border);
      padding-top: 8px;
      margin-top: 8px;
    }
    .active-meetings-wrap {
      margin-top: 12px;
      padding-top: 10px;
      border-top: 1px solid var(--border);
    }
    .active-meeting-item {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 8px 10px;
      margin-top: 8px;
    }
    .active-meeting-meta {
      flex: 1;
      min-width: 0;
    }
    .active-meeting-title {
      font-size: 14px;
      font-weight: 700;
      color: var(--ink);
    }
    .btn-compact {
      flex: 0 0 auto;
      min-height: 44px;
      padding: 8px 12px;
      font-size: 13px;
    }
    header { padding-bottom: 18px; margin-bottom: 26px; border-bottom: 1px solid var(--border); }
    .brand { color: var(--ink); display: inline-flex; align-items: center; gap: 10px; font-size: 20px; }
    .brand-mark { display: grid; place-items: center; width: 36px; height: 36px; color: white; background: var(--accent); border-radius: 12px; font-size: 16px; }
    .sr-only { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
    .capture-section h2, .draft-box h2 { display: block; font-size: clamp(25px, 7vw, 31px); line-height: 1.2; letter-spacing: -.045em; margin: 0; }
    .intro { color: var(--muted); font-size: 15px; margin: 9px 0 19px; }
    .capture-paper { padding: 16px; }
    .capture-paper input { background: transparent; border: 0; border-bottom: 1px solid var(--border); border-radius: 0; padding: 10px 4px; font-size: 16px; }
    .capture-paper .btn-row { margin-top: 22px; }
    .draft-box { background: transparent; border: 0; padding: 0; margin: 28px 0; }
    .draft-summary .badge { display: inline-block; }
    .draft-summary .item-title { font-size: 24px; margin: 9px 0 12px; overflow-wrap: anywhere; }
    .draft-meta { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 8px 18px; border-top: 1px solid var(--border); padding-top: 12px; margin: 0; font-size: 14px; }
    .draft-meta dt { color: var(--muted); }
    .draft-meta dd { margin: 0; overflow-wrap: anywhere; }
    .draft-actions { display: grid; gap: 4px; }
    .btn-quiet { color: var(--muted); background: transparent; }
    .task-section { margin-top: 26px; }
    .task-section > h2 { font-size: 20px; letter-spacing: -.035em; }
    #nowList > .empty-state { background: var(--accent-soft); padding: 16px; color: var(--accent); border-radius: 16px; }
    #waitingList > .empty-state { padding: 0; }
    .secondary-details { margin-top: 22px; border-top: 1px solid var(--border); }
    details > summary { color: var(--accent); font-size: 14px; font-weight: 700; cursor: pointer; min-height: 44px; padding: 12px 0; }
    .sample-panel { padding: 10px 0; }
    .sample-panel input, .draft-summary input { min-width: 0; }
    button:focus-visible, summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
    [hidden] { display: none !important; }
    input[type="date"], input[type="time"], select {
      width: 100%; min-width: 0; max-width: 100%; min-height: 46px; padding: 10px;
      border: 1px solid var(--border); border-radius: 10px; color: var(--ink);
      background: var(--surface); font: inherit;
    }
    .schedule-section { margin: 28px 0; }
    .schedule-heading { display:flex; justify-content:space-between; align-items:center; gap:12px; }
    .schedule-heading h2 { margin:0; font-size:21px; letter-spacing:-.025em; }
    .schedule-entry { padding:16px 0; border-bottom:1px solid var(--border); overflow-wrap:anywhere; }
    .schedule-entry h3 { margin:4px 0 7px; font-size:17px; letter-spacing:-.015em; }
    .schedule-entry time { color:var(--accent); font-size:13px; font-weight:700; }
    .schedule-actions { display:flex; flex-wrap:wrap; gap:8px; margin-top:10px; }
    .linked-tasks { margin:10px 0 0; padding-left:20px; font-size:14px; }
    .schedule-example { padding:18px; border:1px dashed var(--border); border-radius:14px; margin-top:16px; }
    .schedule-example h3 { margin:6px 0; font-size:17px; }
    .schedule-form-row { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:12px; }
    #scheduleView h1 { font-size:26px; margin:22px 0 8px; letter-spacing:-.03em; }
    #scheduleView label { margin-top:20px; }
    #scheduleView input[type="text"] { font:inherit; }
    #scheduleView .btn-row { margin-top:26px; }
    .connection-error { padding:12px; border:1px solid var(--danger); border-radius:12px; margin-bottom:16px; }
    .connection-error p { margin:0 0 8px; font-size:14px; }
    .notice-entry { margin:12px 0; padding:14px; background:var(--accent-soft); border-radius:14px; overflow-wrap:anywhere; }
    .notice-entry h3 { font-size:16px; margin:3px 0 8px; }
    .notice-entry button { margin-top:8px; }
    .recall-mascot { display:flex; align-items:center; gap:8px; margin:0 0 12px; min-width:0; }
    .recall-mascot[hidden] { display:none; }
    .recall-mascot img { width:40px; height:40px; flex:0 0 40px; }
    .recall-mascot p { margin:0; min-width:0; font-size:16px; line-height:1.5; overflow-wrap:anywhere; }
    button:disabled { opacity:.58; cursor:wait; }
    ::selection { background:var(--accent-soft); color:var(--ink); }
    input,textarea { caret-color:var(--accent); }
    @media(max-width:340px) { .schedule-form-row { grid-template-columns:minmax(0,1fr); gap:0; } }
    .briefing-reminder-section { margin: 0 0 18px; }
    .briefing-card { background: var(--surface); border: 1px solid var(--border); border-left: 4px solid var(--accent); border-radius: var(--radius); padding: 14px; overflow-wrap: anywhere; }
    .briefing-card .item-title { font-size: 18px; margin: 4px 0 6px; }
    .briefing-card .btn-row { margin-top: 10px; }
  </style>
</head>
<body>
  <main class="phone-frame">
    <header>
      <div class="brand"><span class="brand-mark" aria-hidden="true">참!</span> CHAM</div>
    </header>

    <div class="toast" id="toast" role="status" aria-live="polite"></div>
    <div id="connectionError" class="connection-error" role="alert" hidden>
      <p>연결하지 못했어요. 입력한 내용은 그대로 두었어요.</p>
      <button id="retryConnection" type="button" class="btn-secondary">다시 시도</button>
    </div>
    <div id="homeView">
    <section id="writeRecovery" class="connection-error" aria-label="저장 결과 확인" hidden></section>

    <!-- 1. 떠오른 걸 적기 -->
    <section id="briefingReminderSection" class="briefing-reminder-section" aria-labelledby="briefingReminderHeading" hidden>
      <h2 id="briefingReminderHeading" class="sr-only">다가오는 약속 리마인더</h2>
      <article id="briefingReminderCard" class="briefing-card"></article>
    </section>

    <section class="capture-section" aria-labelledby="captureHeading">
      <h2 class="section-title" id="captureHeading">
        잊기 전에 한 줄
      </h2>
      <p class="intro">날짜가 아직 없어도 괜찮아요.</p>
      <div class="card capture-paper">
      <label class="sr-only" for="utteranceInput">한 문장 입력 (날짜 없이도 가능)</label>
      <input
        id="utteranceInput"
        lang="ko"
        enterkeyhint="done"
        autocapitalize="off"
        aria-describedby="captureHint"
        type="text"
        placeholder="민지 만나면 우산 돌려줘야지"
        autocomplete="off"
      />
      <p id="captureHint" class="helper">입력한 문장은 초안에서 확인해요. 저장은 ‘기억하기’를 눌러 주세요.</p>
      <div class="btn-row">
        <button id="proposeBtn" type="button" class="btn-primary">초안 보기</button>
      </div>
      </div>

      <!-- 오해 / 기권 안내 -->
      <div id="clarificationBox" class="clarification-box hidden"></div>
    </section>

    <!-- 2. 수정 가능한 초안 확인 카드 (확인 전 0건 저장) -->
    <section class="card draft-box hidden" id="draftCard" aria-labelledby="draftHeading">
      <h2 class="section-title" id="draftHeading" tabindex="-1">
        이렇게 기억할까요?
      </h2>
      <p class="intro">아직 저장 전이에요. 틀린 곳은 고칠 수 있어요.</p>
      <div class="card draft-summary">
        <span class="badge accent" id="draftPersonSummary"></span>
        <p id="draftActionSummary" class="item-title"></p>
        <dl class="draft-meta">
          <dt>준비물</dt><dd id="draftPrepSummary"></dd>
          <dt>기한</dt><dd id="draftDeadlineSummary"></dd>
        </dl>
        <details id="draftEditDetails">
          <summary>내용 수정</summary>

      <label class="field-label" for="editAction">할 일 (수정 가능)</label>
      <input id="editAction" type="text" />

      <label class="field-label" for="editPerson">만날 사람 조건 (수정 가능)</label>
      <input id="editPerson" type="text" />

      <label class="field-label" for="editPrep">준비물 (쉼표로 구분, 선택)</label>
      <input id="editPrep" type="text" placeholder="예: 책" />

      <label class="field-label" for="editDeadline">기한 일시 (선택 · 한국 시각 기준)</label>
      <p class="helper" id="draftDeadlineText" style="margin-top: 0; font-weight: 700; color: var(--ink);"></p>
      <p class="helper" id="draftDeadlineNotice" style="margin-top: 2px;"></p>
      <div class="btn-row" style="margin-top: 6px; align-items: center;">
        <input id="editDeadline" type="datetime-local" style="flex: 1 1 200px;" />
        <button id="clearDeadlineBtn" type="button" class="btn-secondary btn-compact">기한 지우기</button>
      </div>

      </details>
      </div>

      <div class="draft-actions">
        <button id="confirmDraftBtn" type="button" class="btn-primary">기억하기</button>
        <button id="rejectDraftBtn" type="button" class="btn-quiet">저장하지 않기</button>
      </div>
      <details id="draftSourceDetails" class="secondary-details">
        <summary>입력한 문장과 근거 보기</summary>
        <p class="helper" id="draftSourceText"></p>
        <ul class="evidence-list" id="draftEvidenceList"></ul>
      </details>
    </section>

    <section id="scheduleSection" class="schedule-section" aria-labelledby="scheduleHeading">
      <div class="schedule-heading"><h2 id="scheduleHeading">나의 일정</h2>
        <button id="addScheduleBtn" type="button" class="btn-outline-accent">+ 일정</button></div>
      <p class="helper">약속을 적어 두면, 그때 챙길 기억을 함께 찾아요.</p>
      <div id="scheduleList"></div>
    </section>
    <section id="noticeSection" aria-labelledby="noticeHeading" hidden>
      <h2 id="noticeHeading" class="section-title">시간이 지난 일정</h2>
      <p class="helper">앱 안에서 확인하는 알림이에요. 휴대폰 푸시는 보내지 않아요.</p>
      <div id="inappNotices"></div>
    </section>

    <!-- 4. 지금 챙길 일 (활성 샘플 약속 매칭됨, 기억 ID당 1회) -->
    <section class="task-section" aria-labelledby="nowHeading">
      <h2 class="section-title" id="nowHeading">
        <span>지금 챙길 일</span>
        <span class="count-pill active" id="nowCount">0</span>
      </h2>
      <div class="recall-mascot" id="recallMascot" hidden>
        <img id="recallMascotImage" src="/assets/cham-sparrow-96.png" alt="" width="40" height="40" decoding="async" />
        <p>아, 참! 챙길 일이 있어요.</p>
      </div>
      <div id="nowList"></div>
    </section>

    <!-- 5. 조건을 기다리는 일 (맞는 활성 약속 없음, 중복 금지) -->
    <section class="task-section" aria-labelledby="waitingHeading">
      <h2 class="section-title" id="waitingHeading">
        <span>약속을 기다리는 일</span>
        <span class="count-pill" id="waitingCount">0</span>
      </h2>
      <div id="waitingList"></div>
    </section>
    <details id="sampleTools" class="secondary-details">
      <summary>샘플 약속으로 테스트</summary>
    <div class="notice-banner" id="globalNotice">
      실제 캘린더 연동·실기기 푸시 알림이 없는 로컬 테스트 화면입니다. (127.0.0.1 전용 · 데모 DB 분리)
    </div>
      <!-- 3. 샘플 약속 추가 (가상 테스트용) -->
    <section class="sample-panel" aria-labelledby="meetingHeading">
      <h2 class="section-title" id="meetingHeading">
        <span>가상 샘플 약속</span>
        <span class="badge warn">실제 알림 아님</span>
      </h2>
      <button id="toggleMeetingFormBtn" type="button" class="btn-outline-accent">
        + 샘플 약속 추가 (가상 테스트용)
      </button>
      <div id="meetingForm" class="hidden">
        <p class="helper">실제 캘린더·푸시 알림이 아닌 로컬 매칭 테스트용 가상 약속입니다.</p>
        <label class="field-label" for="meetingPersonInput">만날 사람 (필수)</label>
        <input id="meetingPersonInput" type="text" placeholder="예: 민수 또는 민지" autocomplete="off" />
        <label class="field-label" for="meetingStartInput">예정 시각 (선택 · 비워도 됨)</label>
        <input id="meetingStartInput" type="datetime-local" />
        <div class="btn-row">
          <button id="cancelMeetingFormBtn" type="button" class="btn-secondary">닫기</button>
          <button id="submitMeetingBtn" type="button" class="btn-primary">샘플 약속 등록</button>
        </div>
      </div>

      <!-- 등록된 활성 샘플 약속 목록 (할 일 매칭 여부와 무관하게 표시 및 개별 취소) -->
      <div class="active-meetings-wrap">
        <div class="section-title" style="margin-bottom: 4px; font-size: 13px;">
          <span>등록된 활성 샘플 약속</span>
          <span class="count-pill" id="activeMeetingsCount">0</span>
        </div>
        <p class="helper" style="margin-top: 0;">약속 취소는 약속만 취소하며, 할 일 기억은 완료·삭제되지 않습니다.</p>
        <div id="activeMeetingsList"></div>
      </div>
    </section>
    </details>
    </div>
    <section id="scheduleView" aria-labelledby="scheduleViewHeading" hidden>
      <button id="backScheduleBtn" type="button" class="btn-quiet">홈으로</button>
      <h1 id="scheduleViewHeading" tabindex="-1">일정 추가</h1>
      <p class="intro">시간을 몰라도 날짜만 적어 둘 수 있어요.</p>
      <form id="scheduleForm">
        <label class="field-label" for="scheduleTitle">제목 <span class="helper">필수</span></label>
        <input id="scheduleTitle" type="text" maxlength="200" required autocomplete="off" placeholder="예: 민지와 책 이야기" />
        <div class="schedule-form-row">
          <div><label class="field-label" for="scheduleDate">날짜 · 필수</label><input id="scheduleDate" type="date" required /></div>
          <div><label class="field-label" for="scheduleTime">시작 시각 · 선택</label><input id="scheduleTime" type="time" /></div>
        </div>
        <p class="helper">한국 시각(KST) 기준. 비워 두면 시각 알림을 만들지 않아요.</p>
        <label class="field-label" for="schedulePerson">만날 사람 · 선택</label>
        <select id="schedulePerson"><option value="">만날 사람 없음</option></select>
        <div id="newPersonFields" hidden><label class="field-label" for="scheduleNewPerson">사람 이름</label>
          <input id="scheduleNewPerson" type="text" maxlength="200" autocomplete="off" /></div>
        <p class="helper">혼자 하는 일정도 저장할 수 있어요.</p>
        <p id="scheduleError" role="alert" class="helper"></p>
        <p id="scheduleSaveState" class="helper" role="status"></p>
        <div class="btn-row"><button id="saveScheduleBtn" type="submit" class="btn-primary">일정 저장</button></div>
      </form>
    </section>
  </main>

  <script>
    (function () {
      let currentProposal = null;
      let deadlineCleared = false;
      let reqCounter = 0;
      let briefingExpiryTimer=null;
      let reminderRequestStarted=0;
      let stateVersion=0;
      let appliedStateVersion=0;
      let viewInvalidated=false;
      let lastState = null;
      let editingSchedule = null;
      let scheduleBusy = false;
      let refreshPending = null;
      let recallStateReady = false;
      // BEGIN RECALL MASCOT
      function updateRecallMascot() {
        const image = document.getElementById('recallMascotImage');
        const rendered = document.getElementById('nowList').querySelector('[data-memory-id]');
        document.getElementById('recallMascot').hidden = !(recallStateReady && lastState &&
          lastState.now_items.length > 0 && rendered && image.complete && image.naturalWidth > 0);
      }
      // END RECALL MASCOT
      document.getElementById('recallMascotImage').addEventListener('load', updateRecallMascot);
      document.getElementById('recallMascotImage').addEventListener('error', updateRecallMascot);
      let pendingWrites = {};
      try { pendingWrites = JSON.parse(sessionStorage.getItem('cham-pending-writes-v3') || '{}'); } catch (_) {}

      function persistWrites() {
        try { sessionStorage.setItem('cham-pending-writes-v3', JSON.stringify(pendingWrites)); } catch (_) {}
        renderWriteRecovery();
      }

      async function durableWrite(path, payload) {
        const fingerprint = JSON.stringify({path:path,payload:payload});
        if (['/api/schedules','/api/memories/confirm','/api/meetings'].includes(path) && Object.entries(pendingWrites).some(function(pair){return pair[1].path===path && pair[0]!==fingerprint;})) {
          throw new Error('이전 저장 결과가 불확실해요. 먼저 홈의 저장 결과 확인에서 같은 요청을 다시 시도해 주세요.');
        }
        if (!pendingWrites[fingerprint]) {
          pendingWrites[fingerprint] = {path:path,payload:payload,request_id:window.crypto && crypto.randomUUID ? crypto.randomUUID() : nextReqId('write')};
          persistWrites();
        }
        try {
          const result = await api('POST',path,Object.assign({},payload,{request_id:pendingWrites[fingerprint].request_id}));
          delete pendingWrites[fingerprint]; persistWrites(); return result;
        } catch (err) {
          if (['validation_error','confirmation_required','not_found','revision_conflict','invalid_transition'].includes(err.code)) {
            delete pendingWrites[fingerprint]; persistWrites();
          }
          throw err;
        }
      }

      function renderWriteRecovery() {
        const panel = document.getElementById('writeRecovery'); clearChildren(panel);
        const items = Object.values(pendingWrites); panel.hidden=!items.length;
        if (!items.length) return;
        panel.appendChild(makeEl('p','','저장 결과를 확인하지 못한 요청이 있어요. 중복 저장하지 않고 같은 요청으로 확인할 수 있어요.'));
        items.forEach(function(item){
          const button=makeEl('button','btn-secondary btn-compact','저장 결과 다시 확인');button.type='button';
          button.addEventListener('click',async function(){
            button.disabled=true;
            try {
              await durableWrite(item.path,item.payload);
              if (item.path==='/api/schedules' || item.path==='/api/schedules/update') {
                document.getElementById('scheduleView').hidden=true;document.getElementById('homeView').hidden=false;setScheduleFieldsLocked(false);
              }
              if (item.path==='/api/memories/confirm') hideDraft();
              showToast('처리 결과를 확인했어요.');await refreshState(true);
            } catch(err){showToast(err.message);} finally {button.disabled=false;}
          }); panel.appendChild(button);
        });
      }

      function nextReqId(prefix) {
        reqCounter += 1;
        return prefix + '-' + Date.now() + '-' + reqCounter;
      }

      function showToast(msg) {
        const el = document.getElementById('toast');
        el.textContent = msg;
        el.classList.add('show');
      }

      function clearChildren(node) {
        while (node.firstChild) {
          node.removeChild(node.firstChild);
        }
      }

      function makeEl(tag, className, text) {
        const el = document.createElement(tag);
        if (className) el.className = className;
        if (text !== undefined && text !== null) el.textContent = String(text);
        return el;
      }

      async function api(method, path, body) {
        if(viewInvalidated) throw new Error('로그인 화면에서 다시 시작해 주세요.');
        if(method!=='GET') invalidateHomeState(false);
        const opts = { method: method, headers: {} };
        if (body !== undefined) {
          opts.headers['Content-Type'] = 'application/json; charset=utf-8';
          opts.body = JSON.stringify(body);
        }
        const abort = new AbortController(); opts.signal = abort.signal;
        const timeout = setTimeout(function(){abort.abort();},8000);
        try {
          const res = await fetch(path, opts);
          const data = await res.json();
          if (!res.ok) {
            const error = new Error(res.status === 409 ? '다른 화면에서 일정이 바뀌었어요. 홈에서 최신 일정을 다시 열어 주세요.' : res.status >= 500 ? '저장소가 잠시 응답하지 않아요. 같은 요청으로 다시 시도해 주세요.' : '내용을 확인한 뒤 다시 시도해 주세요.');
            error.status = res.status; error.code = data.error; throw error;
          }
          return data;
        } catch (error) {
          recallStateReady = false; updateRecallMascot();
          if (error.status) throw error;
          throw new Error('연결하지 못했어요. 입력은 보존했어요. 저장 결과가 불확실하면 같은 요청으로 다시 시도해 주세요.');
        } finally {
          clearTimeout(timeout);
          // Also reject reads sampled while a mutation was still in flight.
          if(method!=='GET') invalidateHomeState(false);
        }
      }

      function invalidateHomeState(permanent) {
        stateVersion+=1;
        if(permanent) viewInvalidated=true;
        clearBriefingReminder();
        recallStateReady=false;updateRecallMascot();
      }

      function clearBriefingReminder() {
        clearTimeout(briefingExpiryTimer);briefingExpiryTimer=null;
        const section = document.getElementById('briefingReminderSection');
        const card = document.getElementById('briefingReminderCard');
        if (!section || !card) return;
        clearChildren(card);
        delete card.dataset.contextId;
        delete card.dataset.generation;
        delete card.dataset.dedupeKey;
        section.hidden = true;
      }

      function renderBriefingReminder(state) {
        const section = document.getElementById('briefingReminderSection');
        const card = document.getElementById('briefingReminderCard');
        if (!section || !card) return;
        const item = state && state.briefing_reminder;
        if (!item || !item.linked_memories || !item.linked_memories.length) {
          clearBriefingReminder();
          return;
        }
        clearBriefingReminder();
        // Server time decides eligibility; monotonic elapsed time only bounds response latency.
        const remaining=Date.parse(item.starts_at)-Date.parse(item.evaluated_at)
          -Math.max(0,performance.now()-reminderRequestStarted);
        if(!Number.isFinite(remaining) || remaining<=0) return;
        briefingExpiryTimer=setTimeout(clearBriefingReminder,remaining);
        card.dataset.contextId = item.context_id;
        card.dataset.generation = String(item.reminder_generation);
        card.dataset.dedupeKey = item.dedupe_key;

        const badges = makeEl('div', 'badge-row');
        const timePart = item.start_time ? item.start_time + ' · ' : '';
        badges.appendChild(makeEl('span', 'badge accent', timePart + item.minutes_until_start + '분 뒤 약속'));
        badges.appendChild(makeEl('span', 'badge warn', item.channel_notice || '홈 브리핑 카드 · 푸시 아님'));
        card.appendChild(badges);

        const firstMem = item.linked_memories[0];
        const extraCount = item.linked_memories.length - 1;
        const headingText = firstMem.person_id + ' 만나면 ' + firstMem.action + (extraCount > 0 ? ' 외 ' + extraCount + '건' : '');
        card.appendChild(makeEl('div', 'item-title', headingText));

        const prepText = firstMem.prep_items && firstMem.prep_items.length ? ' · 준비물: ' + firstMem.prep_items.join(', ') : '';
        card.appendChild(makeEl('p', 'helper', '약속: ' + item.title + (item.starts_at_kst ? ' (' + item.starts_at_kst + ')' : '') + prepText));

        const actions = makeEl('div', 'btn-row');
        const doneBtn = makeEl('button', 'btn-primary', '완료');
        doneBtn.type = 'button';
        doneBtn.dataset.action = 'briefing-complete-memory';
        doneBtn.addEventListener('click', async function () {
          if (doneBtn.disabled) return; doneBtn.disabled = true;
          try {
            await durableWrite('/api/memories/complete', {
              memory_id: firstMem.memory_id,
              expected_revision: firstMem.memory_revision,
            });
            clearBriefingReminder();
            showToast('완료했어요. 리마인더 카드를 숨겼고 새 약속에도 다시 뜨지 않아요.');
            await refreshState(true);
          } catch (err) {
            showToast(err.message);
          } finally { doneBtn.disabled = false; }
        });
        actions.appendChild(doneBtn);

        const editBtn = makeEl('button', 'btn-secondary btn-compact', '약속 수정');
        editBtn.type = 'button';
        editBtn.addEventListener('click', function () {
          const matched = (state.schedules || []).find(function (s) { return s.id === item.context_id; });
          if (matched) openSchedule(matched);
        });
        actions.appendChild(editBtn);

        const cancelBtn = makeEl('button', 'btn-danger-soft btn-compact', '약속 취소');
        cancelBtn.type = 'button';
        cancelBtn.addEventListener('click', async function () {
          if (cancelBtn.disabled) return; cancelBtn.disabled = true;
          try {
            await durableWrite('/api/schedules/cancel', {
              context_id: item.context_id,
              expected_revision: item.context_revision,
            });
            clearBriefingReminder();
            showToast('약속만 취소했어요. 카드는 숨기고 기억은 대기 목록에 남겨 두었어요.');
            await refreshState(true);
          } catch (err) {
            showToast(err.message);
          } finally { cancelBtn.disabled = false; }
        });
        actions.appendChild(cancelBtn);

        card.appendChild(actions);
        section.hidden = false;
      }

      function renderState(state) {
        if(viewInvalidated){clearBriefingReminder();return;}
        renderBriefingReminder(state);
        recallStateReady = false; updateRecallMascot();
        lastState = state;
        renderSchedules(state);
        const nowCount = document.getElementById('nowCount');
        const waitingCount = document.getElementById('waitingCount');
        const activeMeetingsCount = document.getElementById('activeMeetingsCount');
        const nowList = document.getElementById('nowList');
        const waitingList = document.getElementById('waitingList');
        const activeMeetingsList = document.getElementById('activeMeetingsList');

        const activeMeetings = state.active_meetings || [];
        nowCount.textContent = String(state.now_items.length);
        waitingCount.textContent = String(state.waiting_items.length);
        activeMeetingsCount.textContent = String(activeMeetings.length);
        clearChildren(nowList);
        clearChildren(waitingList);
        clearChildren(activeMeetingsList);

        if (activeMeetings.length === 0) {
          activeMeetingsList.appendChild(
            makeEl('div', 'empty-state', '등록된 활성 샘플 약속이 없어요.')
          );
        } else {
          activeMeetings.forEach(function (ctx) {
            const row = makeEl('div', 'active-meeting-item');
            row.dataset.contextId = ctx.context_id;

            const meta = makeEl('div', 'active-meeting-meta');
            const timeLabel = ctx.starts_at_kst ? ctx.starts_at_kst : '시각 미정';
            meta.appendChild(makeEl('div', 'active-meeting-title', ctx.people.join(', ') + ' · ' + timeLabel));
            const linkLabel = ctx.matched_count > 0
              ? '연결된 할 일 ' + ctx.matched_count + '건'
              : '연결된 할 일 없음';
            meta.appendChild(makeEl('div', 'helper', linkLabel));
            row.appendChild(meta);

            const cancelBtn = makeEl('button', 'btn-danger-soft btn-compact', '약속 취소');
            cancelBtn.type = 'button';
            cancelBtn.dataset.action = 'cancel-active-meeting';
            cancelBtn.dataset.contextId = ctx.context_id;
            cancelBtn.addEventListener('click', async function () {
              if (cancelBtn.disabled) return; cancelBtn.disabled=true;
              try {
                await durableWrite('/api/meetings/cancel', {
                  context_id: ctx.context_id,
                  expected_revision: ctx.context_revision,
                });
                showToast('샘플 약속만 취소되었어요. 할 일 기억은 유지됩니다.');
                await refreshState(true);
              } catch (err) {
                showToast(err.message);
              } finally {cancelBtn.disabled=false;}
            });
            row.appendChild(cancelBtn);
            activeMeetingsList.appendChild(row);
          });
        }

        const totalPending = state.now_items.length + state.waiting_items.length;

        if (state.now_items.length === 0) {
          const msg = totalPending === 0
            ? '지금 챙길 일이 없어요. 약속이 잡히면 여기에 보여요.'
            : '아직 맞는 일정이 없어요. 나의 일정에서 만남을 추가하면 기억을 다시 연결해요.';
          nowList.appendChild(makeEl('div', 'empty-state', msg));
        } else {
          state.now_items.forEach(function (item) {
            const card = makeEl('article', 'item-card now-card');
            card.dataset.memoryId = item.memory_id;

            const badges = makeEl('div', 'badge-row');
            badges.appendChild(makeEl('span', 'badge warn', '로컬 입력 이벤트 · 실제 알림 아님'));
            if (item.reconnected) {
              badges.appendChild(makeEl('span', 'badge accent', '다시 연결된 기억 (동일 기억 ID 유지)'));
            }
            item.prep_items.forEach(function (prep) {
              badges.appendChild(makeEl('span', 'badge accent', '준비물: ' + prep));
            });
            card.appendChild(badges);

            card.appendChild(makeEl('div', 'item-title', item.action));

            const whyBox = makeEl('div', 'why-box');
            whyBox.appendChild(
              makeEl('div', 'why-heading', item.reconnected ? '왜 다시 보이나요?' : '왜 지금 보이나요?')
            );
            const ul = makeEl('ul', 'why-list');
            if (item.reconnected) {
              ul.appendChild(makeEl('li', '', '이전 약속 취소 후에도 저장된 동일 기억이 유지되었습니다.'));
            }
            item.matched_contexts.forEach(function (ctx) {
              ctx.why_now.forEach(function (line) {
                ul.appendChild(makeEl('li', '', line));
              });
            });
            whyBox.appendChild(ul);
            card.appendChild(whyBox);

            // Cancel button per matched active sample meeting (memory itself stays 1 card)
            item.matched_contexts.forEach(function (ctx) {
              const mRow = makeEl('div', 'meeting-row');
              const isSample = ctx.source !== 'local_schedule';
              const label = (isSample ? '연결된 샘플 약속: ' : '연결된 일정: ' + (ctx.title || '') + ' · ') + ctx.people.join(', ')
                + (ctx.starts_at_kst ? ' (' + ctx.starts_at_kst + ')' : ' (시각 미정)');
              mRow.appendChild(makeEl('div', 'helper', label));
              if (!isSample) {card.appendChild(mRow);return;}
              const cancelBtn = makeEl('button', 'btn-danger-soft', '이 약속 취소');
              cancelBtn.type = 'button';
              cancelBtn.dataset.action = 'cancel-meeting';
              cancelBtn.dataset.contextId = ctx.context_id;
              cancelBtn.addEventListener('click', async function () {
                if (cancelBtn.disabled) return; cancelBtn.disabled=true;
                try {
                  await durableWrite('/api/meetings/cancel', {
                    context_id: ctx.context_id,
                    expected_revision: ctx.context_revision,
                  });
                  showToast('샘플 약속이 취소되었어요. 마지막 약속이면 기억은 [약속을 기다리는 일]로 이동합니다.');
                  await refreshState(true);
                } catch (err) {
                  showToast(err.message);
                } finally {cancelBtn.disabled=false;}
              });
              const rowBtns = makeEl('div', 'btn-row');
              rowBtns.appendChild(cancelBtn);
              mRow.appendChild(rowBtns);
              card.appendChild(mRow);
            });

            const doneRow = makeEl('div', 'btn-row');
            const doneBtn = makeEl('button', 'btn-primary', '완료');
            doneBtn.type = 'button';
            doneBtn.dataset.action = 'complete-memory';
            doneBtn.addEventListener('click', async function () {
              if (doneBtn.disabled) return; doneBtn.disabled=true;
              try {
                await durableWrite('/api/memories/complete', {
                  memory_id: item.memory_id,
                  expected_revision: item.memory_revision,
                });
                showToast('완료했어요. 두 목록 모두에서 제외되며 새 약속에도 다시 뜨지 않습니다.');
                await refreshState(true);
              } catch (err) {
                showToast(err.message);
              } finally {doneBtn.disabled=false;}
            });
            doneRow.appendChild(doneBtn);
            card.appendChild(doneRow);

            nowList.appendChild(card);
          });
        }

        if (state.waiting_items.length === 0) {
          const msg = state.now_items.length > 0
            ? "지금 조건을 기다리는 다른 기억이 없어요. (약속에 연결된 기억은 위 '지금 챙길 일'에 한 번만 표시돼요.)"
            : '아직 기다리는 일이 없어요.';
          waitingList.appendChild(makeEl('div', 'empty-state', msg));
        } else {
          state.waiting_items.forEach(function (item) {
            const card = makeEl('article', 'item-card');
            card.dataset.memoryId = item.memory_id;

            const badges = makeEl('div', 'badge-row');
            badges.appendChild(makeEl('span', 'badge', '조건: ' + item.person_id + ' 만남'));
            badges.appendChild(makeEl('span', 'badge', '기한: ' + (item.deadline_kst || '미정')));
            if (item.had_canceled_meeting) {
              badges.appendChild(makeEl('span', 'badge warn', '이전 약속 취소됨 · 다음 만남 대기'));
            }
            card.appendChild(badges);

            card.appendChild(makeEl('div', 'item-title', item.action));
            if (item.prep_items.length > 0) {
              card.appendChild(makeEl('p', 'helper', '준비물: ' + item.prep_items.join(', ')));
            }
            waitingList.appendChild(card);
          });
        }
        recallStateReady = true; updateRecallMascot();
      }

      async function refreshState(afterWrite) {
        if(viewInvalidated) return null;
        if (refreshPending) {
          if (!afterWrite) return refreshPending;
          try { await refreshPending; } catch (_) {}
          return refreshState(false);
        }
        recallStateReady=false;updateRecallMascot();
        refreshPending = (async function(){
          let reqVersion=stateVersion;
          try {
            await api('POST','/api/notices/refresh',{});
            reqVersion=stateVersion;
            const started=performance.now();
            const state = await api('GET', '/api/state');
            if(viewInvalidated || reqVersion!==stateVersion) return null;
            appliedStateVersion=reqVersion;
            reminderRequestStarted=started;
            renderState(state);
            document.getElementById('connectionError').hidden=true;
            return state;
          } catch(err) {
            if(!viewInvalidated && reqVersion===stateVersion){
              clearBriefingReminder();
              document.getElementById('connectionError').hidden=false;
            }
            throw err;
          } finally {refreshPending=null;}
        })();
        return refreshPending;
      }

      function renderSchedules(state) {
        const list = document.getElementById('scheduleList'); clearChildren(list);
        const labels = {today:'오늘',upcoming:'다가오는 일정',past:'지난 일정'};
        ['today','upcoming','past'].forEach(function(group){
          const events = (state.schedule_groups || {})[group] || [];
          if (!events.length) return;
          list.appendChild(makeEl('h3','section-title',labels[group]));
          events.forEach(function(event){
            const entry = makeEl('article','schedule-entry'); entry.dataset.scheduleId = event.id;
            entry.appendChild(makeEl('time','',event.scheduled_date + ' · ' + (event.start_time || '시간 미정')));
            entry.appendChild(makeEl('h3','',event.title));
            if (event.people.length) entry.appendChild(makeEl('p','helper',event.people.join(', ') + ' 만남'));
            const links = event.linked_memories || [];
            if (links.length) {
              const ul = makeEl('ul','linked-tasks');
              links.forEach(function(memory){ul.appendChild(makeEl('li','',memory.action + (memory.prep_items.length ? ' · 준비물: '+memory.prep_items.join(', ') : '')));});
              entry.appendChild(ul);
            }
            const actions = makeEl('div','schedule-actions');
            const edit = makeEl('button','btn-secondary btn-compact','수정'); edit.type='button';
            edit.addEventListener('click',function(){openSchedule(event);}); actions.appendChild(edit);
            const cancel = makeEl('button','btn-quiet btn-compact','일정 취소'); cancel.type='button';
            cancel.addEventListener('click',async function(){
              cancel.disabled=true;
              try {
                await durableWrite('/api/schedules/cancel',{context_id:event.id,expected_revision:event.revision});
                showToast('일정만 취소했어요. 기억한 할 일은 남아 있어요.');
                await refreshState(true);
              } catch(err){showToast(err.message);} finally {cancel.disabled=false;}
            }); actions.appendChild(cancel); entry.appendChild(actions); list.appendChild(entry);
          });
        });
        if (state.show_schedule_example) {
          const example = makeEl('div','schedule-example'); example.id='scheduleExample';
          example.appendChild(makeEl('span','helper','체험 예시 · 저장되지 않아요'));
          example.appendChild(makeEl('h3','','민지와 만나는 날'));
          example.appendChild(makeEl('p','helper','“민지 만나면 우산 돌려주기”를 함께 챙겨요. 나의 일정은 + 일정에서 적어 보세요.'));
          list.appendChild(example);
        }
        const notices = document.getElementById('inappNotices'); clearChildren(notices);
        const items = state.inapp_notices || [];
        document.getElementById('noticeSection').hidden = !items.length;
        items.forEach(function(notice){
          const entry = makeEl('article','notice-entry'); entry.dataset.noticeId = notice.id;
          entry.appendChild(makeEl('p','helper',notice.scheduled_date + ' · 시작 시각이 지났어요'));
          entry.appendChild(makeEl('h3','',notice.title));
          const ack = makeEl('button','btn-secondary btn-compact','확인했어요'); ack.type='button';
          ack.addEventListener('click',async function(){
            ack.disabled=true;
            try {await durableWrite('/api/notices/ack',{notice_id:notice.id});await refreshState(true);}
            catch(err){showToast(err.message);} finally {ack.disabled=false;}
          }); entry.appendChild(ack);notices.appendChild(entry);
        });
      }

      function pendingSchedule() {
        return Object.values(pendingWrites).find(function(item){return item.path==='/api/schedules' || item.path==='/api/schedules/update';});
      }

      function setScheduleFieldsLocked(locked) {
        ['scheduleTitle','scheduleDate','scheduleTime','schedulePerson','scheduleNewPerson'].forEach(function(id){document.getElementById(id).disabled=locked;});
      }

      function openSchedule(event,restoring) {
        const pending = pendingSchedule();
        if (pending && !restoring) {showToast('먼저 이전 저장 결과를 같은 요청으로 다시 확인해 주세요.');return;}
        editingSchedule=event && event.id ? event : null;
        document.getElementById('homeView').hidden=true;
        document.getElementById('scheduleView').hidden=false;
        document.getElementById('scheduleViewHeading').textContent=event && event.id ? '일정 수정' : '일정 추가';
        document.getElementById('scheduleTitle').value=event ? event.title : '';
        document.getElementById('scheduleDate').value=event ? event.scheduled_date : '';
        document.getElementById('scheduleTime').value=event ? event.start_time || '' : '';
        const select = document.getElementById('schedulePerson'); clearChildren(select);
        const none = makeEl('option','','만날 사람 없음'); none.value='';select.appendChild(none);
        const people = new Set(lastState ? lastState.people_options : []);
        if (event) event.people.forEach(function(p){people.add(p);});
        people.forEach(function(person){const opt=makeEl('option','',person);opt.value=person;select.appendChild(opt);});
        const other = makeEl('option','','사람 이름 직접 입력'); other.value='__new_person__';select.appendChild(other);
        select.value=event && event.people.length ? event.people[0] : '';
        document.getElementById('newPersonFields').hidden=true;
        document.getElementById('scheduleNewPerson').value='';
        document.getElementById('scheduleError').textContent='';
        document.getElementById('scheduleSaveState').textContent=pending ? '저장 결과를 확인하지 못했어요. 같은 요청으로 다시 시도해 주세요.' : '';
        document.getElementById('saveScheduleBtn').textContent=pending ? '동일 요청 다시 시도' : '일정 저장';
        setScheduleFieldsLocked(Boolean(pending));
        document.getElementById('scheduleViewHeading').focus();
      }

      document.getElementById('addScheduleBtn').addEventListener('click',function(){openSchedule(null);});
      document.getElementById('backScheduleBtn').addEventListener('click',function(){
        if (pendingSchedule()) {showToast('저장 결과가 불확실해요. 동일 요청을 다시 시도한 뒤 홈으로 돌아가 주세요.');return;}
        document.getElementById('scheduleView').hidden=true;document.getElementById('homeView').hidden=false;
      });
      document.getElementById('schedulePerson').addEventListener('change',function(){
        document.getElementById('newPersonFields').hidden=this.value!=='__new_person__';
      });
      document.getElementById('scheduleForm').addEventListener('submit',async function(event){
        event.preventDefault(); if (scheduleBusy) return;
        const existing = pendingSchedule();
        const selected = document.getElementById('schedulePerson').value;
        const person = selected==='__new_person__' ? document.getElementById('scheduleNewPerson').value.trim() : selected;
        if (!existing && selected==='__new_person__' && !person) {document.getElementById('scheduleError').textContent='사람 이름을 입력하거나 만날 사람 없음을 선택해 주세요.';return;}
        const draft = {title:document.getElementById('scheduleTitle').value.trim(),scheduled_date:document.getElementById('scheduleDate').value,
          start_time:document.getElementById('scheduleTime').value || null,people:person ? [person] : []};
        const path = existing ? existing.path : editingSchedule ? '/api/schedules/update' : '/api/schedules';
        const payload = existing ? existing.payload : editingSchedule ? {context_id:editingSchedule.id,expected_revision:editingSchedule.revision,schedule:draft} : {schedule:draft};
        scheduleBusy=true;setScheduleFieldsLocked(true);document.getElementById('saveScheduleBtn').disabled=true;
        document.getElementById('scheduleError').textContent='';
        document.getElementById('scheduleSaveState').textContent='저장하고 있어요…';
        let saved=false;
        try {
          await durableWrite(path,payload);
          saved=true;
          document.getElementById('scheduleSaveState').textContent='저장했어요.';
          document.getElementById('scheduleView').hidden=true;document.getElementById('homeView').hidden=false;
          showToast('일정을 저장했어요.');
          await refreshState(true);
        } catch(err){
          document.getElementById('scheduleError').textContent=saved ? '저장은 완료했지만 목록을 갱신하지 못했어요. 연결 후 다시 불러와 주세요.' : err.message;
          document.getElementById('scheduleSaveState').textContent=saved ? '저장 완료 · 목록 연결 확인 필요' : pendingSchedule() ? '입력은 그대로 있어요. 같은 요청으로 결과를 다시 확인할 수 있어요.' : '저장되지 않았어요. 입력을 확인해 주세요.';
        } finally {
          scheduleBusy=false;setScheduleFieldsLocked(Boolean(pendingSchedule()));document.getElementById('saveScheduleBtn').disabled=false;
          document.getElementById('saveScheduleBtn').textContent=pendingSchedule() ? '동일 요청 다시 시도' : '일정 저장';
        }
      });

      document.getElementById('retryConnection').addEventListener('click',function(){refreshState().catch(function(){});});
      document.addEventListener('visibilitychange',function(){if(!document.hidden) refreshState().catch(function(){});});
      window.addEventListener('pageshow',function(){refreshState().catch(function(){});});
      setInterval(function(){if(!document.hidden) refreshState().catch(function(){});},30000);

      const restored = pendingSchedule();
      if (restored) {
        const d = restored.payload.schedule;
        openSchedule({id:restored.payload.context_id,title:d.title,scheduled_date:d.scheduled_date,start_time:d.start_time,people:d.people,
          revision:restored.payload.expected_revision},true);
      }

      function hideDraft() {
        currentProposal = null;
        deadlineCleared = false;
        document.getElementById('editDeadline').value = '';
        document.getElementById('draftCard').classList.add('hidden');
      }

      function updateDraftSummary() {
        const person = document.getElementById('editPerson').value.trim();
        const action = document.getElementById('editAction').value.trim();
        const prep = document.getElementById('editPrep').value.trim();
        const deadline = document.getElementById('editDeadline').value.trim();
        const info = currentProposal && currentProposal.deadline_info;
        document.getElementById('draftPersonSummary').textContent = person ? '만날 사람: ' + person : '만날 사람을 적어 주세요';
        document.getElementById('draftActionSummary').textContent = action || '할 일을 적어 주세요';
        document.getElementById('draftPrepSummary').textContent = prep || '없음';
        document.getElementById('draftDeadlineSummary').textContent = deadline
          ? deadline.replace('T', ' ')
          : (!deadlineCleared && info && info.mode === 'date_only' ? info.display_label.replace(/^기한:\s*/, '') : '미정');
      }

      ['editPerson', 'editAction', 'editPrep'].forEach(function (id) {
        document.getElementById(id).addEventListener('input', updateDraftSummary);
      });

      function showDraft(proposal) {
        currentProposal = proposal;
        deadlineCleared = false;
        document.getElementById('draftSourceText').textContent = '원문: "' + proposal.source_utterance + '"';
        document.getElementById('editAction').value = proposal.draft.action;
        document.getElementById('editPerson').value = proposal.draft.trigger.person_id;
        document.getElementById('editPrep').value = (proposal.draft.prep_items || []).join(', ');

        const info = proposal.deadline_info || {
          mode: 'none',
          display_label: '기한: 미정 (원문에 날짜 없음)',
          save_notice: '원문에 없는 시간은 자동으로 확정하지 않아요.',
          input_value: '',
        };
        document.getElementById('draftDeadlineText').textContent = info.display_label;
        document.getElementById('draftDeadlineNotice').textContent = info.save_notice || '';
        document.getElementById('editDeadline').value = info.input_value || '';

        const evList = document.getElementById('draftEvidenceList');
        clearChildren(evList);
        const lines = proposal.display_evidence || [];
        lines.forEach(function (line) {
          evList.appendChild(makeEl('li', '', line));
        });
        document.getElementById('draftEditDetails').open = false;
        document.getElementById('draftSourceDetails').open = false;
        updateDraftSummary();
        document.getElementById('draftCard').classList.remove('hidden');
        document.getElementById('draftHeading').focus();
      }

      document.getElementById('clearDeadlineBtn').addEventListener('click', function () {
        deadlineCleared = true;
        document.getElementById('editDeadline').value = '';
        document.getElementById('draftDeadlineText').textContent = '기한: 미정 (사용자가 지움)';
        document.getElementById('draftDeadlineNotice').textContent = '기한을 비웠어요. 기한 미정으로 저장됩니다.';
        updateDraftSummary();
      });

      document.getElementById('editDeadline').addEventListener('change', function (evt) {
        const val = evt.target.value.trim();
        if (!val) {
          deadlineCleared = true;
          document.getElementById('draftDeadlineNotice').textContent = '기한을 비웠어요. 기한 미정으로 저장됩니다.';
        } else {
          deadlineCleared = false;
          document.getElementById('draftDeadlineNotice').textContent = '직접 선택한 한국 시각으로 기한을 확정해 저장합니다.';
        }
        updateDraftSummary();
      });

      // BEGIN MOBILE CAPTURE
      const captureInput=document.getElementById('utteranceInput');
      let captureComposing=false;
      let captureCompositionEnded=-Infinity;
      captureInput.addEventListener('compositionstart',function(){captureComposing=true;});
      captureInput.addEventListener('compositionend',function(){
        captureComposing=false;captureCompositionEnded=performance.now();
      });
      captureInput.addEventListener('blur',function(){
        if(captureComposing){captureComposing=false;captureCompositionEnded=performance.now();}
      });
      captureInput.addEventListener('input',function(){
        if(currentProposal && captureInput.value!==currentProposal.source_utterance) hideDraft();
      });
      captureInput.addEventListener('keydown',function(evt){
        // Retain native IME confirmation. 50ms is a conservative heuristic, pending real-device checks.
        if(captureComposing || evt.isComposing || evt.keyCode===229 || evt.which===229 || evt.key==='Process'
           || performance.now()-captureCompositionEnded<=50) return;
        if((evt.key!=='Enter' && evt.keyCode!==13) || evt.repeat || evt.shiftKey || evt.altKey || evt.ctrlKey || evt.metaKey) return;
        evt.preventDefault();
        return requestCaptureDraft();
      });

      async function requestCaptureDraft() {
        const input = document.getElementById('utteranceInput');
        const button = document.getElementById('proposeBtn');
        if(button.disabled || captureComposing || viewInvalidated) return;
        const sourceText=input.value;
        if(!sourceText.trim()){showToast('기억할 내용을 한 줄 적어 주세요.');return;}
        button.disabled=true;
        const clarBox = document.getElementById('clarificationBox');
        clarBox.classList.add('hidden');
        clearChildren(clarBox);
        hideDraft();
        try {
          const res = await api('POST', '/api/propose', { utterance: sourceText });
          if(viewInvalidated) return;
          if(input.value!==sourceText){showToast('입력이 바뀌었어요. 초안을 다시 확인해 주세요.');return;}
          if (res.abstained || !res.proposals || res.proposals.length === 0) {
            clarBox.classList.remove('hidden');
            clarBox.appendChild(makeEl('strong', '', '아직 저장하지 않았어요'));
            (res.clarifications || []).forEach(function (c) {
              clarBox.appendChild(makeEl('div', '', c.message));
            });
            return;
          }
          showDraft(res.proposals[0]);
        } catch (err) {
          if(!viewInvalidated) showToast(err.message);
        } finally {button.disabled=false;}
      }
      document.getElementById('proposeBtn').addEventListener('click',requestCaptureDraft);
      // END MOBILE CAPTURE

      document.getElementById('rejectDraftBtn').addEventListener('click', async function () {
        if (!currentProposal) return;
        try {
          await durableWrite('/api/memories/confirm', {
            proposal: currentProposal,
            approved: false,
            request_id: nextReqId('reject'),
          });
          hideDraft();
          document.getElementById('utteranceInput').focus();
          showToast('저장하지 않고 닫았어요.');
          await refreshState();
        } catch (err) {
          showToast(err.message);
        }
      });

      document.getElementById('confirmDraftBtn').addEventListener('click', async function () {
        const button = document.getElementById('confirmDraftBtn');
        if (button.disabled) return;
        if (!currentProposal) return;
        const editedAction = document.getElementById('editAction').value.trim();
        const editedPerson = document.getElementById('editPerson').value.trim();
        const prepRaw = document.getElementById('editPrep').value.trim();
        const editedPrep = prepRaw
          ? prepRaw.split(',').map(function (s) { return s.trim(); }).filter(Boolean)
          : [];
        const rawDeadlineInput = document.getElementById('editDeadline').value.trim();
        const shouldClear = deadlineCleared || !rawDeadlineInput;

        button.disabled=true;
        try {
          await durableWrite('/api/memories/confirm', {
            proposal: currentProposal,
            approved: true,
            edited_action: editedAction,
            edited_person_id: editedPerson,
            edited_prep_items: editedPrep,
            edited_deadline: shouldClear ? null : rawDeadlineInput,
            clear_deadline: shouldClear,
          });
          hideDraft();
          document.getElementById('utteranceInput').value = '';
          document.getElementById('utteranceInput').focus();
          showToast('기억해 뒀어요.');
          await refreshState(true);
        } catch (err) {
          showToast(err.message);
        } finally {button.disabled=false;}
      });

      document.getElementById('toggleMeetingFormBtn').addEventListener('click', function () {
        const form = document.getElementById('meetingForm');
        form.classList.toggle('hidden');
        if (!form.classList.contains('hidden')) {
          document.getElementById('meetingPersonInput').focus();
        }
      });

      document.getElementById('cancelMeetingFormBtn').addEventListener('click', function () {
        document.getElementById('meetingForm').classList.add('hidden');
      });

      document.getElementById('submitMeetingBtn').addEventListener('click', async function () {
        const button = document.getElementById('submitMeetingBtn');
        if (button.disabled) return;
        const person = document.getElementById('meetingPersonInput').value.trim();
        const dtLocal = document.getElementById('meetingStartInput').value.trim();
        if (!person) {
          showToast('만날 사람 이름을 입력해 주세요.');
          return;
        }
        const startsAt = dtLocal ? dtLocal + ':00+09:00' : null;
        button.disabled=true;
        try {
          await durableWrite('/api/meetings', {
            person: person,
            starts_at: startsAt,
          });
          document.getElementById('meetingPersonInput').value = '';
          document.getElementById('meetingStartInput').value = '';
          document.getElementById('meetingForm').classList.add('hidden');
          showToast("'" + person + "' 가상 샘플 약속을 추가했어요. (실제 푸시 아님)");
          await refreshState(true);
        } catch (err) {
          showToast(err.message);
        } finally {button.disabled=false;}
      });

      renderWriteRecovery();
      renderWriteRecovery();
      refreshState().catch(function(){});
    })();
  </script>
</body>
</html>
"""
