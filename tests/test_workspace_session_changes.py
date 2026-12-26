"""Busy turns own their settings until completion. Access revocation stays immediate."""

import os
import threading

import pytest

from conjecture_solver.computer_use import browser_launch
from conjecture_solver.computer_use.permissions import (
    has_browser_client,
    mark_browser_use,
    resolve_permission,
)
from conjecture_solver.session_pool import TurnResult, WorkspaceSessionPool
from conjecture_solver.web.workspace import Workspace
from tests.test_session_pool_manager import FakeTransport, _wait_ready


@pytest.mark.parametrize("change", ["bulk", "single", "api", "unused_browser", "in_use"])
def test_setting_changes_respect_running_turns(tmp_path, monkeypatch, change):
    ws = Workspace(tmp_path / ".workspace", runs_root=tmp_path)
    monkeypatch.setattr(
        browser_launch,
        "detect_playwright_extension",
        lambda *a, **kw: dict(
            installed=True,
            ready=True,
            cdp_endpoint="extension://msedge/Default",
            mcp_command="offline",
            mcp_base_args=[],
        ),
    )
    ws.save_api({"base_url": "http://127.0.0.1:1/v1", "api_key": "offline"})
    ws.save_computer_use_settings({"browser_policy": "allow_always"})
    agent = {"backend": "builtin", "model": "model-one"}
    source = ws.create({"name": "Source", "agent": agent, "swarm_mode": "parallel_explore"})["id"]
    active = ws.create({"name": "Active", "agent": agent})["id"]
    entered = threading.Event()
    release = threading.Event()
    transports = []

    def turn(_transport, _request, stop_requested, **kwargs):
        entered.set()
        assert release.wait(7)
        return TurnResult(answer="finished", interrupted=stop_requested())

    def factory(key, _config, _cursor):
        tr = FakeTransport(key, turn_fn=turn)
        transports.append(tr)
        return tr

    pool = WorkspaceSessionPool(reaper_interval_seconds=0, transport_factory=factory)
    ws.enable_session_pool(pool)
    try:
        ws.send(active, {"message": "Format the equation."})
        assert entered.wait(4)
        tr = transports[0]
        assert tr.key.mcp_servers[0].name == "playwright"
        new = dict(agent, model="model-two")
        if change == "bulk":
            ws.select_agent(
                source, dict(new, update_all_models=True, swarm_mode="parallel_explore")
            )
            assert ws.project(active)["swarm_mode"] == "off"
            assert ws.project(source)["swarm_mode"] == "parallel_explore"
            assert ws.project(active)["agent"]["model"] == "model-two"
        elif change == "single":
            ws.select_agent(active, new)
        elif change == "api":
            ws.save_api({"base_url": "http://127.0.0.1:2/v1", "api_key": "changed"})
        elif change == "in_use":
            with mark_browser_use(ws.root, active):
                assert has_browser_client(ws.root, active)
                ws.save_computer_use_settings({"browser_policy": "ask"})
                assert tr.interrupt_calls == 1 and tr.closed_event.is_set()
            assert not has_browser_client(ws.root, active)
            return
        else:
            ws.save_computer_use_settings({"browser_policy": "ask"})
            assert not resolve_permission(ws.root, active, "browser").allowed
        assert pool.is_busy(ws.root, active)
        assert not tr.interrupt_calls
        release.set()
        if change == "unused_browser":
            _wait_ready(pool, active)
        else:
            assert tr.closed_event.wait(4)
        assert ws.project(active)["messages"][-1]["content"] == "finished"
        assert tr.interrupt_calls == 0
    finally:
        release.set()
        pool.shutdown()


def test_only_live_browser_clients_count_after_a_worker_exits(tmp_path):
    from types import SimpleNamespace

    from conjecture_solver.web.workspace_providers import _has_computer_access

    ws = Workspace(tmp_path / ".workspace", runs_root=tmp_path)
    pid = ws.create({"name": "Closing browser"})["id"]
    key = SimpleNamespace(backend="builtin", mcp_servers=(), workspace_root=ws.root, project_id=pid)
    if os.name == "posix":
        (ws.directory(pid) / ".browser-client-abandoned").touch(mode=0o600)
    assert not has_browser_client(ws.root, pid)
    with mark_browser_use(ws.root, pid):
        with mark_browser_use(ws.root, pid):
            assert _has_computer_access(key, {"browser"})
        assert has_browser_client(ws.root, pid)
        assert not _has_computer_access(key, {"desktop"})
    assert not _has_computer_access(key, {"browser"})
