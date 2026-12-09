"""Tests for hosted multi-model selection, thinking effort, and automatic backup failover."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from conjecture_solver.public.provider_config import (
    public_model_catalog,
    resolve_worker_model_configs,
)
from conjecture_solver.public.server import create_app
from conjecture_solver.public.store import Store
from conjecture_solver.public.worker_model import budget_model

pytest.importorskip("fastapi")
TestClient = pytest.importorskip("fastapi.testclient").TestClient


def _multi_model_provider() -> dict:
    return {
        "public_enabled": True,
        "model": "step-5",
        "base_url": "https://api.stepfun.example/v1",
        "api_key": "secret-stepfun-key",
        "default_reasoning_effort": "medium",
        "reasoning_efforts": ["low", "medium", "high"],
        "auto_fallback": True,
        "models": [
            {
                "id": "step-5",
                "name": "Step 5 (Primary)",
                "base_url": "https://api.stepfun.example/v1",
                "api_key": "secret-stepfun-key",
                "reasoning_efforts": ["low", "medium", "high"],
                "default_reasoning_effort": "medium",
                "effort_mode": "reasoning_effort",
                "primary": True,
            },
            {
                "id": "deepseek-flash",
                "name": "DeepSeek V4.1 Flash (Backup)",
                "base_url": "https://api.deepseek.example/v1",
                "api_key": "secret-deepseek-key",
                "reasoning_efforts": ["low", "medium", "high"],
                "default_reasoning_effort": "medium",
                "effort_mode": "deepseek_thinking",
                "backup": True,
            },
        ],
    }


def _client(tmp_path):
    (tmp_path / "provider.json").write_text(json.dumps(_multi_model_provider()), encoding="utf-8")
    (tmp_path / "settings.json").write_text(
        json.dumps({"public_origin": "http://testserver"}), encoding="utf-8"
    )
    app = create_app(tmp_path, dispatch=False, secure_cookies=False)
    client = TestClient(app)
    res = client.post("/api/session", json={}, headers={"Origin": "http://testserver"})
    assert res.status_code == 200
    client.headers.update(
        {"Origin": "http://testserver", "X-CSRF-Token": res.json()["csrf_token"]}
    )
    return app, client


def test_hosted_multi_model_bootstrap_selection_persistence_and_security(tmp_path):
    app, client = _client(tmp_path)
    boot = client.get("/api/workspace/bootstrap")
    assert boot.status_code == 200
    body = boot.json()
    assert "secret-stepfun-key" not in boot.text
    assert "secret-deepseek-key" not in boot.text
    assert "api.stepfun.example" not in boot.text
    assert "api.deepseek.example" not in boot.text

    perms = body["hosting"]["permissions"]
    assert perms["change_model"] is True
    assert perms["change_effort"] is True
    assert [m["id"] for m in body["hosting"]["models"]] == ["step-5", "deepseek-flash"]
    assert body["settings"]["default_agent"] == {
        "backend": "builtin",
        "model": "step-5",
        "reasoning_effort": "medium",
    }

    # Create project choosing Step 5 with high thinking effort
    created = client.post(
        "/api/workspace/projects",
        json={
            "name": "Step 5 study",
            "agent": {"backend": "builtin", "model": "step-5", "reasoning_effort": "high"},
        },
    )
    assert created.status_code == 200
    proj = created.json()
    assert proj["agent"] == {"backend": "builtin", "model": "step-5", "reasoning_effort": "high"}

    # Switch conversation to backup DeepSeek model with low effort
    switched = client.post(
        "/api/workspace/agent",
        json={
            "project": proj["id"],
            "backend": "builtin",
            "model": "deepseek-flash",
            "reasoning_effort": "low",
        },
    )
    assert switched.status_code == 200
    assert switched.json() == {
        "backend": "builtin",
        "model": "deepseek-flash",
        "reasoning_effort": "low",
    }

    reloaded = client.get(f"/api/workspace/project?id={proj['id']}").json()
    assert reloaded["agent"] == {
        "backend": "builtin",
        "model": "deepseek-flash",
        "reasoning_effort": "low",
    }

    # Sending a message snapshots the selected model & thinking effort onto the job
    sent = client.post(
        "/api/workspace/message",
        json={"project": proj["id"], "message": "Check plasma dispersion"},
    )
    assert sent.status_code == 200
    job = app.state.store.job(sent.json()["id"])
    assert job["agent_model"] == "deepseek-flash"
    assert job["reasoning_effort"] == "low"

    # Unauthorized model, effort, backend, or bulk override must still be rejected (403)
    for bad in (
        {"project": proj["id"], "backend": "codex", "model": "step-5"},
        {"project": proj["id"], "backend": "builtin", "model": "unapproved-model"},
        {
            "project": proj["id"],
            "backend": "builtin",
            "model": "step-5",
            "reasoning_effort": "ultra",
        },
        {"project": proj["id"], "backend": "builtin", "model": "step-5", "update_all_models": True},
    ):
        assert client.post("/api/workspace/agent", json=bad).status_code == 403


def test_effort_parameter_translation_and_automatic_backup_failover(tmp_path, monkeypatch):
    raw = _multi_model_provider()
    catalog = public_model_catalog(raw)
    assert catalog["default_model"] == "step-5"
    assert catalog["can_change_model"] is True
    assert catalog["can_change_effort"] is True

    # Step 5 uses reasoning_effort; DeepSeek backup uses thinking.type disabled/enabled
    step_cfgs = resolve_worker_model_configs(
        raw, selected_model="step-5", reasoning_effort="high", role="researcher"
    )
    assert [c["model"] for c in step_cfgs] == ["step-5", "deepseek-flash"]
    assert step_cfgs[0]["researcher_request_parameters"] == {"reasoning_effort": "high"}
    assert step_cfgs[1]["researcher_request_parameters"] == {"thinking": {"type": "enabled"}}

    ds_low = resolve_worker_model_configs(
        raw, selected_model="deepseek-flash", reasoning_effort="low", role="researcher"
    )
    assert ds_low[0]["model"] == "deepseek-flash"
    assert ds_low[0]["researcher_request_parameters"] == {"thinking": {"type": "disabled"}}

    # Simulate primary Step 5 quota exhaustion -> seamless automatic failover to DeepSeek backup
    store = Store(tmp_path)
    _, vis = store.create_visitor("127.0.0.1")
    proj = store.create_project(
        vis["id"], "Failover test", agent_model="step-5", reasoning_effort="high"
    )
    job = store.enqueue(
        vis["id"],
        "interactive",
        "Derive dispersion relation",
        project=proj["id"],
        agent_model="step-5",
        reasoning_effort="high",
    )
    store.claim(max_active=2)

    import httpx
    from openai import APIStatusError

    calls: list[dict] = []

    class FakeCompletions:
        def __init__(self, base_url: str) -> None:
            self.base_url = base_url

        def create(self, **params):
            calls.append(
                {
                    "base_url": self.base_url,
                    "model": params["model"],
                    "extra": params.get("extra_body"),
                }
            )
            if params["model"] == "step-5":
                req = httpx.Request("POST", self.base_url + "/chat/completions")
                resp = httpx.Response(429, request=req)
                raise APIStatusError(
                    "quota exhausted",
                    response=resp,
                    body={"error": {"code": "insufficient_quota"}},
                )
            msg = SimpleNamespace(role="assistant", content="Backup answer ok", tool_calls=None)
            choice = SimpleNamespace(finish_reason="stop", message=msg)
            usage = SimpleNamespace(
                prompt_tokens=10,
                completion_tokens=5,
                prompt_tokens_details=None,
                completion_tokens_details=None,
            )
            return SimpleNamespace(
                id="req-backup", model="deepseek-flash", choices=[choice], usage=usage
            )

    class FakeClient:
        def __init__(self, *, api_key="", base_url="", **_kw):
            self.chat = SimpleNamespace(completions=FakeCompletions(str(base_url)))

        def with_options(self, **_kw):
            return self

    import openai

    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    model = budget_model(store, job["id"], raw | {"stream": False}, "researcher")
    model.client = FakeClient(base_url=raw["base_url"])

    out = model.generate([{"role": "user", "content": "Derive dispersion relation"}])
    assert out.tool_calls is not None and out.tool_calls[0].function.arguments == {
        "answer": "Backup answer ok"
    }
    assert [c["model"] for c in calls] == ["step-5", "deepseek-flash"]
    assert calls[0]["extra"] == {"reasoning_effort": "high"}
    assert calls[1]["extra"] == {"thinking": {"type": "enabled"}}

    events = store.events(job["id"])
    fb = [e for e in events if e["kind"] == "provider_fallback"]
    assert len(fb) == 1
    assert fb[0]["from_model"] == "step-5"
    assert fb[0]["to_model"] == "deepseek-flash"
    assert "secret-" not in json.dumps(events)
