"""Shared UI language behavior on the real localhost workspace and monitor."""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest

from conjecture_solver.research_service import ResearchService
from conjecture_solver.web import server as web_server
from conjecture_solver.web.application import SimjectureWebApplication
from conjecture_solver.web.assets import PACKAGED_ENGLISH, render_i18n_messages
from conjecture_solver.web.workspace import CATALOGUE, Workspace
from tests.conftest import maybe_screenshot, serve_http

STATIC = web_server.STATIC_ROOT


@pytest.fixture(scope="module")
def english_catalog():
    return json.loads((STATIC / "language/en.json").read_text(encoding="utf-8"))


@pytest.fixture
def static_without_english(tmp_path, monkeypatch):
    # Keep the real handlers and browser assets, but break only a temporary installation.
    # Copy tiny i18n-messages.js directly so public_server's symlink-containment check accepts it,
    # while symlinking the other 140 files (incl. 87 vendor assets) without copying 2.7MB 21x.
    static = tmp_path / "static"
    static.mkdir()
    for entry in STATIC.iterdir():
        if entry.name == "language":
            continue
        if entry.name == "i18n-messages.js":
            shutil.copy2(entry, static / entry.name)
        else:
            (static / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
    language_dir = static / "language"
    language_dir.mkdir()
    for entry in (STATIC / "language").iterdir():
        if entry.name != "en.json":
            (language_dir / entry.name).symlink_to(entry)
    monkeypatch.setattr(web_server, "STATIC_ROOT", static)
    return static


def test_packaged_english_points_to_single_source_catalog(english_catalog):
    assert PACKAGED_ENGLISH == STATIC / "language/en.json"
    assert json.loads(PACKAGED_ENGLISH.read_text(encoding="utf-8")) == english_catalog


@pytest.fixture(scope="module")
def language_site(tmp_path_factory):
    root = tmp_path_factory.mktemp("web-i18n")
    app = SimjectureWebApplication(runs_root=root / "runs", scan_roots=(root,))
    app.workspace.default_agent = lambda: {"backend": "builtin", "model": "fixture"}
    cached_catalogue = app.workspace.catalogue()
    cached_machines = app.workspace.machines()
    cached_benchmarks: list[dict] = []
    orig_benchmarks = app.workspace.benchmark_catalogue

    def _cached_benchmarks():
        if not cached_benchmarks:
            cached_benchmarks.append(orig_benchmarks())
        return cached_benchmarks[0]

    app.workspace.catalogue = lambda: cached_catalogue
    app.workspace.machines = lambda: cached_machines
    app.workspace.benchmark_catalogue = _cached_benchmarks
    project = app.workspace.create({"name": "Untranslated research conversation"})
    study = ResearchService.create(root / "study", "Untranslated scientific hypothesis")
    campaign = app.registry.register(study.root)
    with serve_http(app, background_maintenance=False) as base:
        yield base, project["id"], campaign


@pytest.fixture
def language_page(chromium_browser):
    from playwright.sync_api import expect

    # A Chinese browser must still start in English without an explicit choice.
    context = chromium_browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1050})
    errors = []
    context.on("page", lambda page: page.on("pageerror", lambda error: errors.append(str(error))))
    page = context.new_page()
    try:
        yield page, expect
        assert not errors
    finally:
        context.close()


def choose_language(page, language):
    picker = page.locator("[data-language-select]")
    # The workspace keeps interface language in Settings; return to the same view after.
    if "/workspace" in page.url and not picker.is_visible():
        page.locator("#rail-settings").click()
        picker.select_option(language)
        page.go_back()
        return
    picker.select_option(language)


def test_translation_catalog_and_static_routes(language_site):
    base, _, _ = language_site
    with httpx.Client(base_url=base, trust_env=False) as client:
        for asset in ["i18n-messages.js", "i18n.js"]:
            response = client.get(f"/assets/{asset}")
            assert response.status_code == 200
            assert response.headers["content-type"] == "text/javascript; charset=utf-8"
        manifest = client.get("/assets/language/manifest.json").json()
        assert manifest == {"en": "English", "zh-CN": "简体中文"}
        catalogs = {}
        for language in manifest:
            response = client.get(f"/assets/language/{language}.json")
            assert response.status_code == 200
            assert response.headers["content-type"] == "application/json; charset=utf-8"
            catalogs[language] = response.json()
        for route in ["/workspace", "/monitor"]:
            html = client.get(route).text
            assert html.index("/assets/i18n-messages.js") < html.index("/assets/i18n.js")
            keys = re.findall(
                r'data-i18n(?:-(?:placeholder|title|aria-label|aria-valuetext|alt|label))?="([^"]+)"',
                html,
            )
            assert keys
            for key in keys:
                assert catalogs["en"][key]
                assert catalogs["zh-CN"][key]
        assert catalogs["en"].keys() == catalogs["zh-CN"].keys()
        for key, english in catalogs["en"].items():
            assert english, key
            assert catalogs["zh-CN"][key], key
            assert set(re.findall(r"\{(\w+)\}", english)) == set(
                re.findall(r"\{(\w+)\}", catalogs["zh-CN"][key])
            ), key
        static = Path(__file__).resolve().parents[1] / "src/conjecture_solver/web/static"
        for path in static.glob("*.js"):
            source = path.read_text()
            keys = re.findall(r'SimjectureI18n\.(?:t|message|known|knownPrefix)\("([^"]+)"', source)
            for key in keys:
                assert key in catalogs["en"], (path.name, key)


@pytest.mark.parametrize("route", ["/workspace", "/monitor"])
def test_language_manifest_loads_without_blocking_english_and_supplies_new_options(
    language_site, language_page, route
):
    base, _, _ = language_site
    page, expect = language_page
    held = []
    zh_requests = []
    page.route("**/assets/language/manifest.json", lambda request: held.append(request))
    page.route(
        "**/assets/language/zh-CN.json",
        lambda request: (zh_requests.append(request.url), request.continue_()),
    )
    page.route(
        "**/assets/language/fr.json",
        lambda request: request.fulfill(
            json={"ui.reason": "Raison", "status.pending": "En attente"}
        ),
    )
    page.goto(base + route, wait_until="domcontentloaded")
    picker = page.locator("[data-language-select]")
    # English startup resolves immediately without waiting for manifest.json or zh-CN.json.
    expect(picker).to_be_enabled()
    expect(page.locator("html")).to_have_attribute("lang", "en")
    assert held
    assert zh_requests == []
    held[0].fulfill(json={"en": "English", "zh-CN": "简体中文", "fr": "Français"})
    expect(picker.locator('option[value="fr"]')).to_have_text("Français")
    assert page.evaluate("localStorage.getItem('simjecture-language')") is None
    page.evaluate("() => SimjectureI18n.setLanguage('fr')")
    expect(picker).to_have_value("fr")
    expect(page.locator("html")).to_have_attribute("lang", "fr")
    assert page.evaluate("SimjectureI18n.t('ui.reason')") == "Raison"
    assert page.evaluate("SimjectureI18n.label('pending')") == "En attente"
    assert page.evaluate("SimjectureI18n.t('workspace.homeIntro')") == "What are we investigating?"
    assert zh_requests == []


def _override_language_asset(monkeypatch, matcher, status: int, body: bytes) -> None:
    orig_static = web_server.SimjectureRequestHandler._static

    def _patched(self, request_path: str) -> None:
        if matcher(request_path):
            self._begin(status, "application/json; charset=utf-8", len(body), cache="no-cache")
            self.wfile.write(body)
            return
        orig_static(self, request_path)

    monkeypatch.setattr(web_server.SimjectureRequestHandler, "_static", _patched)


def test_unavailable_saved_language_retries_on_reload(language_site, language_page, monkeypatch):
    base, _, _ = language_site
    page, expect = language_page
    heading = page.locator('[data-i18n="workspace.homeIntro"]')
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    for resource, body in [
        ("manifest", None),
        ("manifest", "null"),
        ("zh-CN", None),
        ("zh-CN", "[]"),
    ]:
        page.evaluate("localStorage.setItem('simjecture-language', 'zh-CN')")
        suffix = f"/assets/language/{resource}.json"
        with monkeypatch.context() as mp:
            _override_language_asset(
                mp,
                lambda p, _s=suffix: p == _s,
                404 if body is None else 200,
                (body or "").encode("utf-8"),
            )
            page.reload(wait_until="domcontentloaded")
            expect(page.locator("#account-button")).to_be_enabled()
            expect(page.locator("[data-language-select]")).to_be_enabled()
            expect(page.locator("[data-language-select] option")).to_have_count(1)
            expect(page.locator("[data-language-select]")).to_have_value("en")
            expect(page.locator("html")).to_have_attribute("lang", "en")
            expect(heading).to_have_text("What are we investigating?")
            assert page.evaluate("localStorage.getItem('simjecture-language')") == "zh-CN"
        page.reload(wait_until="domcontentloaded")
        expect(heading).to_have_text("我们要研究什么？")
        expect(page.locator("html")).to_have_attribute("lang", "zh-CN")


