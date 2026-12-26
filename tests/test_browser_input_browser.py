"""Exercise the built-in browser controller on disposable Chromium pages."""

import json

import pytest

from conjecture_solver.computer_use.browser_session import BrowserSession
from conjecture_solver.computer_use.cdp_client import CDPError


@pytest.fixture
def controller(tmp_path, page_expect, monkeypatch):
    from playwright.sync_api import Error

    page, _ = page_expect
    connection = page.context.new_cdp_session(page)
    session = BrowserSession(tmp_path)
    events = []

    class PageEvents:
        def drain_events(self, predicate=None):
            selected = [e for e in events if not predicate or predicate(e)]
            events.clear()
            return selected

    for name in ("Page.frameRequestedNavigation", "Page.frameScheduledNavigation"):
        connection.on(
            name, lambda event, name=name: events.append({"method": name, "params": event})
        )
    connection.send("Page.enable")
    session._client = PageEvents()

    def page_call(method, params=None, **_kwargs):
        try:
            return connection.send(method, params or {})
        except Error as error:
            raise CDPError(str(error)) from error

    monkeypatch.setattr(session, "_page_call", page_call)
    try:
        yield session
    finally:
        connection.detach()


def test_label_click_prefers_exact_match_and_rejects_ambiguity(page_expect, controller):
    page, expect = page_expect
    page.set_content("""
        <button>Disconnect</button><button>Connect</button><button>Connect another</button>
        <button>Run analysis</button><button>Export CSV</button><button>Export data</button>
        <output>Idle</output>
        <script>document.onclick = e => document.querySelector('output').value = e.target.innerText
        </script>
    """)
    controller.click(text=" CONNECT ")
    expect(page.locator("output")).to_have_text("Connect")
    controller.click(text="Run")
    expect(page.locator("output")).to_have_text("Run analysis")
    with pytest.raises(ValueError, match="Several"):
        controller.click(text="Export")
    page.evaluate("document.body.append(document.querySelector('button').cloneNode(true))")
    with pytest.raises(ValueError, match="Several"):
        controller.click(text="Disconnect")
    expect(page.locator("output")).to_have_text("Run analysis")


def test_disabled_select_option_and_optgroup_emit_no_change(page_expect, controller):
    page, expect = page_expect
    page.set_content("""
        <select disabled id="mode"><option>Safe</option><option>Fast</option></select>
        <select id="precision"><option>Full</option><option disabled>Low</option>
        <optgroup disabled><option>Experimental</option></optgroup><option>Medium</option></select>
        <script>window.changes=[]; document.onchange = e => changes.push(e.target.value)</script>
    """)
    for selector, option in (
        ("#mode", "Fast"),
        ("#precision", "Low"),
        ("#precision", "Experimental"),
    ):
        with pytest.raises(CDPError, match="disabled"):
            controller.select_option(option, selector=selector)
    expect(page.locator("#mode")).to_have_value("Safe")
    expect(page.locator("#precision")).to_have_value("Full")
    controller.select_option("Medium", selector="#precision")
    assert page.evaluate("changes") == ["Medium"]


def test_auto_advance_after_input_never_submits_the_other_form(page_expect, controller):
    page, expect = page_expect
    page.set_content("""
        <form id="query"><input id="target"></form>
        <form id="other"><input id="next"></form>
        <script>
        window.submits = [];
        document.onsubmit = e => {e.preventDefault(); submits.push(e.target.id)};
        document.querySelector('#target').oninput = () => document.querySelector('#next').focus();
        </script>
    """)
    result = controller.type_text("Review", selector="#target", submit=True)
    expect(page.locator("#target")).to_have_value("Review")
    assert not result["ok"] and not result["submitted"] and not result["enter_pressed"]
    assert page.evaluate("submits") == []
    page.evaluate("document.querySelector('#target').oninput = null")
    accepted = controller.type_text("Review", selector="#target", submit=True)
    assert accepted["ok"] and accepted["submitted"]
    assert page.evaluate("submits") == ["query"]


