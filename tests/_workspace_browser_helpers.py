"""Shared helpers for browser-driven workspace tests."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from conjecture_solver.computer_use import browser_launch
from conjecture_solver.web.application import SimjectureWebApplication
from tests.conftest import make_web_app, serve_http
from tests.conftest import maybe_screenshot as maybe_screenshot
from tests.test_workspace import _provider_server as _provider_server
from tests.test_workspace import provider as provider

SCREENSHOTS = Path(__file__).resolve().parents[1] / "artifacts/workspace-preview"
_CACHED_EXECUTION: dict | None = None
_CACHED_CATALOGUE: list[dict] | None = None
_CACHED_MACHINES: dict | None = None


@pytest.fixture
def workspace_site(tmp_path, monkeypatch, provider):
    """Local API, ephemeral project storage, and no personal browser profiles."""
    monkeypatch.setattr(browser_launch, "_user_data_dirs_for_browsers", lambda *args: [])
    app = make_web_app(tmp_path)
    try:
        app.workspace.save_api({"base_url": provider[0], "api_key": "local-fixture"})
        app.workspace.select_agent(None, {"backend": "builtin", "model": "fixture-model"})
        with serve_http(app) as base:
            yield app.workspace, base
    finally:
        app.close()


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _reuse_workspace_probes(
    app: SimjectureWebApplication,
    *,
    cache_catalogue: bool = True,
) -> None:
    """Reuse one genuine execution probe, catalogue & machine list on non-probe/non-tool tests."""
    global _CACHED_EXECUTION, _CACHED_CATALOGUE, _CACHED_MACHINES
    if _CACHED_EXECUTION is None:
        _CACHED_EXECUTION = dict(app.workspace.execution)
    else:
        app.workspace.execution = dict(_CACHED_EXECUTION)
    if cache_catalogue:
        if _CACHED_CATALOGUE is None:
            _CACHED_CATALOGUE = list(app.workspace.catalogue())
        cached_catalogue = _CACHED_CATALOGUE
        app.workspace.catalogue = lambda: cached_catalogue
    if _CACHED_MACHINES is None:
        _CACHED_MACHINES = dict(app.workspace.machines())
    cached_machines = _CACHED_MACHINES
    app.workspace.machines = lambda: cached_machines


@contextmanager
def _served_context(
    app: SimjectureWebApplication,
    make_context,
    *,
    background_maintenance: bool = False,
    poll_ms: int | None = None,
    capture_errors: bool = False,
    **context_kwargs,
):
    """Start server before opening an isolated context so context closes before shutdown."""
    from playwright.sync_api import expect

    with serve_http(app, background_maintenance=background_maintenance) as base:
        context = make_context(**context_kwargs)
        errors: list[str] = []
        if capture_errors:
            context.on("page", lambda p: p.on("pageerror", lambda err: errors.append(str(err))))
        if poll_ms is not None:
            context.add_init_script(f"globalThis.__SIMJECTURE_TEST_POLL_MS__ = {int(poll_ms)};")
        try:
            yield base, context, expect, errors
            if capture_errors:
                assert errors == [], f"Uncaught page errors: {errors}"
        finally:
            context.close()
