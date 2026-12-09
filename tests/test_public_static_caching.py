"""Hosted static asset caching, 304 ETag/IMS validation, versioning, and containment."""

from __future__ import annotations

import inspect
import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conjecture_solver.public import server as public_server
from conjecture_solver.public.routes_static import register_static_routes
from conjecture_solver.web.assets import (
    CACHE_CONTROL_IMMUTABLE,
    CACHE_CONTROL_NO_STORE,
    CACHE_CONTROL_SHORT,
    ENGLISH_CATALOG_SENTINEL,
    asset_version_hash,
    etag_matches,
    format_etag,
    is_not_modified,
    render_i18n_messages_asset,
    resolve_safe_static_file,
    version_hosted_html_urls,
)

_ASSET_URL_RE = re.compile(r"""\b(?:src|href)=["'](/(?:assets|public-assets)/[^"']+)["']""")
_SECURITY_HEADERS = (
    "content-security-policy",
    "x-content-type-options",
    "referrer-policy",
    "x-frame-options",
)


@pytest.fixture
def static_app():
    app = FastAPI()
    register_static_routes(app, headers=dict(public_server.HEADERS))
    return app


@pytest.fixture
def full_app(tmp_path):
    return public_server.create_app(tmp_path, dispatch=False, secure_cookies=False)


def _assert_security_headers(response) -> None:
    for header in _SECURITY_HEADERS:
        assert header in response.headers, f"missing {header}"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_static_route_handlers_are_sync_for_threadpool(static_app):
    static_paths = {
        "/",
        "/about",
        "/workspace",
        "/monitor",
        "/public-assets/{name}",
        "/assets/{name:path}",
        "/favicon.svg",
        "/favicon.ico",
    }
    found = set()
    for route in static_app.routes:
        path = getattr(route, "path", None)
        if path in static_paths:
            found.add(path)
            assert not inspect.iscoroutinefunction(route.endpoint), f"{path} must be sync def"
    assert found == static_paths


@pytest.mark.parametrize("route", ["/", "/workspace", "/monitor", "/about"])
def test_html_shells_are_no_store_and_version_asset_urls(static_app, route):
    client = TestClient(static_app)
    response = client.get(route)
    assert response.status_code == 200
    assert response.headers["cache-control"] == CACHE_CONTROL_NO_STORE
    _assert_security_headers(response)

    urls = _ASSET_URL_RE.findall(response.text)
    assert urls, f"expected asset URLs in {route}"
    for url in urls:
        split = urlsplit(url)
        versions = parse_qs(split.query).get("v")
        assert versions and len(versions[0]) == 8, f"expected 8-char ?v= on {url}"
        assert all(ch in "0123456789abcdef" for ch in versions[0])

    if route in {"/", "/workspace", "/monitor"}:
        assert any(u.startswith("/assets/hosted-session.js?v=") for u in urls)
        assert any(u.startswith("/assets/i18n-messages.js?v=") for u in urls)
    if route == "/about":
        assert any(u.startswith("/public-assets/app.js?v=") for u in urls)
        assert any(u.startswith("/public-assets/styles.css?v=") for u in urls)
        assert any(u.startswith("/public-assets/logo.svg?v=") for u in urls)

    # Every versioned URL emitted in the HTML shell must fetch as immutable.
    for sample_url in list(dict.fromkeys(urls))[:8]:
        asset_resp = client.get(sample_url)
        assert asset_resp.status_code == 200, sample_url
        assert asset_resp.headers["cache-control"] == CACHE_CONTROL_IMMUTABLE
        _assert_security_headers(asset_resp)

    # Local workspace.html on disk must never be mutated with ?v= query strings.
    raw_local_html = (public_server.WORKSPACE_STATIC / "workspace.html").read_text(encoding="utf-8")
    assert "?v=" not in raw_local_html


