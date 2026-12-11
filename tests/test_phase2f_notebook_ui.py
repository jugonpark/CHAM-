from cham.web_ui import MOBILE_HTML


def test_notebook_prioritizes_capture_before_demo_tools():
    assert '잊기 전에 한 줄' in MOBILE_HTML
    assert MOBILE_HTML.index('id="utteranceInput"') < MOBILE_HTML.index('id="nowList"')
    assert MOBILE_HTML.index('id="waitingList"') < MOBILE_HTML.index('<details id="sampleTools"')
    assert '<details id="sampleTools" open' not in MOBILE_HTML


def test_draft_is_readable_before_optional_editing():
    assert '이렇게 기억할까요?' in MOBILE_HTML
    assert MOBILE_HTML.index('id="draftActionSummary"') < MOBILE_HTML.index('id="draftEditDetails"')
    assert 'id="confirmDraftBtn"' in MOBILE_HTML and '기억하기</button>' in MOBILE_HTML
    assert 'id="editDeadline"' in MOBILE_HTML


