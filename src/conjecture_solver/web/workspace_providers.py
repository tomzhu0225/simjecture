"""Provider, model-catalogue, and agent-selection mixin for ``web.workspace``."""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import re
import subprocess
import tomllib
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .workspace_io import (
    SWARM_MODES,
    text,
    ws_load,
    ws_model_for,
    ws_private_json,
    ws_public_error,
    ws_put,
    ws_shutil,
    ws_subprocess,
    ws_time,
)

if TYPE_CHECKING:
    from ..session_pool.types import SessionKey
    from .workspace_io import _WorkspaceHost

    _ProviderBase = _WorkspaceHost
else:
    _ProviderBase = object


def _has_computer_access(key: SessionKey, tiers: set[str]) -> bool:
    """Direct MCP connections live until their session is closed."""
    from ..computer_use.permissions import has_browser_client

    # Built-in CDP tools run inside the worker without an MCP descriptor.
    gated_browser = key.backend == "builtin" and "browser" in tiers
    for server in key.mcp_servers:
        if server.name == "playwright" and "browser" in tiers:
            if server.args[:2] != ("-m", "conjecture_solver.computer_use.playwright_mcp"):
                return True
            gated_browser = True
        if server.name == "windows-mcp" and "desktop" in tiers:
            return True
        if server.name == "simjecture-computer":
            args = server.args
            if "--tiers" not in args or args[-1] == "--tiers":
                return True
            affected = tiers.intersection(args[args.index("--tiers") + 1].split(","))
            if affected == {"browser"} and args[:2] == ("-m", "conjecture_solver.cli"):
                gated_browser = True
            elif affected:
                return True
    return gated_browser and has_browser_client(Path(key.workspace_root), key.project_id)