def test_cache_control_immutable_vs_short_and_vendor(static_app):
    headers_copy = dict(public_server.HEADERS)
    client = TestClient(static_app)

    # Vendor assets are always immutable even without ?v=.
    vendor = client.get("/assets/vendor/katex-0.18.4.min.js")
    assert vendor.status_code == 200
    assert vendor.headers["cache-control"] == CACHE_CONTROL_IMMUTABLE
    _assert_security_headers(vendor)

    # Unversioned and wrong-version assets get short max-age + stale-while-revalidate.
    cases = [
        (
            "/assets/workspace.js",
            asset_version_hash(public_server.WORKSPACE_STATIC / "workspace.js"),
        ),
        (
            "/assets/i18n-messages.js",
            render_i18n_messages_asset(public_server.WORKSPACE_STATIC)[1][:8],
        ),
        ("/assets/hosted.css", asset_version_hash(public_server.STATIC / "hosted.css")),
        ("/public-assets/app.js", asset_version_hash(public_server.STATIC / "app.js")),
        ("/public-assets/styles.css", asset_version_hash(public_server.STATIC / "styles.css")),
        ("/public-assets/logo.svg", asset_version_hash(public_server.STATIC / "logo.svg")),
        ("/favicon.svg", asset_version_hash(public_server.WORKSPACE_STATIC / "brand/favicon.svg")),
        ("/favicon.ico", asset_version_hash(public_server.WORKSPACE_STATIC / "brand/favicon.ico")),
        (
            "/assets/language/en.json",
            asset_version_hash(public_server.WORKSPACE_STATIC / "language/en.json"),
        ),
    ]
    for path, version in cases:
        unversioned = client.get(path)
        assert unversioned.status_code == 200, path
        assert unversioned.headers["cache-control"] == CACHE_CONTROL_SHORT
        _assert_security_headers(unversioned)

        mismatched = client.get(f"{path}?v=00000000")
        assert mismatched.status_code == 200, path
        assert mismatched.headers["cache-control"] == CACHE_CONTROL_SHORT

        matched = client.get(f"{path}?v={version}")
        assert matched.status_code == 200, path
        assert matched.headers["cache-control"] == CACHE_CONTROL_IMMUTABLE
        _assert_security_headers(matched)

    # Caller's HEADERS mapping must remain unmutated.
    assert headers_copy == public_server.HEADERS
    assert public_server.HEADERS["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    "path",
    [
        "/assets/workspace.js",
        "/assets/vendor/katex-0.18.4.min.js",
        "/assets/i18n-messages.js",
        "/assets/hosted.css",
        "/public-assets/app.js",
        "/public-assets/styles.css",
        "/public-assets/logo.svg",
        "/favicon.svg",
        "/favicon.ico",
        "/assets/language/en.json",
    ],
)
def test_etag_and_304_on_all_static_routes_including_weak_and_ims(static_app, path):
    client = TestClient(static_app)
    initial = client.get(path)
    assert initial.status_code == 200
    etag = initial.headers["etag"]
    last_modified = initial.headers["last-modified"]
    cache_control = initial.headers["cache-control"]
    assert etag.startswith('"') and etag.endswith('"')
    assert last_modified.endswith("GMT")

    # Strong ETag match -> 304 Not Modified.
    strong = client.get(path, headers={"If-None-Match": etag})
    assert strong.status_code == 304
    assert strong.content == b""
    assert strong.headers["etag"] == etag
    assert strong.headers["cache-control"] == cache_control
    _assert_security_headers(strong)

    # Weak Cloudflare-style W/"..." match -> 304 Not Modified.
    weak = client.get(path, headers={"If-None-Match": f"W/{etag}"})
    assert weak.status_code == 304
    assert weak.content == b""

    # Multi-ETag list + wildcard -> 304 Not Modified.
    multi = client.get(path, headers={"If-None-Match": f'"stale", W/{etag}'})
    assert multi.status_code == 304
    star = client.get(path, headers={"If-None-Match": "*"})
    assert star.status_code == 304

    # RFC 9110: mismatched If-None-Match overrides matching If-Modified-Since -> 200.
    precedence = client.get(
        path,
        headers={"If-None-Match": '"different-tag"', "If-Modified-Since": last_modified},
    )
    assert precedence.status_code == 200
    assert precedence.content == initial.content

    # If-Modified-Since alone matches -> 304; older date -> 200.
    ims_hit = client.get(path, headers={"If-Modified-Since": last_modified})
    assert ims_hit.status_code == 304
    assert ims_hit.content == b""
    ims_miss = client.get(path, headers={"If-Modified-Since": "Thu, 01 Jan 1970 00:00:00 GMT"})
    assert ims_miss.status_code == 200
    assert ims_miss.content == initial.content