def test_rejected_text_and_canceled_enter_are_reported_without_values(page_expect, controller):
    page, expect = page_expect
    page.set_content("""
        <form><input id="pin" type="password" maxlength="3">
        <input id="count" type="number"><button>Confirm</button></form>
        <script>
        window.submits = 0;
        document.onsubmit = e => {e.preventDefault(); submits++};
        document.onkeydown = e => {if (e.key === 'Enter') e.preventDefault()};
        </script>
    """)
    limited = controller.type_text("abcde", selector="#pin", submit=True)
    expect(page.locator("#pin")).to_have_value("abc")
    assert not limited["ok"] and limited["typed_chars"] == 3
    assert not limited["enter_pressed"] and not limited["submitted"]
    assert limited["password_masked"] and "abc" not in json.dumps(limited)
    canceled = controller.type_text("abc", selector="#pin", submit=True)
    assert canceled["enter_pressed"] and not canceled["submitted"] and not canceled["ok"]
    rejected = controller.type_text("not numeric", selector="#count")
    assert not rejected["ok"] and rejected["typed_chars"] == 0
    assert page.evaluate("submits") == 0


def test_append_collapses_selection_and_shift_types_letters(page_expect, controller):
    page, expect = page_expect
    page.set_content("""
        <input value="sample"><textarea>sample</textarea>
        <div contenteditable="true">sample</div><input id="numeric" type="number" value="42">
    """)
    for selector in ("input", "textarea", "div", "#numeric"):
        field = page.locator(selector).first
        field.evaluate("""el => {
            el.focus();
            if (el.isContentEditable) window.getSelection().selectAllChildren(el);
            else if (el.type === 'number') el.select();
            else el.setSelectionRange(1, 4);
        }""")
        suffix = "0" if selector == "#numeric" else "-new"
        appended = controller.type_text(suffix, selector=selector, clear=False)
        assert appended["ok"] and appended["typed_chars"] == len(suffix)
        if selector == "div":
            expect(field).to_have_text("sample-new")
        else:
            expect(field).to_have_value("420" if selector == "#numeric" else "sample-new")
    field = page.locator("textarea")
    field.focus()
    controller.press_key("Control+a")
    controller.press_key("Backspace")
    controller.press_key("Shift+a")
    controller.press_key("b")
    expect(field).to_have_value("Ab")


def test_type_and_submit_navigating_form_once(page_expect, controller):
    page, expect = page_expect
    navigations = []

    def receive(route):
        navigations.append(route.request.url)
        route.fulfill(content_type="text/html", body="<p>Received</p>")

    page.route("http://forms.test/**", receive)
    page.set_content('<form action="http://forms.test/query"><input name="sample"></form>')
    outcome = controller.type_text("run", selector="input", submit=True)
    expect(page.locator("p")).to_have_text("Received")
    assert navigations == ["http://forms.test/query?sample=run"]
    assert outcome["enter_pressed"] and outcome["submitted"]


def test_closed_tab_cannot_redirect_implicit_actions(tmp_path, page_expect):
    first, expect = page_expect
    second = first.context.new_page()
    first.set_content('<title>Analysis</title><input value="draft">')
    second.set_content("<title>Selected tab</title>")
    pages = {}
    for page in (first, second):
        connection = first.context.new_cdp_session(page)
        info = connection.send("Target.getTargetInfo")["targetInfo"]
        pages[info["targetId"]] = (page, connection, info)
    original, selected = pages

    class ContextClient:
        """Restrict browser-level commands to this test's disposable pages."""

        is_open = True

        def call(self, method, params=None, *, session_id=None, **_kwargs):
            if session_id:
                return pages[session_id][1].send(method, params or {})
            if method == "Target.getTargets":
                return {"targetInfos": [info for p, _, info in pages.values() if not p.is_closed()]}
            target = params["targetId"]
            if method == "Target.activateTarget":
                pages[target][0].bring_to_front()
                return {}
            if method == "Target.attachToTarget":
                return {"sessionId": target}
            pytest.fail(f"Unexpected browser command {method}")

        def close(self):
            pass

    def command():
        session = BrowserSession(tmp_path, cli_scope="review")
        session._client = ContextClient()
        return session

    try:
        previous = command()
        assert previous.tabs("switch", tab_id=selected)["title"] == "Selected tab"
        previous.close()
        second.close()
        current = command()
        with pytest.raises(CDPError, match="unavailable"):
            current.tabs("close")
        with pytest.raises(CDPError, match="unavailable"):
            current.type_text("unrelated", selector="input")
        tabs = current.tabs("list")
        assert tabs["active_tab_id"] is None and len(tabs["tabs"]) == 1
        assert current.tabs("switch", tab_id=original)["title"] == "Analysis"
        expect(first.locator("input")).to_have_value("draft")
        current.close()
    finally:
        for page, connection, _ in pages.values():
            if not page.is_closed():
                connection.detach()