class ProviderWorkspaceMixin(_ProviderBase):
    """Provider settings, API endpoint config, model discovery, and agent selection."""

    def settings(self) -> dict[str, Any]:
        from ..computer_use.browser_launch import (
            PLAYWRIGHT_EXTENSION_INSTALL_URL,
            detect_playwright_extension,
        )
        from ..computer_use.desktop_session import desktop_host_supported
        from ..computer_use.permissions import load_global_policy

        config = ws_load(self.settings_path)
        api = self.api_config()
        shutil_mod = ws_shutil()
        hosted = bool(getattr(self, "hosted", False))
        if hosted:
            cu_policy: dict[str, Any] = {
                "browser_policy": "deny",
                "desktop_policy": "deny",
                "hosted_disabled": True,
            }
        else:
            raw_policy = load_global_policy(self.root)
            pw_ext = detect_playwright_extension(
                self.root / "computer-use",
                preferred_browser=str(raw_policy.get("preferred_browser") or "auto"),
            )
            cu_policy = raw_policy | {
                "hosted_disabled": False,
                "desktop_supported": desktop_host_supported()[0],
                "playwright_extension_installed": bool(pw_ext.get("installed")),
                "playwright_extension_ready": bool(pw_ext.get("ready")),
                "playwright_extension_disabled": bool(pw_ext.get("disabled")),
                "playwright_browser_name": pw_ext.get("browser_name"),
                "playwright_profile_directory": pw_ext.get("profile_directory"),
                "playwright_extension_install_url": PLAYWRIGHT_EXTENSION_INSTALL_URL,
            }
        return {k: v for k, v in config.items() if k != "api_key"} | {
            "has_key": bool(api.get("api_key")),
            "api_configured": bool(api.get("base_url")),
            "base_url": api.get("base_url", ""),
            "steering_mode": config.get("steering_mode", "steer"),
            "runtime_installed": importlib.util.find_spec("smolagents") is not None,
            "machine": platform.node(),
            "platform": platform.system(),
            "clis": [
                {"id": name, "path": shutil_mod.which(name)}
                for name in ("codex", "codex-glm", "grok", "agy")
            ],
            "data_directory": str(self.root),
            "default_agent": self.default_agent(),
            "execution": self.execution,
            "computer_use": cu_policy,
        }

    def computer_use_status(self) -> dict[str, Any]:
        from ..computer_use.browser_launch import browser_runtime_status
        from ..computer_use.desktop_session import detect_windows_mcp
        from ..computer_use.permissions import load_global_policy

        if getattr(self, "hosted", False):
            return {
                "hosted_disabled": True,
                "policy": {"browser_policy": "deny", "desktop_policy": "deny"},
                "runtime": None,
                "desktop": {"supported": False, "host_info": "Disabled in hosted mode"},
            }
        policy = load_global_policy(self.root)
        runtime = browser_runtime_status(
            self.root / "computer-use",
            preferred_browser=str(policy.get("preferred_browser") or "auto"),
            cdp_url=str(policy.get("cdp_url") or ""),
            headless=bool(policy.get("browser_headless")),
        )
        wmcp = detect_windows_mcp()
        return {
            "hosted_disabled": False,
            "policy": policy,
            "runtime": runtime,
            "desktop": {
                "experimental": True,
                "provider": "windows-mcp",
                "supported": bool(wmcp.get("supported")),
                "installed": bool(wmcp.get("installed")),
                "host_info": wmcp.get("host_info"),
            },
        }

    def save_computer_use_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        from ..computer_use.browser_launch import stop_managed_browser
        from ..computer_use.desktop_session import prewarm_windows_mcp, stop_desktop_worker
        from ..computer_use.permissions import (
            reset_desktop_restrictions,
            revoke_all_permissions,
            save_global_policy,
        )

        if getattr(self, "hosted", False):
            raise ValueError("Computer Use is disabled in hosted mode")
        if not isinstance(payload, dict):
            raise ValueError("Invalid Computer Use settings payload")
        with self.lock():
            if "reset_desktop_restrictions" in payload:
                if len(payload) != 1 or payload["reset_desktop_restrictions"] is not True:
                    raise ValueError("Reset desktop restrictions separately from other changes.")
                reset_desktop_restrictions(self.root)
                stop_desktop_worker(self.root / "computer-use")
                if self._session_pool is not None:
                    self._session_pool.evict_matching(
                        self.root, lambda key: _has_computer_access(key, {"desktop"})
                    )
                return self.settings()
            policy = save_global_policy(self.root, payload)
            revoked = set()
            for tier, stop in (("browser", stop_managed_browser), ("desktop", stop_desktop_worker)):
                key = f"{tier}_policy"
                if payload.get(key) is None or policy[key] == "allow_always":
                    continue
                revoke_all_permissions(self.root, target_policy=policy[key], tiers=(tier,))
                stop(self.root / "computer-use")
                revoked.add(tier)
            if revoked and self._session_pool is not None:
                self._session_pool.evict_matching(
                    self.root, lambda key: _has_computer_access(key, revoked)
                )
        if payload.get("desktop_policy") is not None and policy["desktop_policy"] == "allow_always":
            prewarm_windows_mcp(self.root / "computer-use")
        return self.settings()

    def set_computer_use_permission(
        self, identifier: Any, payload: dict[str, Any]
    ) -> dict[str, Any]:
        from ..computer_use.browser_launch import stop_managed_browser
        from ..computer_use.desktop_session import prewarm_windows_mcp, stop_desktop_worker
        from ..computer_use.permissions import resolve_permission, set_conversation_permission

        if getattr(self, "hosted", False):
            raise ValueError("Computer Use is disabled in hosted mode")
        if not isinstance(payload, dict):
            raise ValueError("Invalid Computer Use permission payload")
        directory = self.directory(identifier)
        tier = str(payload.get("tier") or "browser").strip().lower()
        decision = str(payload.get("decision") or "").strip().lower()
        with self.lock():
            previous = resolve_permission(self.root, directory.name, tier)
            resolved = set_conversation_permission(
                self.root, directory.name, tier, decision, request_id=payload.get("request_id")
            )
            if previous.allowed and not resolved["allowed"]:
                if tier == "browser" and self._session_pool is not None:
                    self._session_pool.evict_matching(
                        self.root,
                        lambda key: key.project_id == directory.name
                        and _has_computer_access(key, {tier}),
                    )
                else:
                    self.evict_session(directory.name)
                if tier == "desktop":
                    stop_desktop_worker(self.root / "computer-use")
                else:
                    stop_managed_browser(self.root / "computer-use")
        if tier == "desktop" and resolved["allowed"]:
            prewarm_windows_mcp(self.root / "computer-use")
        return {"permission": resolved, "settings": self.settings()}

    def revoke_computer_use(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        from ..computer_use.browser_launch import stop_managed_browser
        from ..computer_use.desktop_session import stop_desktop_worker
        from ..computer_use.permissions import revoke_all_permissions

        if getattr(self, "hosted", False):
            raise ValueError("Computer Use is disabled in hosted mode")
        raw = payload if isinstance(payload, dict) else {}
        target_policy = str(raw.get("policy") or "ask").strip().lower()
        with self.lock():
            summary = revoke_all_permissions(self.root, target_policy=target_policy)
            state_dir = self.root / "computer-use"
            stopped_browser = stop_managed_browser(state_dir)
            stopped_desktop = stop_desktop_worker(state_dir)
            self._evict_all_sessions()
        return {
            **summary,
            "stopped_managed_browser": stopped_browser,
            "stopped_desktop_worker": stopped_desktop,
            "settings": self.settings(),
        }

    def api_config(self) -> dict[str, Any]:
        if self.api_path.exists():
            return ws_load(self.api_path)
        legacy = ws_load(self.settings_path)
        return legacy if legacy.get("backend") == "builtin" else {}

    def default_agent(self) -> dict[str, Any]:
        shutil_mod = ws_shutil()
        candidates = [ws_load(self.preferences_path)]
        candidates += [p.get("agent", {}) for p in self.projects()]
        candidates += [ws_load(self.settings_path)]
        for config in candidates:
            backend, model = config.get("backend"), config.get("model", "")
            available = (
                bool(self.api_config())
                if backend == "builtin"
                else bool(
                    backend in {"codex", "codex-glm", "grok", "agy"} and shutil_mod.which(backend)
                )
            )
            if available and model and self.model_matches_backend(backend, model):
                return dict(
                    backend=backend,
                    model=model,
                    reasoning_effort=config.get("reasoning_effort") or "",
                )
        backend = next(
            (name for name in ("codex", "codex-glm", "grok", "agy") if shutil_mod.which(name)),
            "builtin",
        )
        model = self.local_models(backend)["default"]
        return dict(backend=backend, model=model, reasoning_effort="")


    @staticmethod
    def model_matches_backend(backend: Any, model: str) -> bool:
        if any(c.isspace() for c in model):
            return False
        if backend == "agy" and model.startswith(("grok-", "glm-")):
            return False
        return not (backend == "grok" and model.startswith(("gemini-", "claude-", "glm-", "gpt-")))

    def normalize_agent(self, agent: dict[str, Any]) -> dict[str, Any]:
        agent = dict(agent)
        if not self.model_matches_backend(agent.get("backend"), agent.get("model", "")):
            # Keep the intended agent but discard the foreign model, rather than
            # silently switching providers. The next selection records the repair.
            agent["model"] = ""
            agent["reasoning_effort"] = ""
        return agent

    def local_models(self, backend: str) -> dict[str, Any]:
        """Read public model metadata, never authentication files or CLI credentials."""
        models: list[dict[str, Any]] = []
        default = ""
        if backend == "codex":
            home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
            with suppress(OSError, ValueError):
                cache = ws_load(home / "models_cache.json")
                models = [
                    dict(id=m["slug"], name=m.get("display_name") or m["slug"])
                    for m in cache.get("models", [])
                    if m.get("slug")
                ]
            with suppress(OSError, ValueError):
                default = tomllib.loads((home / "config.toml").read_text()).get("model", "")
        elif backend == "grok":
            models = [dict(id="grok-4.7", name="Grok 4.7"), dict(id="grok-4.6", name="Grok 4.6")]
            default = "grok-4.7"
        elif backend == "codex-glm":
            models = [dict(id="glm-5.3", name="GLM 5.3")]
            default = "glm-5.3"
        elif backend == "agy":
            cache = ws_load(self.root / "model-catalogues" / "agy.json")
            models = cache.get("models", [])
        legacy = ws_load(self.settings_path)
        if (
            legacy.get("backend") == backend
            and legacy.get("model")
            and self.model_matches_backend(backend, legacy["model"])
        ):
            default = legacy["model"]
        if default and not any(m["id"] == default for m in models):
            models.insert(0, dict(id=default, name=default))
        return dict(
            models=models,
            default=default or (models[0]["id"] if models else ""),
            note="Suggested models depend on your CLI login, or enter any model ID.",
        )

    def models(self, backend: str) -> dict[str, Any]:
        if backend not in {"builtin", "codex", "codex-glm", "grok", "agy"}:
            raise ValueError("Unknown agent")
        if backend == "agy":
            cache_path = self.root / "model-catalogues" / "agy.json"
            cached = ws_load(cache_path)
            if cached.get("at", 0) > ws_time().time() - 300:
                return cached
            try:
                response = ws_subprocess().run(
                    ["agy", "models"], capture_output=True, text=True, timeout=15
                )
                if response.returncode:
                    raise ValueError("AGY could not list models; check its login")
                models: list[dict[str, Any]] = []
                for line in response.stdout.splitlines():
                    parts = line.split("\t", 1)
                    if len(parts) == 2 and re.fullmatch(r"[\w./:-]+", parts[0]):
                        models.append(dict(id=parts[0], name=parts[1].strip()))
                if not models:
                    raise ValueError("AGY did not return its model catalogue")
                result: dict[str, Any] = dict(
                    models=models,
                    default=models[0]["id"],
                    at=ws_time().time(),
                    note="Models reported by your installed AGY CLI.",
                )
                with self.lock():
                    ws_private_json(cache_path, result)
                return result
            except (OSError, ValueError, subprocess.TimeoutExpired):
                fallback: dict[str, Any] = self.local_models(backend)
                fallback["note"] = (
                    "Could not read AGY's model list. Run agy models to check your login, "
                    "or enter a model ID."
                )
                fallback["warning"] = True
                return fallback
        if backend != "builtin":
            return self.local_models(backend)
        import httpx

        config = self.api_config()
        if not config.get("base_url"):
            return dict(
                models=[],
                default="",
                note="Add an API endpoint in Settings, or choose an installed CLI.",
                warning=True,
            )
        try:
            headers = (
                {"Authorization": "Bearer " + config["api_key"]} if config.get("api_key") else {}
            )
            with httpx.stream(
                "GET", config["base_url"].rstrip("/") + "/models", headers=headers, timeout=10
            ) as response:
                response.raise_for_status()
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > 2 * 1024**2:
                        raise ValueError("Model catalogue is too large")
            items = json.loads(body).get("data", [])
            models = [
                dict(id=m["id"], name=m.get("name") or m["id"])
                for m in items
                if isinstance(m.get("id"), str)
            ][:200]
            return dict(
                models=models,
                default=config.get("model") or (models[0]["id"] if models else ""),
                note="Models reported by your API endpoint.",
            )
        except Exception as error:
            return dict(
                models=[],
                default=config.get("model", ""),
                note="Could not list models. Enter your provider's model ID. "
                + ws_public_error(error, config),
                warning=True,
            )

    def _agent_options(self, payload: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        """Validate a local selector without writing preferences or changing the project."""
        backend = text(payload, "backend", 30)
        model = text(payload, "model", 200)
        effort = text(payload, "reasoning_effort", 20)
        if backend not in {"builtin", "codex", "codex-glm", "grok", "agy"}:
            raise ValueError("Choose an API agent or an installed CLI")
        if backend != "builtin" and not ws_shutil().which(backend):
            raise ValueError(f"{backend} is not installed on this machine")
        if any(c.isspace() for c in model):
            raise ValueError("Use the exact model ID; choose reasoning effort separately")
        if not self.model_matches_backend(backend, model):
            raise ValueError(
                "That model belongs to a different agent. Choose a model for this CLI."
            )
        if effort not in {"", "low", "medium", "high", "xhigh", "max", "ultra"}:
            raise ValueError("Unknown reasoning effort")
        if backend == "agy" and effort:
            raise ValueError("AGY uses its own reasoning settings; choose Default")
        raw_swarm = payload.get("swarm_mode")
        swarm_mode = None
        if raw_swarm is not None:
            swarm_mode = str(raw_swarm).strip().lower() or "off"
            if swarm_mode not in SWARM_MODES:
                raise ValueError("Unknown swarm mode")
        agent = dict(backend=backend, model=model, reasoning_effort=effort)
        return agent, swarm_mode

    def select_agent(self, identifier: Any, payload: dict[str, Any]) -> dict[str, Any]:
        agent, swarm_mode = self._agent_options(payload)
        model = agent["model"]
        update_all = payload.get("update_all_models", False)
        only_if_missing = payload.get("only_if_model_missing", False)
        if not isinstance(only_if_missing, bool) or (
            only_if_missing and (identifier is None or update_all or not model)
        ):
            raise ValueError("A model fallback applies to a single conversation")
        if not isinstance(update_all, bool) or (update_all and (identifier is None or not model)):
            raise ValueError("Bulk agent updates require a conversation and a model")
        with self.lock():
            if identifier is not None:
                path = self.directory(identifier) / "project.json"
                record = ws_load(path)
                if only_if_missing:
                    current = self.normalize_agent(record.get("agent") or self.default_agent())
                    if current.get("model"):
                        return current
                record.update(agent=agent, updated_at=ws_time().time())
                if swarm_mode is not None and not update_all:
                    record["swarm_mode"] = swarm_mode
                ws_put(path, record)
                if update_all:
                    for other in self.projects_root.glob("*/project.json"):
                        if other == path or other.is_symlink() or other.parent.is_symlink():
                            continue
                        project = ws_load(other)
                        if project.get("agent") != agent:
                            project["agent"] = agent
                            ws_put(other, project)
            if model:
                ws_private_json(self.preferences_path, agent)
        return agent

    def project_connection(self, project: dict[str, Any]) -> dict[str, Any]:
        agent = self.normalize_agent(project.get("agent") or self.default_agent())
        if not agent.get("model"):
            raise ValueError("Choose a model in the conversation's agent selector")
        if agent["backend"] == "builtin":
            config = self.api_config()
            if not config.get("base_url"):
                raise ValueError("Add an API endpoint in Settings, or choose an installed CLI")
        else:
            if not ws_shutil().which(agent["backend"]):
                raise ValueError(f"{agent['backend']} is not installed on this machine")
            config = dict(base_url="http://localhost", api_key="")
        return config | agent | {"judge_model": agent["model"]}

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        backend = text(payload, "backend", 30, "builtin")
        if backend not in {"builtin", "codex", "codex-glm", "grok", "agy"}:
            raise ValueError("Choose a supported connection")
        model = text(payload, "model", 200)
        if not model:
            raise ValueError("Enter the model name used by your provider or CLI")
        if not self.model_matches_backend(backend, model):
            raise ValueError("Choose a model belonging to the selected agent")
        base_url = text(payload, "base_url", 2000, "https://api.deepseek.com/v1").rstrip("/")
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise ValueError("Use an HTTP(S) API endpoint without embedded credentials")
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Use HTTPS for remote API endpoints")
        if parsed.query or parsed.fragment:
            raise ValueError("API endpoint must not contain a query or fragment")
        if backend != "builtin" and not ws_shutil().which(backend):
            raise ValueError(f"{backend} is not installed on this machine")
        with self.lock():
            previous = ws_load(self.settings_path)
            key = text(payload, "api_key", 8192)
            if not key and base_url == previous.get("base_url"):
                key = previous.get("api_key", "")
            config = dict(
                backend=backend,
                model=model,
                base_url=base_url,
                api_key=key,
                judge_model=text(payload, "judge_model", 200) or model,
                tested=False,
            )
            ws_private_json(self.settings_path, config)
        return self.settings()


    def test_connection(self) -> dict[str, Any]:
        config = ws_load(self.settings_path)
        if not config:
            raise ValueError("Save a model connection first")
        try:
            if config["backend"] == "builtin":
                from smolagents import tool

                @tool
                def connection_check(value: str) -> str:
                    """Check model tool calling.

                    Args:
                        value: The string connected.
                    """
                    return value

                response = ws_model_for(config, timeout=25).generate(
                    [{"role": "user", "content": "Call connection_check with value connected."}],
                    tools_to_call_from=[connection_check],
                )
                if (
                    not response.tool_calls
                    or response.tool_calls[0].function.name != "connection_check"
                ):
                    raise ValueError(
                        "Model responded but did not make the requested tool call. "
                        "Choose a tool-capable model."
                    )
                message = "Connected. Model tool calling is working."
            else:
                result = ws_subprocess().run(
                    [config["backend"], "--version"], capture_output=True, text=True, timeout=15
                )
                if result.returncode:
                    raise ValueError("The CLI could not start. Check its installation.")
                message = "CLI detected. Login is checked on your first message."
        except Exception as error:
            raise ValueError(ws_public_error(error, config)) from None
        with self.lock():
            current = ws_load(self.settings_path)
            if current == config:
                current.update(tested=True, test_message=message)
                ws_private_json(self.settings_path, current)
        return {"message": message, "settings": self.settings()}