@pytest.mark.parametrize("route", ["/workspace", "/monitor"])
def test_english_ui_needs_no_separate_catalog_request(
    language_site, language_page, english_catalog, static_without_english, route
):
    """A corrupt installed catalog still permits a first visit, language changes and reloads."""
    base, _, campaign = language_site
    page, expect = language_page
    (static_without_english / "language/en.json").write_bytes(b"{broken")
    english_requests = []
    page.on(
        "request",
        lambda req: english_requests.append(req.url)
        if req.url.endswith("/assets/language/en.json")
        else None,
    )
    url = base + route + "?" + urlencode({"campaign": campaign})
    for index, saved in enumerate((None, "zh-CN")):
        if index == 0:
            page.goto(url, wait_until="domcontentloaded")
        else:
            page.evaluate("v => localStorage.setItem('simjecture-language', v)", saved)
            page.reload(wait_until="domcontentloaded")
        page.evaluate("SimjectureI18n.ready")
        expect(page.locator("[data-language-select]")).to_be_enabled()
        expect(page.locator("html")).to_have_attribute("lang", saved or "en")
        assert page.evaluate("localStorage.getItem('simjecture-language')") == saved
        # Both real initializers reach their API-backed state and wire up controls.
        if route == "/workspace":
            page.locator("#account-button").click()
            expect(page.locator("#hosting-account")).to_be_visible()
            page.locator("#account-button").click()
            heading = page.locator('[data-i18n="workspace.homeIntro"]')
            field = page.locator("#first-request")
            english = "What are we investigating?"
            chinese = "我们要研究什么？"
            placeholder = "Ask a question or describe your research…"
        else:
            expect(page.locator("#root-hypothesis")).to_have_text(
                "Untranslated scientific hypothesis"
            )
            page.locator("#new-run-button").click()
            expect(page.locator("#new-run-dialog")).to_be_visible()
            heading = page.locator("#new-run-dialog h2")
            field = page.locator('#new-run-dialog textarea[name="hypothesis"]')
            english = "Give Simjecture a hypothesis"
            chinese = "向 Simjecture 提出一个假设"
            placeholder = "State one falsifiable scientific hypothesis…"
        field.fill("Keep this draft {p0} unchanged")
        # The complete English dictionary survives a Chinese -> English switch,
        # including messages that are never present in the static HTML.
        for language, title in [("en", english), ("zh-CN", chinese), ("en", english)]:
            page.evaluate("language => SimjectureI18n.setLanguage(language)", language)
            expect(heading).to_have_text(title)
            expect(field).to_have_value("Keep this draft {p0} unchanged")
        expect(field).to_have_attribute("placeholder", placeholder)
        assert page.evaluate("SimjectureI18n.t('unknown.message')") == "unknown.message"
        assert_rendered_english_catalog(page, english_catalog)
        page.reload(wait_until="domcontentloaded")
        page.evaluate("SimjectureI18n.ready")
        expect(page.locator("html")).to_have_attribute("lang", "en")
        assert_rendered_english_catalog(page, english_catalog)
    assert english_requests == []


@pytest.mark.parametrize("route", ["/workspace", "/monitor"])
def test_all_catalog_failures_keep_complete_dynamic_english(
    language_site, language_page, english_catalog, static_without_english, monkeypatch, route
):
    """Start with neither an English file on the server nor a working locale JSON request."""
    base, _, campaign = language_site
    page, expect = language_page
    url = base + route + "?" + urlencode({"campaign": campaign})
    def is_lang_json(path: str) -> bool:
        return path.startswith("/assets/language/") and path.endswith(".json")
    for failure in ("invalid_json", "http", "network"):
        def abort_catalog(request):
            request.abort()

        with monkeypatch.context() as mp:
            if failure == "invalid_json":
                _override_language_asset(mp, is_lang_json, 200, b"{not json")
            elif failure == "http":
                _override_language_asset(mp, is_lang_json, 503, b"unavailable")
            else:
                page.route("**/assets/language/*.json", abort_catalog)
            try:
                for idx, saved in enumerate((None, "zh-CN")):
                    if failure == "invalid_json" and idx == 0:
                        page.goto(url, wait_until="domcontentloaded")
                    else:
                        if saved is None:
                            page.evaluate("localStorage.removeItem('simjecture-language')")
                        else:
                            page.evaluate(
                                "v => localStorage.setItem('simjecture-language', v)", saved
                            )
                        page.goto(url, wait_until="domcontentloaded")
                    page.evaluate("SimjectureI18n.ready")
                    expect(page.locator("[data-language-select]")).to_be_enabled()
                    expect(page.locator("[data-language-select] option")).to_have_count(1)
                    expect(page.locator("html")).to_have_attribute("lang", "en")
                    assert page.evaluate("localStorage.getItem('simjecture-language')") == saved
                    assert_rendered_english_catalog(page, english_catalog)
                    if route == "/workspace":
                        expect(page.locator("#account-button")).to_be_enabled()
                        expect(page.locator('[data-i18n="workspace.homeIntro"]')).to_have_text(
                            "What are we investigating?"
                        )
                        page.locator('button[data-view="tools"]').click()
                        card = page.locator('[data-tool="lean"]')
                        description = card.locator(".research-tool-description")
                        expect(description).to_have_text(
                            "Formal theorem checking and numerical-method proofs"
                        )
                        expect(description).to_have_attribute(
                            "title", "Formal theorem checking and numerical-method proofs"
                        )
                        card.click()
                        expect(
                            page.locator("#tool-details-dialog .tool-about-heading")
                        ).to_have_text("About this tool")
                    else:
                        expect(page.locator("#new-run-button")).to_be_enabled()
                        expect(page.locator("#root-hypothesis")).to_have_text(
                            "Untranslated scientific hypothesis"
                        )
                        expect(page.locator("#new-run-button")).to_have_text("New hypothesis")
                        page.locator("#new-run-button").click()
                        expect(
                            page.locator('#new-run-dialog textarea[name="hypothesis"]')
                        ).to_have_attribute(
                            "placeholder", "State one falsifiable scientific hypothesis…"
                        )
                        expect(page.locator("#claim-graph .graph-node").first).to_have_attribute(
                            "aria-label",
                            re.compile(r"scientific claim .+: Untranslated scientific hypothesis"),
                        )
                    # Create new parameterized content after boot; user text must stay literal.
                    page.evaluate("""() => {
                        const message = SimjectureI18n.message(
                            'ui.saved', {p0: '<b>draft</b> {p1}.txt'}
                        );
                        (typeof toast === 'function' ? toast : showToast)(message);
                    }""")
                    expect(page.locator("#toast")).to_have_text("Saved <b>draft</b> {p1}.txt")
                    expect(page.locator("#toast b")).to_have_count(0)
                    page.reload(wait_until="domcontentloaded")
                    page.evaluate("SimjectureI18n.ready")
                    assert_rendered_english_catalog(page, english_catalog)
            finally:
                if failure == "network":
                    page.unroute("**/assets/language/*.json", abort_catalog)


def assert_rendered_english_catalog(page, english_catalog):
    rendered = page.evaluate("""() => Object.fromEntries(
        Object.keys(SimjectureMessages).map(key => [key, SimjectureI18n.t(key)])
    )""")
    assert rendered == english_catalog


def test_local_and_hosted_language_loaders_share_the_english_bundle(
    language_site, static_without_english, tmp_path, monkeypatch
):
    test_client = pytest.importorskip("fastapi.testclient").TestClient
    from conjecture_solver.public import server as public_server

    base, _, _ = language_site
    en_path = static_without_english / "language/en.json"
    monkeypatch.setattr(public_server, "WORKSPACE_STATIC", static_without_english)
    app = public_server.create_app(tmp_path / "hosted", dispatch=False, secure_cookies=False)
    expected = render_i18n_messages(STATIC)
    with test_client(app) as hosted, httpx.Client(base_url=base, trust_env=False) as local:
        for broken in (None, b"{broken", b"\xff", b"null"):
            if broken is None:
                en_path.unlink(missing_ok=True)
            else:
                en_path.write_bytes(broken)
            first = local.get("/assets/i18n-messages.js")
            second = hosted.get("/assets/i18n-messages.js")
            assert first.status_code == second.status_code == 200
            assert first.content == second.content == expected
            assert "/* ENGLISH_CATALOG */" not in first.text
            for response in (first, second):
                assert response.headers["content-type"] == "text/javascript; charset=utf-8"
                assert "script-src 'self'" in response.headers["content-security-policy"]


def test_partial_english_catalog_preserves_defaults_and_literal_text(
    language_site, language_page, english_catalog, static_without_english
):
    base, _, _ = language_site
    page, expect = language_page
    copy = '</script><script>window.injected=true</script> "` ${value} \\\n中文 {p0}'
    overrides = {"ui.saved": copy, "workspace.homeIntro": None, "ui.new-conversation": ""}
    (static_without_english / "language/en.json").write_text(
        json.dumps(overrides), encoding="utf-8"
    )
    page.route("**/assets/language/*.json", lambda request: request.abort())
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    expect(page.locator("#account-button")).to_be_enabled()
    assert_rendered_english_catalog(page, english_catalog | {"ui.saved": copy})
    page.evaluate("toast(SimjectureI18n.message('ui.saved', {p0: '{p1}'}))")
    expect(page.locator("#toast")).to_have_text(copy.replace("{p0}", "{p1}"))
    expect(page.locator("#toast script")).to_have_count(0)
    assert page.evaluate("window.injected === undefined")