def _seed_temp_static_dirs(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "web_static"
    pub = tmp_path / "pub_static"
    (ws / "language").mkdir(parents=True)
    (ws / "brand").mkdir(parents=True)
    (ws / "vendor").mkdir(parents=True)
    pub.mkdir(parents=True)

    (ws / "workspace.html").write_text(
        '<!doctype html><html lang="en"><head>'
        '<script src="/assets/i18n-messages.js"></script>'
        '<script src="/assets/app.js"></script>'
        "</head><body>v1</body></html>",
        encoding="utf-8",
    )
    (ws / "index.html").write_text(
        '<!doctype html><html lang="en"><head>'
        '<script src="/assets/app.js"></script>'
        "</head><body>mon</body></html>",
        encoding="utf-8",
    )
    (ws / "hosted-session.js").write_text("console.log('hosted');\n", encoding="utf-8")
    (ws / "app.js").write_text("console.log('app-v1');\n", encoding="utf-8")
    (ws / "vendor/lib.js").write_text("export const lib = 1;\n", encoding="utf-8")
    (ws / "i18n-messages.js").write_text(
        f"window.MSG = {ENGLISH_CATALOG_SENTINEL};\n", encoding="utf-8"
    )
    (ws / "language/en.json").write_text(json.dumps({"hello": "Hello v1"}), encoding="utf-8")
    (ws / "brand/favicon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8"
    )
    (ws / "brand/favicon.ico").write_bytes(b"\x00\x00\x01\x00")
    (pub / "index.html").write_text(
        '<!doctype html><html><head><script src="/public-assets/app.js"></script></head></html>',
        encoding="utf-8",
    )
    (pub / "app.js").write_text("console.log('pub-v1');\n", encoding="utf-8")
    (pub / "styles.css").write_text("body{color:#111}\n", encoding="utf-8")
    (pub / "logo.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
    (pub / "hosted.css").write_text(".hosted{display:block}\n", encoding="utf-8")
    return ws, pub


def test_mutation_invalidates_file_hash_i18n_etag_and_cached_html(
    static_app, tmp_path, monkeypatch
):
    ws, pub = _seed_temp_static_dirs(tmp_path)
    monkeypatch.setattr(public_server, "WORKSPACE_STATIC", ws)
    monkeypatch.setattr(public_server, "STATIC", pub)
    client = TestClient(static_app)

    html1 = client.get("/workspace").text
    app_v1 = asset_version_hash(ws / "app.js")
    i18n_v1 = render_i18n_messages_asset(ws)[1][:8]
    assert f"/assets/app.js?v={app_v1}" in html1
    assert f"/assets/i18n-messages.js?v={i18n_v1}" in html1
    etag_app1 = client.get("/assets/app.js").headers["etag"]
    etag_i18n1 = client.get("/assets/i18n-messages.js").headers["etag"]

    # Mutate app.js -> new hash in cached HTML, old ETag returns 200, old ?v= loses immutable.
    (ws / "app.js").write_text("console.log('app-v2-updated');\n", encoding="utf-8")
    st = (ws / "app.js").stat()
    os.utime(ws / "app.js", ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    app_v2 = asset_version_hash(ws / "app.js")
    assert app_v2 != app_v1
    html2 = client.get("/workspace").text
    assert f"/assets/app.js?v={app_v2}" in html2
    assert client.get(f"/assets/app.js?v={app_v1}").headers["cache-control"] == CACHE_CONTROL_SHORT
    assert (
        client.get(f"/assets/app.js?v={app_v2}").headers["cache-control"] == CACHE_CONTROL_IMMUTABLE
    )
    refetched_app = client.get("/assets/app.js", headers={"If-None-Match": etag_app1})
    assert refetched_app.status_code == 200
    assert refetched_app.headers["etag"] != etag_app1

    # Mutate language/en.json -> dynamic i18n-messages.js hash + ETag + HTML version all update.
    (ws / "language/en.json").write_text(
        json.dumps({"hello": "Hello v2 updated"}), encoding="utf-8"
    )
    en_st = (ws / "language/en.json").stat()
    os.utime(ws / "language/en.json", ns=(en_st.st_atime_ns, en_st.st_mtime_ns + 1_000_000_000))
    i18n_v2 = render_i18n_messages_asset(ws)[1][:8]
    assert i18n_v2 != i18n_v1
    assert f"/assets/i18n-messages.js?v={i18n_v2}" in client.get("/workspace").text
    refetched_i18n = client.get("/assets/i18n-messages.js", headers={"If-None-Match": etag_i18n1})
    assert refetched_i18n.status_code == 200
    assert refetched_i18n.headers["etag"] != etag_i18n1
    assert b"Hello v2 updated" in refetched_i18n.content

    # Mutate workspace.html itself -> template mtime cache invalidates immediately.
    (ws / "workspace.html").write_text(
        '<!doctype html><html lang="en"><head><script src="/assets/app.js"></script></head>'
        "<body>v2-shell</body></html>",
        encoding="utf-8",
    )
    tpl_st = (ws / "workspace.html").stat()
    os.utime(ws / "workspace.html", ns=(tpl_st.st_atime_ns, tpl_st.st_mtime_ns + 1_000_000_000))
    html3 = client.get("/workspace").text
    assert "v2-shell" in html3
    assert f"/assets/app.js?v={app_v2}" in html3


def test_symlink_and_path_traversal_containment(static_app, tmp_path, monkeypatch):
    ws, pub = _seed_temp_static_dirs(tmp_path)
    secret = tmp_path / "secret.js"
    secret.write_text("console.log('secret');\n", encoding="utf-8")
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "leak.js").write_text("console.log('leak');\n", encoding="utf-8")

    (ws / "escape.js").symlink_to(secret)
    (ws / "internal-link.js").symlink_to(ws / "app.js")
    (ws / "symdir").symlink_to(outside_dir)
    (ws / "notes.md").write_text("# private\n", encoding="utf-8")
    (ws / "config.json").write_text('{"secret":true}\n', encoding="utf-8")
    (pub / "app.js").unlink()
    (pub / "app.js").symlink_to(secret)
    (ws / "brand/favicon.svg").unlink()
    (ws / "brand/favicon.svg").symlink_to(secret)

    monkeypatch.setattr(public_server, "WORKSPACE_STATIC", ws)
    monkeypatch.setattr(public_server, "STATIC", pub)
    client = TestClient(static_app)

    for forbidden in (
        "/assets/escape.js",
        "/assets/internal-link.js",
        "/assets/symdir/leak.js",
        "/assets/%2e%2e/secret.js",
        "/assets/vendor/%2e%2e/app.js",
        "/assets/workspace.html",
        "/assets/notes.md",
        "/assets/config.json",
        "/public-assets/app.js",
        "/public-assets/index.html",
        "/favicon.svg",
    ):
        assert client.get(forbidden).status_code == 404, f"expected 404 for {forbidden}"

    for bad_rel in (
        "../secret.js",
        "vendor/../app.js",
        "/etc/passwd",
        "escape.js",
        "symdir/leak.js",
    ):
        assert resolve_safe_static_file(ws, bad_rel) is None, bad_rel


def test_full_create_app_preserves_static_cache_control_and_304(full_app):
    client = TestClient(full_app)

    ws_resp = client.get("/workspace")
    assert ws_resp.status_code == 200
    assert ws_resp.headers["cache-control"] == CACHE_CONTROL_NO_STORE
    _assert_security_headers(ws_resp)

    vendor = client.get("/assets/vendor/katex-0.18.4.min.js")
    assert vendor.status_code == 200
    assert vendor.headers["cache-control"] == CACHE_CONTROL_IMMUTABLE
    _assert_security_headers(vendor)

    asset_resp = client.get("/assets/workspace.js")
    assert asset_resp.status_code == 200
    assert asset_resp.headers["cache-control"] == CACHE_CONTROL_SHORT

    i18n = client.get("/assets/i18n-messages.js")
    assert i18n.status_code == 200
    assert i18n.headers["cache-control"] == CACHE_CONTROL_SHORT
    i18n_304 = client.get(
        "/assets/i18n-messages.js", headers={"If-None-Match": f"W/{i18n.headers['etag']}"}
    )
    assert i18n_304.status_code == 304
    assert i18n_304.headers["cache-control"] == CACHE_CONTROL_SHORT
    _assert_security_headers(i18n_304)


def test_unit_helpers_etag_and_url_versioning(tmp_path):
    ws, pub = _seed_temp_static_dirs(tmp_path)
    strong = format_etag("abcdef0123456789ffff")
    weak = format_etag("abcdef0123456789ffff", weak=True)
    assert strong == '"abcdef0123456789"'
    assert weak == 'W/"abcdef0123456789"'
    assert etag_matches(strong, strong)
    assert etag_matches(weak, strong)
    assert etag_matches(strong, weak)
    assert not etag_matches('"0000000000000000"', strong)
    assert not is_not_modified(
        {"If-Modified-Since": "not-a-date"}, etag=strong, last_modified=100.0
    )

    app_ver = asset_version_hash(ws / "app.js")
    pub_ver = asset_version_hash(pub / "app.js")
    html = (
        '<script src="/assets/app.js?lang=en#top"></script>'
        '<script src="/assets/app.js?v=keepme"></script>'
        '<script src="/public-assets/app.js"></script>'
        '<script src="/assets/missing.js"></script>'
    )
    rewritten = version_hosted_html_urls(html, workspace_static=ws, public_static=pub)
    assert f"/assets/app.js?lang=en&v={app_ver}#top" in rewritten
    assert "/assets/app.js?v=keepme" in rewritten
    assert f"/public-assets/app.js?v={pub_ver}" in rewritten
    assert 'src="/assets/missing.js"' in rewritten


@pytest.mark.parametrize(
    ("country", "expected_lang"),
    [
        (None, "en"),
        ("US", "en"),
        ("SG", "en"),
        ("XX", "en"),
        ("CN", "zh-CN"),
        ("cn", "zh-CN"),
        ("HK", "zh-CN"),
        ("MO", "zh-CN"),
        ("TW", "zh-CN"),
        ("cn<script>", "en"),
    ],
)
@pytest.mark.parametrize("route", ["/", "/workspace", "/monitor"])
def test_ip_country_selects_default_html_language(static_app, route, country, expected_lang):
    client = TestClient(static_app)
    headers = {"CF-IPCountry": country} if country is not None else {}
    response = client.get(route, headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == CACHE_CONTROL_NO_STORE
    assert response.headers["vary"] == "CF-IPCountry"
    assert f'<meta name="simjecture-default-language" content="{expected_lang}" />' in response.text
    if route in {"/", "/workspace"}:
        assert f'<html lang="{expected_lang}" data-hosted>' in response.text
    else:
        assert f'<html lang="{expected_lang}"' in response.text
    assert "<script>" not in response.text.split("</head>", 1)[0]