def test_language_round_trip_reload_and_navigation(language_site, language_page, tmp_path):
    base, _, campaign = language_site
    page, expect = language_page
    context = page.context
    for index, width in enumerate((1440, 390)):
        if index:
            page = context.new_page()
        page.set_viewport_size({"width": width, "height": 1050 if width > 400 else 844})
        page.goto(base + "/workspace", wait_until="domcontentloaded")
        if index:
            page.evaluate("localStorage.clear()")
            page.reload(wait_until="domcontentloaded")
        expect(page.locator("#account-button")).to_be_enabled()
        expect(page.locator("html")).to_have_attribute("lang", "en")
        assert page.evaluate("localStorage.getItem('simjecture-language')") is None
        page.locator("#first-request").fill("Keep this research draft unchanged")
        draft = page.locator("#first-request").element_handle()
        choose_language(page, "zh-CN")
        expect(page.locator("html")).to_have_attribute("lang", "zh-CN")
        expect(page.locator('[data-i18n="workspace.homeIntro"]')).to_have_text("我们要研究什么？")
        expect(page.locator("#new-project")).to_have_text("＋ 新建对话")
        expect(page.locator("#first-request")).to_have_value("Keep this research draft unchanged")
        assert draft.evaluate("node => node === document.getElementById('first-request')")
        assert page.evaluate("""() => [...document.querySelectorAll('[data-i18n]')].every(
            node => node.childElementCount === 0
              && node.textContent === SimjectureI18n.t(node.dataset.i18n))""")
        assert page.evaluate("localStorage.getItem('simjecture-language')") == "zh-CN"
        # Translation spans must not inherit the old icon size or chevron rotation.
        resources = page.locator(".workspace-resources")
        resources.evaluate("node => node.open = false")
        assert resources.locator("summary [data-i18n]").evaluate(
            "node => getComputedStyle(node).transform === 'none'"
        )
        resources.evaluate("node => node.open = true")
        assert page.locator(".nav-item [data-i18n]").evaluate_all("""nodes => nodes.every(node =>
            node.clientWidth >= node.scrollWidth
            && getComputedStyle(node).fontSize === getComputedStyle(node.parentElement).fontSize)
        """)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        maybe_screenshot(
            page, tmp_path / f"workspace-zh-CN-{width}.png", full_page=True, animations="disabled"
        )
        if width < 600:
            page.locator("#rail-toggle").click()
            maybe_screenshot(
                page,
                tmp_path / f"workspace-home-zh-CN-{width}.png",
                full_page=True,
                animations="disabled",
            )

        page.reload(wait_until="domcontentloaded")
        expect(page.locator("html")).to_have_attribute("lang", "zh-CN")
        expect(page.locator("[data-language-select]")).to_have_value("zh-CN")
        page.goto(base + f"/monitor?campaign={campaign}", wait_until="domcontentloaded")
        expect(page.locator("#root-hypothesis")).to_have_text("Untranslated scientific hypothesis")
        expect(page.locator("html")).to_have_attribute("lang", "zh-CN")
        expect(page.locator('[data-i18n="ui.claims"]')).to_have_text("论断")
        expect(page.locator("#new-run-button")).to_have_text("新建假设")
        page.evaluate("renderExecutions()")
        expect(page.locator("#execution-list")).to_contain_text("尚未记录数值计算运行")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        maybe_screenshot(
            page, tmp_path / f"monitor-zh-CN-{width}.png", full_page=True, animations="disabled"
        )
        choose_language(page, "en")
        expect(page.locator('[data-i18n="ui.claims"]')).to_have_text("Claims")
        expect(page.locator("#root-hypothesis")).to_have_text("Untranslated scientific hypothesis")
        page.go_back(wait_until="domcontentloaded")
        expect(page.locator("html")).to_have_attribute("lang", "en")
        expect(page.locator('[data-i18n="workspace.homeIntro"]')).to_have_text(
            "What are we investigating?"
        )
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("[data-language-select]")).to_have_value("en")
        page.close()
        reopened = context.new_page()
        reopened.goto(base + "/workspace", wait_until="domcontentloaded")
        expect(reopened.locator("html")).to_have_attribute("lang", "en")
        assert reopened.evaluate("localStorage.getItem('simjecture-language')") == "en"
        reopened.close()


def test_subagent_panel_and_micro_study_links_switch_in_place(language_site, language_page):
    base, project, _ = language_site
    page, expect = language_page
    job = {"id": "grid-task", "name": "Grid convergence", "kind": "simulation",
           "subagent": True, "status": "running", "live": True}
    with httpx.Client(base_url=base, trust_env=False) as client:
        record = client.get("/api/workspace/project", params={"id": project}).json()
    record["simulations"] = [job]
    record["messages"] = [{
        "role": "assistant", "turn": 1, "running": True, "preview": "Checking the grid.",
        "events": [{"type": "tool", "name": "run_subagents"}],
        "activity": {"label": "Running subagents", "detail": "Grid convergence"},
        "links": [
            {"kind": "simulation", "subagent": True, "simulation": job["id"], "label": job["name"]},
            {"kind": "study", "micro_study": True, "campaign": "mesh-study", "label": "Mesh study"},
        ],
    }]
    page.route("**/api/workspace/project?*", lambda route: route.fulfill(json=record))
    page.route("**/api/workspace/simulation?*", lambda route: route.fulfill(json=job))
    page.goto(
        base + "/workspace#" + urlencode({"project": project, "view": "interactive"}),
        wait_until="domcontentloaded",
    )
    page.locator("#subagent-toggle").click()
    row = page.locator("#subagent-list a")
    row.focus()
    href = row.get_attribute("href")
    for locale, count, status, detail, activity, summary, links in [
        ("zh-CN", "1 项进行中", "运行中", "隔离运行的子智能体", "正在运行子智能体任务",
         "1 次操作", ["子智能体任务", "微型研究"]),
        ("en", "1 active", "running", "Isolated subagent", "Running subagents",
         "1 action", ["SUBAGENT TASK", "MICRO-STUDY"]),
    ]:
        page.evaluate("locale => SimjectureI18n.setLanguage(locale)", locale)
        expect(row).to_be_focused()
        expect(row).to_have_attribute("href", href)
        expect(row).to_have_attribute("data-status", "running")
        expect(row.locator("small")).to_have_text(status)
        expect(row.locator("span")).to_have_text("Grid convergence")
        expect(page.locator("#subagent-count")).to_have_text(count)
        expect(page.locator("#simulation-detail .run-meta")).to_contain_text(detail)
        expect(page.locator("#messages .agent-progress")).to_contain_text(activity)
        expect(page.locator("#messages summary").first).to_have_text(summary)
        expect(page.locator("#messages .link-category")).to_have_text(links)
        expect(page.locator("#messages .live-answer")).to_have_text("Checking the grid.")


def test_dynamic_help_preserves_draft_nodes_and_expanded_details(language_site, language_page):
    base, project, _ = language_site
    page, expect = language_page
    page.goto(
        base + "/workspace#" + urlencode({"project": project, "view": "interactive"}),
        wait_until="domcontentloaded",
    )
    expect(page.locator("#project-title")).to_have_text("Untranslated research conversation")
    page.locator("#chat-input").fill("Do not translate or replace this draft")
    draft = page.locator("#chat-input").element_handle()
    folder = page.locator("#project-files + details")
    folder.evaluate("node => node.open = true")
    choose_language(page, "zh-CN")
    expect(page.locator("#project-files")).to_contain_text("智能体创建的文件")
    expect(page.locator("#brief-summary")).to_have_text(
        "尚未规划研究。问题明确后，可打开自主研究。"
    )
    # Exercise the same renderer used by polling, after the language has changed.
    page.evaluate("renderProject()")
    expect(page.locator("#project-files")).to_contain_text("智能体创建的文件")
    expect(page.locator("#solver-development-help")).to_contain_text("求解器副本")
    # Research data stays English even when it happens to match a UI catalog entry.
    page.evaluate("""() => {
        state.project.brief = {question: 'What are we investigating?'};
        renderProject();
    }""")
    expect(page.locator("#brief-summary")).to_have_text("What are we investigating?")
    choose_language(page, "en")
    expect(page.locator("#project-files")).to_have_text(
        "Files you upload and files your agent creates appear here."
    )
    expect(page.locator("#chat-input")).to_have_value("Do not translate or replace this draft")
    assert draft.evaluate("node => node === document.getElementById('chat-input')")
    assert folder.evaluate("node => node.open")
    expect(page.locator("#project-title")).to_have_text("Untranslated research conversation")


def test_open_tabs_share_language_and_storage_removal(language_site, language_page):
    base, _, campaign = language_site
    page, expect = language_page
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    expect(page.locator("#account-button")).to_be_enabled()
    monitor = page.context.new_page()
    monitor.goto(base + f"/monitor?campaign={campaign}", wait_until="domcontentloaded")
    expect(monitor.locator("#root-hypothesis")).to_have_text("Untranslated scientific hypothesis")
    choose_language(page, "zh-CN")
    expect(monitor.locator("html")).to_have_attribute("lang", "zh-CN")
    expect(monitor.locator("[data-language-select]")).to_have_value("zh-CN")
    choose_language(monitor, "en")
    expect(page.locator("html")).to_have_attribute("lang", "en")
    choose_language(page, "zh-CN")
    expect(monitor.locator("html")).to_have_attribute("lang", "zh-CN")
    monitor.evaluate("localStorage.removeItem('simjecture-language')")
    expect(page.locator("html")).to_have_attribute("lang", "en")
    # Returning to a cached page re-reads preferences without writing a default.
    monitor.evaluate("dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
    expect(monitor.locator("html")).to_have_attribute("lang", "en")
    assert monitor.evaluate("localStorage.getItem('simjecture-language')") is None


def test_missing_chinese_copy_falls_back_to_english(language_site, language_page):
    base, _, _ = language_site
    page, expect = language_page
    page.route("**/assets/language/zh-CN.json", lambda route: route.fulfill(json={
        "workspace.interactiveSummary": "运行代码与仿真。", "ui.new-conversation": 42,
    }))
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    expect(page.locator("#account-button")).to_be_enabled()
    choose_language(page, "zh-CN")
    expect(page.locator('[data-i18n="workspace.homeIntro"]')).to_have_text(
        "What are we investigating?"
    )
    expect(page.locator('[data-i18n="workspace.interactiveSummary"]')).to_contain_text(
        "运行代码与仿真"
    )
    expect(page.locator("#new-project")).to_have_text("＋ New conversation")
    assert page.evaluate(
        "SimjectureI18n.label('budget_exhausted', 'budget exhausted')"
    ) == "budget exhausted"
    assert page.evaluate("SimjectureI18n.t('unknown.message')") == "unknown.message"


def test_unsupported_preferences_use_english(language_site, language_page):
    base, _, _ = language_site
    page, expect = language_page
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    for saved in ("fr", "zh", ""):
        page.evaluate("v => localStorage.setItem('simjecture-language', v)", saved)
        page.reload(wait_until="domcontentloaded")
        page.evaluate("SimjectureI18n.ready")
        expect(page.locator("html")).to_have_attribute("lang", "en")
        expect(page.locator("[data-language-select]")).to_have_value("en")
        assert page.evaluate("localStorage.getItem('simjecture-language')") == saved


def test_language_switch_works_when_storage_is_blocked(language_site, language_page):
    base, _, _ = language_site
    page, expect = language_page
    page.add_init_script("""
        Object.defineProperty(window, 'localStorage', {
          get() { throw new DOMException('Storage blocked', 'SecurityError'); }
        });
    """)
    page.goto(base + "/monitor", wait_until="domcontentloaded")
    expect(page.locator("[data-language-select]")).to_be_enabled()
    expect(page.locator("html")).to_have_attribute("lang", "en")
    choose_language(page, "zh-CN")
    expect(page.locator("html")).to_have_attribute("lang", "zh-CN")
    choose_language(page, "en")
    expect(page.locator("html")).to_have_attribute("lang", "en")


def test_bound_labels_keep_children_focus_and_raw_content(language_site, language_page):
    base, _, _ = language_site
    page, expect = language_page
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    page.evaluate("SimjectureI18n.ready")
    page.evaluate("""() => {
        const label = document.createElement('label'); label.id = 'bound-label';
        SimjectureI18n.text(label, 'ui.reason');
        const input = document.createElement('input'); input.id = 'bound-input';
        input.value = 'running {p0} <b>unchanged</b>';
        label.append(input); document.body.append(label); input.focus();
        window.boundInput = input;
        const raw = document.createElement('p'); raw.id = 'raw-ui-word';
        raw.dataset.i18n = 'ui.reason';
        SimjectureI18n.content(raw, 'Reason'); document.body.append(raw);
        const report = document.createElement('div'); report.id = 'raw-ui-markdown';
        report.dataset.i18n = 'ui.loading-campaign';
        SimjectureI18n.render(report, 'Reason', text => report.textContent = text);
        document.body.append(report);
        SimjectureI18n.attribute(input, 'placeholder',
          () => SimjectureI18n.t('ui.reason'));
        SimjectureI18n.attribute(input, 'title',
          () => SimjectureI18n.t('ui.reason'));
        // A poll rebinds the label after the input has been appended.
        SimjectureI18n.text(label, 'ui.reason');
        SimjectureI18n.setLanguage('zh-CN');
    }""")
    expect(page.locator("#bound-label")).to_have_text("原因")
    expect(page.locator("#bound-input")).to_have_attribute("placeholder", "原因")
    expect(page.locator("#bound-input")).to_have_attribute("title", "原因")
    expect(page.locator("#bound-input")).to_be_focused()
    expect(page.locator("#raw-ui-word")).to_have_text("Reason")
    expect(page.locator("#raw-ui-markdown")).to_have_text("Reason")
    assert page.evaluate("boundInput === document.getElementById('bound-input')")
    expect(page.locator("#bound-input")).to_have_value("running {p0} <b>unchanged</b>")
    # Parameter contents are literal text, never HTML or recursively substituted.
    assert page.evaluate("""() => {
        SimjectureMessages['test.template'] = {en:'{name}: {value}', 'zh-CN':'{name}：{value}'};
        const node = document.createElement('p'); document.body.append(node);
        SimjectureI18n.text(node, 'test.template',
          {name:'{value}', value:'<img onerror=alert(1)>'});
        return node.childElementCount === 0
          && node.textContent === '{value}：<img onerror=alert(1)>';
    }""")
    page.evaluate("""() => {
        SimjectureI18n.attribute(boundInput, 'title', () => null);
        SimjectureI18n.setLanguage('en');
    }""")
    expect(page.locator("#bound-label")).to_have_text("Reason")
    expect(page.locator("#bound-input")).to_be_focused()
    assert page.locator("#bound-input").get_attribute("title") is None


def test_budget_dialog_live_switch_and_exact_payload(language_site, language_page):
    base, _, campaign = language_site
    page, expect = language_page
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    expect(page.locator("#account-button")).to_be_enabled()
    page.evaluate(
        """campaign => {
        window.budgetFixture = {supported:true, deadline:1900000000, remaining_seconds:3600,
            can_extend:true, operating_limits:{worker_action_limit:7, worker_checkpoint_seconds:90,
              review_seconds:120}};
        StudyBudget.open({campaign, budget:budgetFixture,
            submit:async payload => {window.budgetPayload = payload; return {};},
            onSaved:async()=>{}});
    }""",
        campaign,
    )
    dialog = page.locator("dialog[open]")
    expect(dialog).to_have_attribute("aria-label", "Extend study time")
    amount = dialog.locator('input[type="number"]')
    amount.fill("2.5")
    dialog.locator("textarea").fill("Keep this user reason in English")
    field = amount.element_handle()
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(dialog).to_have_attribute("aria-label", "延长研究时间")
    expect(dialog.locator('button[type="submit"]')).to_have_text("增加 2.5 小时")
    expect(amount).to_have_value("2.5")
    assert field.evaluate("node => node.isConnected")
    page.evaluate("SimjectureI18n.setLanguage('en')")
    expect(dialog.locator('button[type="submit"]')).to_have_text("Add 2.5 hours")
    dialog.locator('button[type="submit"]').click()
    payload = page.evaluate("budgetPayload")
    assert payload.pop("request_key")
    assert payload == dict(
        campaign=campaign,
        hours=2.5,
        reason="Keep this user reason in English",
        expected_deadline=1900000000,
    )
    page.evaluate(
        """campaign => {
        const root = document.createElement('section'); root.id = 'budget-settings';
        document.body.append(root);
        StudyBudget.render(root, {campaign, budget:budgetFixture, readonly:false,
            submitLimits:async payload => {window.limitPayload = payload;},
            onLimitsSaved:async()=>{}});
    }""",
        campaign,
    )
    page.locator("#budget-settings").get_by_role("button", name="Run settings").click()
    dialog = page.locator("dialog[open]")
    fields = dialog.locator('input[type="number"]')
    fields.nth(0).fill("9")
    dialog.locator("textarea").fill("English operator rationale")
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(dialog).to_have_attribute("aria-label", "研究运行设置")
    expect(fields.nth(0)).to_have_value("9")
    expect(dialog.locator("label").first).to_contain_text("执行智能体每轮操作数")
    dialog.locator('button[type="submit"]').click()
    assert page.evaluate("limitPayload") == dict(
        campaign=campaign,
        limits=dict(worker_action_limit=9, worker_checkpoint_seconds=90, review_seconds=120),
        reason="English operator rationale",
    )


def test_monitor_dialog_accessibility_and_state_unchanged(language_site, language_page):
    base, _, campaign = language_site
    page, expect = language_page
    page.goto(base + f"/monitor?campaign={campaign}")
    expect(page.locator("#root-hypothesis")).to_have_text("Untranslated scientific hypothesis")
    before = page.evaluate("JSON.stringify(state.snapshot)")
    page.locator("#new-run-button").click()
    dialog = page.locator("#new-run-dialog")
    draft = dialog.locator('textarea[name="hypothesis"]')
    draft.fill("running: this scientific hypothesis stays English")
    model = page.locator("#launch-model")
    model.fill("fixture-model")
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    # Read synchronously: polling must not mask a placeholder overwriting research.
    assert page.evaluate("document.getElementById('root-hypothesis').textContent") == (
        "Untranslated scientific hypothesis"
    )
    expect(dialog.locator("h2")).to_have_text("向 Simjecture 提出一个假设")
    expect(draft).to_have_value("running: this scientific hypothesis stays English")
    expect(model).to_have_value("fixture-model")
    expect(page.locator("#theme-button")).to_have_attribute("aria-label", re.compile("主题"))
    assert page.evaluate("JSON.stringify(state.snapshot)") == before
    assert page.evaluate("""() => {
        const n=document.createElement('span');setBadge(n,'budget_exhausted','budget_exhausted');
        document.body.append(n);window.rawStatusBadge=n;
        return n.dataset.status==='budget_exhausted' && n.textContent==='预算已耗尽';
    }""")
    page.evaluate("SimjectureI18n.setLanguage('en')")
    assert page.evaluate("rawStatusBadge.textContent") == "budget exhausted"
    assert page.evaluate("rawStatusBadge.dataset.status") == "budget_exhausted"
    expect(draft).to_have_value("running: this scientific hypothesis stays English")


def test_monitor_preserves_raw_english_status_tokens(language_site, language_page):
    base, _, campaign = language_site
    page, expect = language_page
    page.goto(base + f"/monitor?campaign={campaign}")
    expect(page.locator("#root-hypothesis")).to_have_text("Untranslated scientific hypothesis")
    page.evaluate("""() => {
        state.pollInFlight = true;
        state.campaigns[0].execution_status = 'budget_exhausted';
        state.snapshot.claim_graph.nodes[0].status = 'budget_exhausted';
        state.snapshot.engine = {
            name: 'dsh', mode: 'minimal', status: 'budget_exhausted',
            current_activity: 'budget_exhausted',
            activity: [{kind: 'session', status: 'budget_exhausted'}],
            report_assessments: [{status: 'review_pending', report: 'report.md'}],
            finalization: {reserve_seconds: 60, phase: 'report_finalizing',
                           report_status: 'not_started', compute_deadline: 1800000000},
        };
        renderCampaignPicker(); renderGraph(true);
        renderLoopProgress(state.snapshot); renderResearchTrace();
    }""")
    original = page.evaluate("JSON.stringify([state.campaigns, state.snapshot])")
    for language, text in [("en", "budget_exhausted"), ("zh-CN", "预算已耗尽"),
                           ("en", "budget_exhausted")]:
        page.evaluate("language => SimjectureI18n.setLanguage(language)", language)
        expect(page.locator("#campaign-select option").first).to_contain_text(text)
        expect(page.locator("#claim-graph .node-status").first).to_have_text(text)
        expect(page.locator("#claim-graph .graph-node").first).to_have_attribute(
            "data-status", "budget_exhausted"
        )
        expect(page.locator("#loop-progress .role-badge")).to_have_text(text)
        expect(page.locator("#research-trace .trace-event small").first).to_have_text(text)
        assert page.evaluate("SimjectureI18n.label('New_Status_V2')") == "New_Status_V2"
        assert page.evaluate("JSON.stringify([state.campaigns, state.snapshot])") == original
        if language == "en":
            expect(page.locator(".report-assessments strong")).to_have_text(
                "Report review pending · frozen version"
            )
            expect(page.locator("#research-trace")).to_contain_text(
                "report_finalizing · report not started"
            )
    # Existing views that deliberately prettify status tokens retain that choice.
    assert page.evaluate(
        "SimjectureI18n.label('budget_exhausted', 'budget exhausted')"
    ) == "budget exhausted"


def test_dynamic_fallbacks_and_evidence_badges_preserve_raw_records(language_site, language_page):
    base, _, campaign = language_site
    page, expect = language_page
    page.goto(base + f"/monitor?campaign={campaign}")
    expect(page.locator("#root-hypothesis")).to_have_text("Untranslated scientific hypothesis")
    page.evaluate("""() => {
        state.pollInFlight = true;
        state.snapshot.engine = {mode:'minimal',
            finalization:{reserve_seconds:60, compute_deadline:1800000000},
            execution_costs:[{id:'fixture', source:'solver.py', machine:'local',
                              status:'succeeded', wall_seconds:2}]};
        state.snapshot.snapshot.latest_heartbeat = {age_seconds:null};
        state.snapshot.formatted.heartbeat_age = 'unknown';
        renderMetrics(state.snapshot); renderResearchTrace();
        for (const sufficient of [true, false]) {
            const card = evidenceCard({observation_sufficient:sufficient}, 'fixture');
            card.dataset.fallbackFixture = '';
            document.getElementById('claim-inspector').append(card);
        }
    }""")
    original = page.evaluate("JSON.stringify(state.snapshot)")
    for language, badges, report, recorded in [
        ("en", ["sufficient", "limited"], "research · report not started", "recorded"),
        ("zh-CN", ["充足", "有限"], "研究 · 报告未开始", "已记录"),
        ("en", ["sufficient", "limited"], "research · report not started", "recorded"),
    ]:
        page.evaluate("language => SimjectureI18n.setLanguage(language)", language)
        labels = page.locator("[data-fallback-fixture] .status-badge")
        expect(labels).to_have_text(badges)
        expect(labels.nth(0)).to_have_attribute("data-status", "supported")
        expect(labels.nth(1)).to_have_attribute("data-status", "unresolved")
        expect(page.locator("#research-trace .research-director")).to_contain_text(report)
        expect(page.locator("#metric-heartbeat")).to_have_text(
            "最近心跳：未知" if language == "zh-CN" else "Heartbeat unknown"
        )
        cost = page.locator("#research-trace .scientific-progress .trace-event").first
        expect(cost).to_contain_text(recorded)
        expect(cost).to_contain_text("local")
        expect(cost).to_contain_text("solver.py")
        assert page.evaluate("JSON.stringify(state.snapshot)") == original

    page.goto(base + "/workspace", wait_until="domcontentloaded")
    expect(page.locator("#account-button")).to_be_enabled()
    page.evaluate("""() => {
        state.tools.push({id:'fixture-finished', name:'Fixture', installed:false});
        announceToolResult('fixture-finished');
    }""")
    for language, text in [
        ("en", "Fixture: setup finished."), ("zh-CN", "Fixture：配置已完成。"),
        ("en", "Fixture: setup finished."),
    ]:
        page.evaluate("language => SimjectureI18n.setLanguage(language)", language)
        expect(page.locator("#toast")).to_have_text(text)


def test_failed_connection_message_switches_while_preserving_server_error(
    language_site, language_page
):
    base, _, _ = language_site
    page, expect = language_page
    requests = []
    page.route("**/api/workspace/api-settings", lambda route: requests.append(route))
    page.goto(base + "/workspace#settings", wait_until="domcontentloaded")
    expect(page.locator("#account-button")).to_be_enabled()
    page.locator("#save-connection").click()
    status = page.locator("#connection-result")
    expect(status).to_have_text("Saving API connection…")
    choose_language(page, "zh-CN")
    expect(status).to_have_text("正在保存 API 连接……")
    requests[0].fulfill(status=503, json={"error": "Connection lost"})
    expect(status).to_have_text("连接未保存：Connection lost")
    choose_language(page, "en")
    expect(status).to_have_text("Connection not saved: Connection lost")


def test_workspace_api_payload_does_not_depend_on_language(language_site, language_page):
    base, project, _ = language_site
    page, expect = language_page
    page.goto(
        base + "/workspace#" + urlencode({"project": project, "view": "interactive"}),
        wait_until="domcontentloaded",
    )
    expect(page.locator("#project-title")).to_have_text("Untranslated research conversation")
    payloads = []

    def capture(route):
        payloads.append(route.request.post_data_json)
        route.fulfill(json={"ok": True})

    page.route("**/api/workspace/i18n-fixture", capture)
    payload = dict(
        project=project,
        status="running",
        reasoning_effort="high",
        machine_ids=["local"],
        message="Keep user and research content in English",
    )
    before = page.evaluate("JSON.stringify(state.project)")
    page.evaluate("payload => api('i18n-fixture', payload)", payload)
    choose_language(page, "zh-CN")
    assert page.evaluate("JSON.stringify(state.project)") == before
    page.evaluate("payload => api('i18n-fixture', payload)", payload)
    choose_language(page, "en")
    assert payloads == [payload, payload]
    assert page.evaluate("JSON.stringify(state.project)") == before


def test_machine_form_keeps_persisted_default_name_in_both_languages(language_site, language_page):
    base, _, _ = language_site
    page, expect = language_page
    payloads = []

    def capture(route):
        payloads.append(route.request.post_data_json)
        route.fulfill(status=400, json={"error": "Fixture: no machine was saved"})

    page.route("**/api/workspace/save-machine", capture)
    page.goto(base + "/workspace#machines", wait_until="domcontentloaded")
    expect(page.locator("#account-button")).to_be_enabled()
    for language in ["en", "zh-CN"]:
        page.evaluate("language => SimjectureI18n.setLanguage(language)", language)
        page.evaluate("fillMachine()")
        page.locator("#machine-advanced").evaluate("node => node.open = true")
        page.locator("#machine-kind").select_option("local")
        page.locator("#save-machine").click()
        expect(page.locator("#machine-form-error")).to_have_text("Fixture: no machine was saved")
        page.locator("#cancel-machine-editor").click()
    expected = dict(
        id="local", kind="local", label="This computer", python="python3",
        config=dict(execution_backend="bubblewrap", capabilities=[]),
    )
    assert payloads == [expected, expected]


def test_tour_and_model_summary_update_without_replacing_controls(language_site, language_page):
    base, _, _ = language_site
    page, expect = language_page
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    expect(page.locator("#home-backend")).to_be_attached()
    page.evaluate("WorkspaceTour.start()")
    expect(page.locator("#tour-title")).to_have_text("Ask your agent anything")
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(page.locator("#tour-title")).to_have_text("向智能体提问")
    expect(page.locator(".tour-skip")).to_have_text("跳过引导")
    expect(page.locator("#tour-body")).to_contain_text("描述一个问题")
    page.locator(".tour-next").click()
    page.evaluate("SimjectureI18n.setLanguage('en')")
    expect(page.locator(".tour-skip")).to_have_text("Skip tour")
    page.evaluate("WorkspaceTour.stop()")
    expect(page.locator("#home-agent-picker")).to_be_enabled()
    expect(page.locator('#home-model option[value="__custom__"]')).to_be_attached()
    page.evaluate("""() => {
        document.getElementById('home-model').value='__custom__';
        document.getElementById('home-custom-model').value='my-exact-model';
        WorkspaceComposer.refresh('home');
    }""")
    expect(page.locator("#home-agent-picker .agent-picker-summary")).to_have_text("my-exact-model")
    # Switch in place: this checks translation, not navigation to the Settings picker.
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(page.locator("#home-agent-picker .agent-picker-summary")).to_have_text("my-exact-model")
    expect(page.locator("#home-custom-model")).to_have_value("my-exact-model")


def test_source_audit_distinguishes_copy_from_data(tmp_path, monkeypatch, capsys):
    script = Path(__file__).resolve().parents[1] / "scripts/check_web_i18n.py"
    spec = importlib.util.spec_from_file_location("check_web_i18n", script)
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    monkeypatch.setattr(audit, "STATIC", tmp_path)
    (tmp_path / "fixture.html").write_text("""
        <span data-i18n="ui.reason">Reason</span>
        <button>run</button><input placeholder="Describe the task">
        <code>research/RESULTS.md</code>
    """)
    (tmp_path / "fixture.js").write_text("""
        // Ignore this English comment and /a regular expression/.
        const matcher = /[{}"']/;
        const route = "/api/fixture", status = "running";
        const request = {prompt: "Keep these scientific instructions in English"};
        node.textContent = "loading";
        node.setAttribute("aria-label", "dismiss");
        node.append(el("button", "start"));
        const copy = enabled ? "Open report" : "Close report";
        const nested = `Progress ${enabled ? `Batch ${count} checked` : "Still waiting"}`;
        const html = "<p>Generated interface help</p>";
        const localized = SimjectureI18n.message("ui.reason");
        const fallback = SimjectureI18n.label(value) || "recorded";
        const label = check ? SimjectureI18n.t("ui.reason") : "setup";
    """)
    (tmp_path / "vendor").mkdir()
    (tmp_path / "vendor/third-party.js").write_text('node.textContent = "Vendor label"')
    records = audit.audit()
    pending = {row["text"] for row in records if row["category"] == "unresolved"}
    assert pending >= {
        "run",
        "Describe the task",
        "loading",
        "dismiss",
        "start",
        "Open report",
        "Close report",
        "Batch {value} checked",
        "Still waiting",
        "Generated interface help",
        "recorded",
        "setup",
    }
    assert not any(row["text"] == "Vendor label" for row in records)
    assert any(row["text"] == "ui.reason" and row["category"] == "localized" for row in records)
    technical = {row["text"] for row in records if row["category"] == "technical"}
    assert {"/api/fixture", "running", "research/RESULTS.md"} <= technical
    assert "Keep these scientific instructions in English" in technical
    monkeypatch.setattr(sys, "argv", [str(script), "--check", "--json"])
    assert audit.main() == 1
    assert json.loads(capsys.readouterr().out)["counts"]["unresolved"] >= 10


def test_builtin_descriptions_and_status_labels_remain_live(language_site, language_page):
    base, _, campaign = language_site
    page, expect = language_page
    page.goto(base + "/workspace#tools", wait_until="domcontentloaded")
    description = page.locator('[data-tool="freecad"] .research-tool-description')
    expect(description).to_have_text("Parametric CAD and STEP geometry")
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(description).to_have_text("参数化 CAD 与 STEP 几何建模")
    expect(description).to_have_attribute("title", "参数化 CAD 与 STEP 几何建模")
    # A user-defined tool or new server wording passes through the explicit boundary.
    assert page.evaluate("""() => {
        const raw = 'This custom tool description must remain English';
        return SimjectureI18n.known('ui.tool-description.freecad', raw) === raw;
    }""")
    page.evaluate("SimjectureI18n.setLanguage('en')")
    expect(description).to_have_text("Parametric CAD and STEP geometry")
    page.goto(base + f"/monitor?campaign={campaign}")
    expect(page.locator("#root-hypothesis")).to_have_text("Untranslated scientific hypothesis")
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(page.locator("#metric-claims-detail")).to_contain_text("科学")
    expect(page.locator("#research-trace")).to_contain_text("仅统计 token 用量")
    expect(page.locator("#research-trace")).to_contain_text("暂无模型用量数据")
    expect(page.locator("#claim-graph .node-id")).to_have_text("科学")
    expect(page.locator("#root-hypothesis")).to_have_text("Untranslated scientific hypothesis")


def test_lean_catalog_card_and_details_translate_without_changing_setup(
    language_site, language_page
):
    base, _, _ = language_site
    page, expect = language_page
    english = next(description for name, _, description, _ in CATALOGUE if name == "lean")
    page.goto(base + "/workspace#tools", wait_until="domcontentloaded")
    card = page.locator('[data-tool="lean"]')
    description = card.locator(".research-tool-description")
    expect(description).to_have_text(english)
    setup = page.evaluate("setupGuideText({id:'lean'})")
    assert "simjecture install lean" in setup
    assert "simjecture doctor --profile lean" in setup
    original = page.evaluate("JSON.stringify(state.tools.find(tool => tool.id === 'lean'))")
    card.click()
    expect(page.locator("#tool-details-dialog")).to_be_visible()
    for language, text in [("zh-CN", "形式化定理验证与数值方法证明"), ("en", english)]:
        page.evaluate("language => SimjectureI18n.setLanguage(language)", language)
        expect(description).to_have_text(text)
        expect(description).to_have_attribute("title", text)
        expect(page.locator("#tool-details-dialog")).to_contain_text(text)
        assert page.evaluate("setupGuideText({id:'lean'})") == setup
        assert page.evaluate(
            "JSON.stringify(state.tools.find(tool => tool.id === 'lean'))"
        ) == original


def test_monitor_launch_form_keeps_raw_contract(language_site, language_page):
    base, _, campaign = language_site
    page, expect = language_page
    payloads = []

    def capture(route):
        if route.request.method == "POST":
            payloads.append(route.request.post_data_json)
            route.fulfill(status=400, json={"error": "Fixture: no study was launched"})
        else:
            route.continue_()

    page.route("**/api/campaigns", capture)
    page.goto(base + f"/monitor?campaign={campaign}", wait_until="domcontentloaded")
    expect(page.locator("#new-run-button")).to_be_enabled()
    page.locator("#new-run-button").click()
    form = page.locator("#new-run-form")
    for language in ("en", "zh-CN"):
        payloads.clear()
        page.evaluate("language => SimjectureI18n.setLanguage(language)", language)
        form.locator('[name="backend"]').select_option("codex")
        form.locator('[name="model"]').fill("fixture-model")
        form.locator("#launch-solver-development").select_option("readonly")
        form.locator('[name="hypothesis"]').fill("Keep this hypothesis in English")
        form.locator('[name="instruction"]').fill("Keep exact scientific instructions")
        expected = page.evaluate("""() => {
            const data = Object.fromEntries(new FormData(document.getElementById('new-run-form')));
            return {mode:'minimal', backend:'codex', model:'fixture-model',
              execution_backend:data.execution_backend, capability_directory:null,
              hypothesis:'Keep this hypothesis in English',
              instruction:'Keep exact scientific instructions',
              campaign_id:null, max_wall_seconds:Number(data.max_wall_seconds),
              max_command_seconds:Number(data.max_command_seconds), allow_solver_development:false};
        }""")
        page.locator("#launch-button").click()
        expect(page.locator("#new-run-error")).to_have_text("Fixture: no study was launched")
        assert payloads == [expected]
        expect(form.locator('[name="hypothesis"]')).to_have_value("Keep this hypothesis in English")


def test_benchmark_switch_updates_labels_and_keeps_raw_effort_filter(language_site, language_page):
    base, _, _ = language_site
    page, expect = language_page
    page.goto(base + "/workspace#benchmarks", wait_until="domcontentloaded")
    expect(page.locator("#benchmark-tasks article")).to_have_count(2)
    expect(page.locator("#benchmark-leaderboard tbody tr").first).to_be_visible()
    expect(page.locator("#toast")).to_be_hidden()
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(page.locator("#benchmark-price-note")).to_contain_text("按公开标准 API token 费率估算")
    expect(page.locator("#benchmark-tasks")).to_contain_text("CSV 诊断数据")
    expect(page.locator("#benchmark-tasks")).to_contain_text("CSV 能量核算")
    expect(page.locator("#benchmark-task-tabs")).to_contain_text("RZ 等离子体诊断")
    expect(page.locator("#benchmark-task-brief")).to_contain_text("可复现分析")
    effort = page.locator("#benchmark-effort-filter")
    effort.select_option("high")
    expect(effort).to_have_value("high")
    label = page.evaluate("SimjectureI18n.label('high')")
    rows = page.locator("#benchmark-leaderboard tbody tr")
    expect(rows.first.locator(":scope > td").nth(2)).to_have_text(label)
    existing = rows.count()
    page.evaluate("SimjectureI18n.setLanguage('en')")
    expect(effort).to_have_value("high")
    expect(rows).to_have_count(existing)
    expect(rows.first.locator(":scope > td").nth(2)).to_have_text("high")
    expect(page.locator("#benchmark-task-brief")).to_contain_text("Write a reproducible analysis")
    expect(page.locator("#toast")).to_be_hidden()


def test_research_markdown_stays_raw_while_generated_controls_update(language_site, language_page):
    base, _, _ = language_site
    page, expect = language_page
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    page.evaluate("SimjectureI18n.ready")
    markdown = (
        "Reason\n\n```python\nprint('running')\n```\n\n"
        "![](https://example.invalid/empty.png)\n\n"
        "![Figure](https://example.invalid/caption.png)"
    )
    page.evaluate(
        """markdown => {
        const target = document.createElement('div'); target.id = 'rich-fixture';
        document.body.append(target);
        WorkspaceRich.render(target, markdown, null);
    }""",
        markdown,
    )
    target = page.locator("#rich-fixture")
    expect(target.locator("code")).to_have_text("print('running')\n")
    original_code = target.locator("code").text_content()
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(target.locator(".code-toolbar button")).to_have_text("复制")
    expect(target.locator(".code-toolbar button")).to_have_attribute("aria-label", "复制代码")
    expect(target.locator('a[href="https://example.invalid/empty.png"]')).to_have_text("图片")
    expect(target.locator('a[href="https://example.invalid/caption.png"]')).to_have_text("Figure")
    assert target.locator("code").text_content() == original_code
    expect(target.locator("p").first).to_have_text("Reason")
    page.evaluate("SimjectureI18n.setLanguage('en')")
    expect(target.locator(".code-toolbar button")).to_have_text("Copy")
    expect(target.locator('a[href="https://example.invalid/empty.png"]')).to_have_text("Figure")
    assert target.locator("code").text_content() == original_code


def test_legacy_stages_graph_values_and_contract_expansion_stay_stable(
    language_site, language_page
):
    base, _, campaign = language_site
    page, expect = language_page
    page.goto(base + f"/monitor?campaign={campaign}")
    expect(page.locator("#root-hypothesis")).to_have_text("Untranslated scientific hypothesis")
    page.evaluate("""() => {
        state.pollInFlight = true;
        const root = state.snapshot.claim_graph.nodes[0].id;
        state.snapshot.engine = {mode:'mvp'};
        state.snapshot.snapshot.loop_state = {stage:'commissioning', role:'researcher', cycle:1,
          status:'active', active_claim_id:root, detail:'Searching for a counterexample.'};
        state.snapshot.commissioning = {stages:[{id:'stage-fixture',node_type:'stage',
          stage:'commissioning',status:'pending',scientific_claim_id:root,
          claim_ids:[],binding_count:0}]};
        state.snapshot.claim_details[root].evidence_contracts = [
          {version:1, observable:'Keep scientific observation text in English'}];
        state.selectedClaim = root;
        renderLoopProgress(state.snapshot); renderInspector(); renderGraph(true);
        window.rawGraphFixture = JSON.stringify(graphData());
    }""")
    active = page.locator(".loop-stage.active")
    expect(active).to_have_attribute("data-stage", "commissioning")
    detail = page.locator(".contract-card details")
    detail.locator("summary").click()
    expect(detail).to_have_attribute("open", "")
    stage = page.locator('.graph-node[data-node-id="stage-fixture"]')
    edge = page.locator('.graph-edge-label[data-source="stage-fixture"]')
    stage.focus()
    original_stage = stage.element_handle()
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(stage).to_be_focused()
    expect(edge).to_have_text("提供证据支撑")
    assert original_stage.evaluate("node => node.isConnected")
    expect(active).to_have_attribute("data-stage", "commissioning")
    expect(active).to_have_text("调试验证")
    assert page.evaluate("JSON.stringify(graphData()) === rawGraphFixture")
    assert page.evaluate("""() => {
        const graph=graphData();
        return graph.edges.some(e=>e.relation==='enables evidence for')
          && graph.nodes.every(n=>typeof n.statement==='string');
    }""")
    # Polling an unchanged record must retain the same expansion identity.
    page.evaluate("renderInspector()")
    expect(detail).to_have_attribute("open", "")
    expect(detail.locator("summary")).to_have_text("观测量")
    expect(detail).to_contain_text("Keep scientific observation text in English")
    page.evaluate("""() => {
        state.snapshot.snapshot.loop_state.stage = 'repair';
        renderLoopProgress(state.snapshot);
    }""")
    expect(active).to_have_attribute("data-stage", "repair")
    page.evaluate("SimjectureI18n.setLanguage('en')")
    expect(edge).to_have_text("enables evidence for")
    expect(active).to_have_attribute("data-stage", "repair")
    expect(active).to_have_text("Repair")
    page.evaluate("renderInspector()")
    expect(detail).to_have_attribute("open", "")
    expect(detail.locator("summary")).to_have_text("Observable")


def test_guided_commissioning_keeps_technical_values_and_layout(language_site, language_page):
    base, _, campaign = language_site
    page, expect = language_page
    page.goto(base + f"/monitor?campaign={campaign}")
    expect(page.locator("#root-hypothesis")).to_have_text("Untranslated scientific hypothesis")
    values = ["fixture/capability", "fixture/program.py", "fixture/protocol.json", "fixed"]
    page.evaluate("""values => {
        state.pollInFlight = true;
        const root = state.snapshot.claim_graph.nodes[0].id;
        state.snapshot.commissioning = {guided:{available:true, name:'Fixture setup',
          description:'Keep this scientific description in English', capability:values[0],
          program_path:values[1], protocol_path:values[2], policy:values[3]}};
        window.guidedStage = {id:'stage-fixture',status:'pending',scientific_claim_id:root,
          claim_ids:[],binding_count:0,guided_available:true};
        window.guidedHost = document.createElement('section');
        guidedHost.id = 'guided-review-fixture'; document.body.append(guidedHost);
    }""", values)
    for language in ["en", "zh-CN", "en"]:
        page.evaluate("""language => {
            SimjectureI18n.setLanguage(language);
            guidedHost.replaceChildren();
            renderCommissioningInspector(guidedHost, guidedStage);
        }""", language)
        chips = page.locator("#guided-review-fixture .claim-metadata.compact")
        expect(chips.locator(".metadata-chip")).to_have_text(values)
        expect(chips).to_have_css("display", "flex")
        expect(chips).to_have_css("gap", "7px")


def test_tool_search_tracks_visible_language_and_category(language_site, language_page):
    base, _, _ = language_site
    page, expect = language_page
    page.goto(base + "/workspace#tools", wait_until="domcontentloaded")
    card = page.locator('[data-tool="lean"]')
    search = page.locator("#tool-search")
    expect(card).to_be_visible()
    search.fill("分析与数据")
    expect(card).to_be_hidden()
    choose_language(page, "zh-CN")
    expect(card).to_be_visible()
    search.fill("形式化定理验证")
    expect(card).to_be_visible()
    choose_language(page, "en")
    expect(card).to_be_hidden()
    expect(search).to_have_value("形式化定理验证")
    expect(page.locator("#tool-search-empty")).to_be_visible()
    search.fill("Lean")
    expect(card).to_be_visible()


def test_tools_keep_card_and_dialog_focus_after_language_change_and_poll(
    language_site, language_page
):
    base, _, _ = language_site
    page, expect = language_page
    page.goto(base + "/workspace#tools", wait_until="domcontentloaded")
    expect(page.locator(".research-tool-card").first).to_be_visible()
    page.evaluate("""() => {
        state.tools.push({id:'i18n-local-fixture',name:'Fixture runtime',installed:true,
          registered:false,variants:[{},{}],description:'Untranslated technical description'});
        renderToolsView();
        window.toolCard = document.querySelector('.research-tool-card');
        window.toolButton = toolCard.querySelector('button'); toolButton.focus();
        window.toolRevision = state.toolsRevision;
    }""")
    for language in ["zh-CN", "en"]:
        assert page.evaluate("""language => {
            SimjectureI18n.setLanguage(language);
            renderToolsView();
            return state.toolsRevision === toolRevision && toolCard.isConnected
              && document.activeElement === toolButton;
        }""", language)
    page.evaluate("""() => {
        window.detailTool = catalogTools().find(tool => tool.id === 'python');
        renderToolDetails(detailTool);
        document.getElementById('tool-details-dialog').showModal();
        window.detailButton = document.getElementById('close-tool-details');
        detailButton.focus();
        window.detailDescription = document.querySelector('#tool-details-body p');
    }""")
    assert page.evaluate("""() => {
        SimjectureI18n.setLanguage('zh-CN'); renderToolDetails(detailTool);
        return detailDescription.isConnected && document.activeElement === detailButton;
    }""")


def test_community_benchmark_missing_measurements_switch_in_place(language_site, language_page):
    base, _, _ = language_site
    page, expect = language_page
    page.goto(base + "/workspace#benchmarks", wait_until="domcontentloaded")
    expect(page.locator("#benchmark-leaderboard tbody tr").first).to_be_visible()
    page.evaluate("""async () => {
        const pack = await api('benchmarks');
        pack.official = null;
        const board = pack.local_leaderboard || pack.leaderboard;
        board.cohorts = [{id:'missing-measurements',scope:{task:'fixture',pack_version:pack.version,
          hardware:'fixture',budget_seconds:60,execution_backend:'fixture',
          harness_version:'fixture',runner_version:'fixture'},rows:[{
            agent:'fixture',agent_version:'fixture',model:'fixture',model_version:'fixture',
            settings:{reasoning_effort:'high'},receipts:[],pass_rate:0,passes:0,trials:1,
            pass_rate_95_interval:[0,1],provisional:true,pareto:false,
            deadline_misses:0,trials_without_price:1,median_verified_seconds:null,
            mean_trial_seconds:null,seconds_per_success:null,
            api_tokens_usd_per_success:null,reported_usd_per_success:null}]}];
        window.fixtureBoard = board;
        window.rawBoard = JSON.stringify(board);
        WorkspaceBenchmarks.render(pack,{readonly:true,hosted:false,
          api:()=>{},refresh:()=>{},toast:()=>{}});
        window.measurementSelector = '#benchmark-leaderboard tbody td:nth-child(4)';
        window.firstMeasurement = document.querySelector(measurementSelector);
    }""")
    for language, expected in [("en", "Unknown"), ("zh-CN", "未知"), ("en", "Unknown")]:
        page.evaluate("language => SimjectureI18n.setLanguage(language)", language)
        cells = page.locator("#benchmark-leaderboard tbody tr").first.locator(":scope > td")
        assert cells.all_text_contents()[3:7] == [expected] * 4
        assert page.evaluate("""() => JSON.stringify(fixtureBoard) === rawBoard
          && firstMeasurement === document.querySelector(measurementSelector)""")


def test_unchanged_language_does_not_rewrite_bound_dom(language_site, language_page):
    base, _, _ = language_site
    page, expect = language_page
    page.goto(base + "/workspace#benchmarks", wait_until="domcontentloaded")
    expect(page.locator("#benchmark-leaderboard tbody tr").first).to_be_visible()
    assert page.evaluate("""() => {
        const observer = new MutationObserver(()=>{});
        observer.observe(document,{subtree:true,childList:true,characterData:true,attributes:true});
        SimjectureI18n.setLanguage(SimjectureI18n.getLanguage());
        SimjectureI18n.apply();
        const count = observer.takeRecords().length;
        observer.disconnect(); return count;
    }""") == 0


def test_source_audit_exclusions_do_not_depend_on_installation_formatting(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts/check_web_i18n.py"
    spec = importlib.util.spec_from_file_location("check_web_i18n", script)
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    monkeypatch.setattr(audit, "STATIC", tmp_path)
    source = '''button.textContent = "New visible UI label";
async function assistInstallation(tool, diagnose=false) {
  // i18n-technical-start: generated agent request
  const steps = diagnose ? "Inspect the saved log" : "Install the tool";
  const project = await api("projects", { name: "Install fixture" });
  // i18n-technical-end
  button.textContent = "Another visible label";
}
'''
    for declaration in ["const steps = diagnose", "const steps =\n    diagnose"]:
        (tmp_path / "workspace.js").write_text(
            source.replace("const steps = diagnose", declaration)
        )
        records = audit.audit()
        assert {row["text"] for row in records if row["category"] == "unresolved"} == {
            "New visible UI label", "Another visible label"
        }
        assert {"Inspect the saved log", "Install the tool", "Install fixture"} <= {
            row["text"] for row in records if row["category"] == "technical"
        }
    (tmp_path / "workspace.js").write_text(source.replace("// i18n-technical-end", ""))
    with pytest.raises(ValueError, match="no end"):
        audit.audit()


def test_standalone_i18n_messages_fallback_and_missing_key_dom_safety(
    language_site, language_page
):
    base, _, _ = language_site
    page, expect = language_page
    raw_loader = (STATIC / "i18n-messages.js").read_text(encoding="utf-8")
    page.route(
        "**/assets/i18n-messages.js",
        lambda route: route.fulfill(content_type="text/javascript; charset=utf-8", body=raw_loader),
    )
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    page.evaluate("SimjectureI18n.ready")
    heading = page.locator('[data-i18n="workspace.homeIntro"]')
    expect(heading).to_have_text("What are we investigating?")
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    expect(heading).to_have_text("我们要研究什么？")

    page.route("**/assets/language/*.json", lambda route: route.abort())
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    page.evaluate("SimjectureI18n.ready")
    expect(heading).to_have_text("What are we investigating?")
    expect(page.locator("#first-request")).to_have_attribute(
        "placeholder", "Ask a question or describe your research…"
    )


def test_model_notes_and_fragment_fixes_translate_cleanly(
    language_site, language_page, english_catalog
):
    base, _, campaign = language_site
    page, expect = language_page
    page.goto(base + "/workspace", wait_until="domcontentloaded")
    expect(page.locator("#account-button")).to_be_enabled()
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    notes = {
        "local": english_catalog["workspace.modelNote.local"],
        "agy": english_catalog["workspace.modelNote.agy"],
        "noApi": english_catalog["workspace.modelNote.noApi"],
        "err": english_catalog["workspace.modelNote.apiListError"].replace(
            "{error}", "Timed out after 5s"
        ),
    }
    rendered = page.evaluate(
        """notes => ({
            local: String(localizeModelNote(notes.local)),
            agy: String(localizeModelNote(notes.agy)),
            noApi: String(localizeModelNote(notes.noApi)),
            err: String(localizeModelNote(notes.err)),
            schedule: SimjectureI18n.t(
                'benchmarks.scheduleSummary.other', {minutes: 3, repeats: 5}
            ),
            attempts: SimjectureI18n.t('benchmarks.viewAttempts.other', {count: 5}),
            apps: SimjectureI18n.t('tools.installedApps.other', {count: 2}),
            toast: SimjectureI18n.t('tools.readinessToast', {name: 'Lean'}),
            verdict: SimjectureI18n.t('workspace.reviewVerdictSummary', {
                decision: SimjectureI18n.t('ui.more-evidence-needed'),
                disposition: SimjectureI18n.label('inconclusive'),
                rationale: 'Missing holdout.'
            }),
        })""",
        notes,
    )
    assert "本地建议列表" in rendered["local"]
    assert "AGY CLI" in rendered["agy"]
    assert "“设置”" in rendered["noApi"]
    assert rendered["err"].startswith("无法列出模型，请输入服务商的模型 ID。")
    assert rendered["err"].endswith("Timed out after 5s")
    assert rendered["schedule"] == "时限 3 分钟 · 每个配置安排 5 次尝试"
    assert rendered["attempts"] == "查看 5 次尝试"
    assert rendered["apps"] == "2 个已安装应用"
    assert rendered["toast"] == "✓ Lean 已通过就绪检查。"
    assert rendered["verdict"] == "需要更多证据：结论不确定。Missing holdout."

    page.goto(base + f"/monitor?campaign={campaign}")
    page.evaluate("SimjectureI18n.setLanguage('zh-CN')")
    events = page.evaluate("""() => [
        engineEventSummary({kind: 'tool', tool: 'run_python', status: 'running'}),
        engineEventSummary({kind: 'engine', status: 'updated'}),
    ]""")
    assert events == ["正在调用 run_python：运行中。", "引擎：已更新。"]


def test_real_web_static_passes_source_audit():
    script = Path(__file__).resolve().parents[1] / "scripts/check_web_i18n.py"
    spec = importlib.util.spec_from_file_location("check_web_i18n", script)
    audit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audit)
    unresolved = [row for row in audit.audit() if row["category"] == "unresolved"]
    assert unresolved == []
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for JavaScript syntax checks")
    scripts = sorted(STATIC.glob("*.js"))
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
        list(pool.map(lambda js: subprocess.run([node, "--check", str(js)], check=True), scripts))


def test_known_server_copy_stays_in_sync_with_english_catalog(tmp_path, english_catalog):
    from conjecture_solver.llm_bench import leaderboard, official, pack
    from conjecture_solver.web.activity import describe_tool

    for tool_id, _, description, _ in CATALOGUE:
        assert english_catalog[f"ui.tool-description.{tool_id}"] == description
    for task_id, task in official.TASK_DESCRIPTIONS.items():
        for field in ("title", "description", "inputs"):
            assert english_catalog[f"ui.benchmark-official.{task_id}.{field}"] == task[field]
    for task_id, task in pack.TASKS.items():
        assert english_catalog[f"ui.benchmark-task.{task_id}.title"] == task["title"]

    assert leaderboard.summarize([])["cost_note"] == english_catalog["ui.benchmark-pricing-note"]
    study_status = (
        Path(__file__).resolve().parents[1] / "src/conjecture_solver/study_status.py"
    ).read_text(encoding="utf-8")
    assert english_catalog["ui.usage-cost-note"] in study_status

    workspace = Workspace(tmp_path)
    assert workspace.local_models("grok")["note"] == english_catalog["workspace.modelNote.local"]
    assert workspace.models("builtin")["note"] == english_catalog["workspace.modelNote.noApi"]
    for tool_name, key in (
        ("run_subagents", "activity.running-subagents"),
        ("subagent_status", "activity.checking-subagent"),
        ("run_micro_study", "activity.running-micro-study"),
        ("review_work", "activity.independent-review"),
    ):
        assert describe_tool(tool_name, {})["label"] == english_catalog[key]


def test_chinese_catalog_terminology_and_punctuation_guards():
    zh = json.loads((STATIC / "language/zh-CN.json").read_text(encoding="utf-8"))
    bad_terms = re.compile(
        r"(Machines 页面|Simulations 中|Connections 中|资格认定|形式化定理检查|状态上报)"
    )
    for key, text in zh.items():
        assert not re.search(r"[\u4e00-\u9fff]\.$", text), (key, text)
        assert not bad_terms.search(text), (key, text)
    assert zh["status.open"] == "未定论"
    assert zh["ui.tradeoff-dominated"] == "非前沿（被占优）"
