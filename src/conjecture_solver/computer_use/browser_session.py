"""DOM and ARIA Accessibility Tree browser session over CDP (no screenshots needed)."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from ..fs_atomic import atomic_write_json, read_json_safe
from ..path_safety import resolve_contained_path
from .browser_launch import (
    browser_runtime_status,
    ensure_browser_cdp,
    load_client_browser,
    stop_managed_browser,
    validate_navigation_url,
)
from .captures import save_screenshot, screenshot_path
from .cdp_client import CDPClient, CDPError

_INTERACTIVE_ROLES = frozenset(
    {
        "button",
        "link",
        "textbox",
        "searchbox",
        "combobox",
        "listbox",
        "option",
        "checkbox",
        "radio",
        "switch",
        "tab",
        "menuitem",
        "menuitemcheckbox",
        "menuitemradio",
        "slider",
        "spinbutton",
        "treeitem",
    }
)
_LANDMARK_ROLES = frozenset(
    {"heading", "dialog", "alert", "alertdialog", "status", "navigation", "main", "form"}
)
_KEY_DEFINITIONS: dict[str, tuple[str, str, int]] = {
    "enter": ("Enter", "Enter", 13),
    "tab": ("Tab", "Tab", 9),
    "escape": ("Escape", "Escape", 27),
    "esc": ("Escape", "Escape", 27),
    "backspace": ("Backspace", "Backspace", 8),
    "delete": ("Delete", "Delete", 46),
    "space": (" ", "Space", 32),
    "arrowup": ("ArrowUp", "ArrowUp", 38),
    "arrowdown": ("ArrowDown", "ArrowDown", 40),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37),
    "arrowright": ("ArrowRight", "ArrowRight", 39),
    "home": ("Home", "Home", 36),
    "end": ("End", "End", 35),
    "pageup": ("PageUp", "PageUp", 33),
    "pagedown": ("PageDown", "PageDown", 34),
}

# Keep the original value (possibly a password) and form identity in the page's
# execution context. Only counts and booleans cross the protocol on verification.
_PREPARE_INPUT = r"""function(doClear) {
    const field = this;
    const editable = field.isContentEditable || field.tagName === 'TEXTAREA' ||
        (field.tagName === 'INPUT' && ['text', 'password', 'email', 'url', 'search',
            'tel', 'number'].includes(field.type));
    const available = () => field.isConnected && !field.readOnly &&
        !field.matches(':disabled, [aria-disabled=true], [aria-readonly=true]');
    if (!editable || !available()) return null;
    const form = field.form;
    const focused = () => available() && field.getRootNode().activeElement === field &&
        field.form === form;
    field.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
    field.focus();
    if (!focused()) return null;
    const read = () => field.isContentEditable
        ? field.innerText.replace(/\u00a0/g, ' ') : field.value;
    const prefix = doClear ? '' : read();
    let moveEnd = false;
    if (field.isContentEditable) {
        const selection = window.getSelection();
        selection.selectAllChildren(field);
        if (!doClear) selection.collapseToEnd();
    } else if (doClear) {
        field.select();
    } else if (field.selectionStart !== null) {
        field.setSelectionRange(prefix.length, prefix.length);
    } else {
        // Email and number inputs do not implement setSelectionRange.
        moveEnd = true;
    }
    const r = field.getBoundingClientRect();
    let submitted = false;
    let enter = null;
    const onSubmit = e => { if (e.target === form) submitted = true; };
    const onKey = e => { if (e.key === 'Enter') enter = e; };
    return {
        info: {isPassword: field.type === 'password', moveEnd, hasForm: !!form,
               x: r.left + r.width / 2, y: r.top + r.height / 2},
        focused,
        verify(text, submit) {
            const expected = text.replace(/\r\n?/g, '\n');
            const value = read();
            const inserted = value.startsWith(prefix) ? value.slice(prefix.length) : '';
            const matched = value === prefix + expected;
            const actualChars = Array.from(inserted);
            let typed = 0;
            for (const char of expected) {
                if (actualChars[typed] !== char) break;
                typed++;
            }
            const ready = focused();
            if (submit && matched && ready) {
                form?.addEventListener('submit', onSubmit, true);
                field.addEventListener('keydown', onKey, true);
            }
            return {matched, ready, typed};
        },
        finish() {
            form?.removeEventListener('submit', onSubmit, true);
            field.removeEventListener('keydown', onKey, true);
            return {submitted, hasForm: !!form, canceled: !enter || enter.defaultPrevented};
        },
    };
}"""


def _ax_val(node: dict[str, Any], field: str) -> str:
    raw = node.get(field)
    if isinstance(raw, dict):
        val = raw.get("value")
        return "" if val is None else str(val)
    return "" if raw is None else str(raw)


def _ax_props(node: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for prop in node.get("properties") or ():
        if not isinstance(prop, dict):
            continue
        name = prop.get("name")
        val_obj = prop.get("value")
        if isinstance(name, str) and isinstance(val_obj, dict):
            out[name] = val_obj.get("value")
    return out


def _compact_text(text: str, limit: int = 160) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) > limit:
        return cleaned[: limit - 1] + "…"
    return cleaned


class BrowserSession:
    """Persistent CDP browser controller using ARIA accessibility refs (screenshot-free)."""

    def __init__(
        self,
        state_dir: Path,
        *,
        preferred_browser: str = "auto",
        cdp_url: str = "",
        headless: bool = False,
        cli_scope: str | None = None,
    ) -> None:
        self._state_dir = Path(state_dir).resolve()
        self._preferred_browser = preferred_browser
        self._cdp_url = cdp_url
        self._headless = headless
        self._client: CDPClient | None = None
        self._endpoint: dict[str, Any] = {}
        self._target_id: str | None = None
        self._session_id: str | None = None
        self._refs: dict[str, dict[str, Any]] = {}
        self._cli_path: Path | None = None
        if cli_scope is not None:
            key = hashlib.sha256(cli_scope.encode()).hexdigest()[:24]
            self._cli_path = resolve_contained_path(state_dir, f"browser-cli-{key}.json")

    def _cli_state(self) -> dict[str, Any]:
        if not self._cli_path:
            return {}
        data = read_json_safe(self._cli_path, max_bytes=32_768)
        return data if isinstance(data, dict) else {}

    def _loader_id(self) -> str:
        tree = self._page_call("Page.getFrameTree").get("frameTree", {})
        return str(tree.get("frame", {}).get("loaderId") or "")

    def _remember_cli_tab(self, *, snapshot: bool = False) -> None:
        """Share only opaque IDs between one-shot commands, never form values or page text."""
        if not self._cli_path:
            return
        if not self._target_id:
            self._cli_path.unlink(missing_ok=True)
            return
        state: dict[str, Any] = {"tab_id": self._target_id}
        if snapshot:
            state["loader_id"] = self._loader_id()
            state["refs"] = {ref: obj["backendDOMNodeId"] for ref, obj in self._refs.items()}
        self._state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write_json(self._cli_path, state, mode=0o600)

    def _restore_cli_ref(self, ref: str) -> dict[str, Any] | None:
        state = self._cli_state()
        refs = state.get("refs")
        node = refs.get(ref) if isinstance(refs, dict) else None
        if type(node) is not int or not state.get("loader_id"):
            return None
        self._ensure_connected()
        if state.get("tab_id") != self._target_id or state["loader_id"] != self._loader_id():
            return None
        return {"ref": ref, "backendDOMNodeId": node}

    def status(self) -> dict[str, Any]:
        info = browser_runtime_status(
            self._state_dir,
            preferred_browser=self._preferred_browser,
            cdp_url=self._cdp_url,
            headless=self._headless,
        )
        info["connected"] = bool(self._client is not None and self._client.is_open)
        info["active_tab_id"] = self._target_id
        return info

    def _is_simjecture_tab(self, url: str) -> bool:
        origin = str(load_client_browser(self._state_dir).get("origin") or "").rstrip("/")
        clean = str(url or "").strip()
        if not origin or not clean:
            return False
        return clean == origin or clean.startswith(f"{origin}/") or clean.startswith(f"{origin}?")

    def _connect_client(self) -> CDPClient:
        if self._client is None or not self._client.is_open:
            self._endpoint = ensure_browser_cdp(
                self._state_dir,
                preferred_browser=self._preferred_browser,
                cdp_url=self._cdp_url,
                headless=self._headless,
            )
            timeout = 45.0 if self._endpoint.get("mode") == "live_profile" else 15.0
            self._client = CDPClient(
                str(self._endpoint["ws_url"]),
                use_wsl_relay=bool(self._endpoint.get("use_wsl_relay")),
                timeout=timeout,
            )
            self._session_id = None
            self._refs.clear()
        return self._client

    def _ensure_connected(self) -> tuple[CDPClient, str]:
        client = self._connect_client()
        if self._session_id is None or self._target_id is None:
            self._attach_best_page()
        assert self._session_id is not None
        return client, self._session_id

    def _page_targets(self) -> list[dict[str, Any]]:
        assert self._client is not None
        res = self._client.call("Target.getTargets")
        infos = res.get("targetInfos") or []
        return [
            t
            for t in infos
            if isinstance(t, dict)
            and t.get("type") == "page"
            and not str(t.get("url") or "").startswith(
                ("devtools://", "chrome-extension://", "extension://")
            )
        ]

    def _attach_target(self, target_id: str) -> None:
        assert self._client is not None
        res = self._client.call(
            "Target.attachToTarget", {"targetId": target_id, "flatten": True}
        )
        sid = str(res.get("sessionId") or "")
        if not sid:
            raise CDPError(f"Failed to attach to browser target {target_id}")
        self._target_id = target_id
        self._session_id = sid
        self._refs.clear()
        for domain in ("Page.enable", "DOM.enable", "Runtime.enable", "Accessibility.enable"):
            with suppress(CDPError):
                self._client.call(domain, session_id=sid)

    def _attach_best_page(self) -> None:
        assert self._client is not None
        pages = self._page_targets()
        non_sim = [p for p in pages if not self._is_simjecture_tab(str(p.get("url") or ""))]
        remembered = self._target_id or self._cli_state().get("tab_id")
        if remembered:
            if not any(p.get("targetId") == remembered for p in non_sim):
                raise CDPError("Selected tab is unavailable. List tabs and switch to a new target.")
            self._attach_target(remembered)
            return
        web_pages = [
            p for p in non_sim if str(p.get("url") or "").startswith(("http://", "https://"))
        ]
        chosen = web_pages[0] if web_pages else (non_sim[0] if non_sim else None)
        if chosen is None:
            created = self._client.call("Target.createTarget", {"url": "about:blank"})
            target_id = str(created.get("targetId") or "")
        else:
            target_id = str(chosen["targetId"])
        self._attach_target(target_id)

    def _page_call(
        self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 20.0
    ) -> dict[str, Any]:
        client, sid = self._ensure_connected()
        try:
            return client.call(method, params, session_id=sid, timeout=timeout)
        except CDPError as exc:
            # Never replay input on a different tab when the user closes the target.
            if "Session with given id not found" in str(exc) or "Target closed" in str(exc):
                self._session_id = None
                self._refs.clear()
                raise CDPError("Tab closed. List tabs and switch to a new target.") from exc
            raise

    def _eval(self, expression: str, *, await_promise: bool = False) -> Any:
        res = self._page_call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
        )
        if res.get("exceptionDetails"):
            text = str(res["exceptionDetails"].get("text") or "JavaScript evaluation error")
            raise CDPError(text)
        return (res.get("result") or {}).get("value")

    def _page_meta(self) -> dict[str, str]:
        meta = self._eval(
            "({url: String(location.href || ''), title: String(document.title || ''), "
            "readyState: String(document.readyState || '')})"
        )
        if not isinstance(meta, dict):
            return {"url": "", "title": "", "readyState": ""}
        return {
            "url": str(meta.get("url") or ""),
            "title": str(meta.get("title") or ""),
            "readyState": str(meta.get("readyState") or ""),
        }


    def snapshot(
        self,
        *,
        max_elements: int = 150,
        include_text: bool = True,
        max_text_chars: int = 4000,
    ) -> dict[str, Any]:
        """Capture compact DOM/ARIA accessibility tree with stable interactive refs (e1, e2...)."""
        cap = max(10, min(int(max_elements), 400))
        meta = self._page_meta()
        tree = self._page_call("Accessibility.getFullAXTree", timeout=25.0)
        nodes = tree.get("nodes") or []
        self._refs.clear()
        elements: list[dict[str, Any]] = []
        lines: list[str] = []
        ref_idx = 0

        for node in nodes:
            if not isinstance(node, dict) or node.get("ignored"):
                continue
            role = _ax_val(node, "role").lower()
            name = _compact_text(_ax_val(node, "name"), 140)
            value = _compact_text(_ax_val(node, "value"), 120)
            backend_id = node.get("backendDOMNodeId")
            props = _ax_props(node)
            if props.get("hidden"):
                continue

            if role in _INTERACTIVE_ROLES and isinstance(backend_id, int):
                if ref_idx >= cap:
                    continue
                ref_idx += 1
                ref = f"e{ref_idx}"
                is_password = bool(props.get("protected")) or (
                    role == "textbox" and "password" in name.lower()
                )
                safe_val = "[redacted]" if (is_password and value) else value
                state_flags: list[str] = []
                for flag in ("checked", "selected", "expanded", "disabled", "focused", "required"):
                    fval = props.get(flag)
                    if fval is True or (
                        isinstance(fval, str) and fval not in ("false", "none", "")
                    ):
                        state_flags.append(f"{flag}={fval}" if isinstance(fval, str) else flag)
                entry: dict[str, Any] = {
                    "ref": ref,
                    "role": role,
                    "name": name,
                    "backendDOMNodeId": backend_id,
                    "is_password": is_password,
                }
                if safe_val:
                    entry["value"] = safe_val
                if state_flags:
                    entry["states"] = state_flags
                self._refs[ref] = entry
                public_entry = {k: v for k, v in entry.items() if k != "backendDOMNodeId"}
                elements.append(public_entry)
                desc = f"[{ref}] {role}"
                if name:
                    desc += f' "{name}"'
                if safe_val:
                    desc += f" value={safe_val!r}"
                if state_flags:
                    desc += f" ({', '.join(state_flags)})"
                lines.append(desc)
            elif role in _LANDMARK_ROLES and name:
                level = props.get("level")
                prefix = f"h{level}" if role == "heading" and level else role
                lines.append(f"# {prefix}: {name}")

        result: dict[str, Any] = {
            "url": meta["url"],
            "title": meta["title"],
            "tab_id": self._target_id,
            "browser_mode": self._endpoint.get("mode"),
            "browser": self._endpoint.get("browser"),
            "interactive_count": len(elements),
            "tree": "\n".join(lines),
            "elements": elements,
        }
        if include_text:
            body_text = self.extract_text(max_chars=max(200, min(int(max_text_chars), 16000)))
            result["page_text"] = body_text["text"]
        self._remember_cli_tab(snapshot=True)
        return result

    def _resolve_object_id(
        self,
        *,
        ref: str | None = None,
        selector: str | None = None,
        text: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Resolve an interactive ref, CSS selector, or visible text to a CDP RemoteObject ID."""
        meta: dict[str, Any] = {}
        if ref:
            key = ref.strip()
            entry = self._refs.get(key) or self._restore_cli_ref(key)
            if entry is None:
                raise ValueError(
                    f"Unknown or stale element ref {ref!r}. Take a new browser snapshot."
                )
            resolved = self._page_call(
                "DOM.resolveNode", {"backendNodeId": int(entry["backendDOMNodeId"])}
            )
            obj_id = str((resolved.get("object") or {}).get("objectId") or "")
            if not obj_id:
                raise ValueError(
                    f"Element {ref!r} is no longer attached to the DOM. "
                    "Call browser_snapshot again."
                )
            meta = dict(entry)
            return obj_id, meta
        if text:
            needle = " ".join(text.casefold().split())
            if not needle:
                raise ValueError("Specify non-empty text to click")
            self.snapshot(include_text=False)
            labels = {
                key: " ".join(str(entry.get("name") or "").casefold().split())
                for key, entry in self._refs.items()
            }
            matches = [key for key, label in labels.items() if label == needle]
            if not matches:
                # "Run" may identify "Run analysis", but never "Rerun".
                word = re.compile(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])")
                matches = [key for key, label in labels.items() if word.search(label)]
            if len(matches) == 1:
                return self._resolve_object_id(ref=matches[0])
            if len(matches) > 1:
                raise ValueError("Several elements match that text. Choose a snapshot ref.")
            if not selector:
                raise ValueError("No element matches that text. Take a new browser snapshot.")
        if selector:
            expr = f"document.querySelector({json.dumps(selector)})"
            res = self._page_call("Runtime.evaluate", {"expression": expr, "returnByValue": False})
            obj = res.get("result") or {}
            obj_id = str(obj.get("objectId") or "")
            if not obj_id or obj.get("subtype") == "null":
                raise ValueError(f"No element matched selector {selector!r}")
            return obj_id, {"selector": selector}
        raise ValueError("Specify ref (from browser_snapshot), selector, or text")


    def _call_on_object(
        self,
        object_id: str,
        fn_decl: str,
        args: list[Any] | None = None,
        *,
        by_value: bool = True,
    ) -> Any:
        payload: dict[str, Any] = {
            "objectId": object_id,
            "functionDeclaration": fn_decl,
            "returnByValue": by_value,
        }
        if args:
            payload["arguments"] = [{"value": a} for a in args]
        res = self._page_call("Runtime.callFunctionOn", payload)
        if res.get("exceptionDetails"):
            raise CDPError(str(res["exceptionDetails"].get("text") or "Element action failed"))
        return (res.get("result") or {}).get("value" if by_value else "objectId")

    def navigate(self, url: str, *, wait_seconds: float = 10.0) -> dict[str, Any]:
        safe_url = validate_navigation_url(url)
        client, _ = self._ensure_connected()
        with suppress(CDPError):
            if self._is_simjecture_tab(self._page_meta().get("url", "")):
                created = client.call("Target.createTarget", {"url": "about:blank"})
                tid = str(created.get("targetId") or "")
                if tid:
                    self._attach_target(tid)
        nav = self._page_call("Page.navigate", {"url": safe_url}, timeout=30.0)
        if nav.get("errorText"):
            raise CDPError(f"Navigation failed: {nav['errorText']}")
        deadline = time.monotonic() + max(0.5, min(float(wait_seconds), 30.0))
        while time.monotonic() < deadline:
            with suppress(CDPError):
                state = self._eval("document.readyState")
                if state == "complete":
                    break
            time.sleep(0.15)
        self._refs.clear()
        return self.snapshot(max_elements=120, include_text=True, max_text_chars=3000)

    def _show_agent_cursor(self, x: float, y: float, *, click: bool = False) -> None:
        """Render a lightweight floating agent cursor + click ripple inside the page."""
        js = f"""(() => {{
            const id = '__simjecture_agent_cursor';
            let cur = document.getElementById(id);
            if (!cur) {{
                cur = document.createElement('div');
                cur.id = id;
                cur.style.cssText = (
                    'position:fixed;left:0;top:0;width:20px;height:20px;'
                    + 'pointer-events:none;z-index:2147483647;'
                    + 'transition:transform 160ms cubic-bezier(.2,.8,.2,1);'
                    + 'filter:drop-shadow(0 2px 4px rgba(0,0,0,.35));'
                );
                const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
                svg.setAttribute('viewBox', '0 0 24 24');
                svg.setAttribute('width', '20');
                svg.setAttribute('height', '20');
                const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
                p.setAttribute('d', 'M3 2l7 19 2.6-7.4L20 11z');
                p.setAttribute('fill', '#2563eb');
                p.setAttribute('stroke', '#ffffff');
                p.setAttribute('stroke-width', '1.8');
                svg.appendChild(p);
                cur.appendChild(svg);
                (document.documentElement || document.body).appendChild(cur);
            }}
            cur.style.transform = 'translate(' + {round(x, 1)} + 'px,' + {round(y, 1)} + 'px)';
            if ({'true' if click else 'false'}) {{
                const ring = document.createElement('div');
                ring.style.cssText = (
                    'position:fixed;pointer-events:none;z-index:2147483646;'
                    + 'left:' + ({round(x, 1)} - 14) + 'px;top:' + ({round(y, 1)} - 14) + 'px;'
                    + 'width:28px;height:28px;border-radius:999px;'
                    + 'border:2.5px solid #2563eb;background:rgba(37,99,235,0.18);'
                    + 'transition:transform 260ms ease-out,opacity 260ms ease-out;'
                );
                (document.documentElement || document.body).appendChild(ring);
                requestAnimationFrame(() => {{
                    ring.style.transform = 'scale(1.8)';
                    ring.style.opacity = '0';
                }});
                setTimeout(() => ring.remove(), 300);
            }}
        }})()"""
        with suppress(CDPError):
            self._eval(js)

    def click(
        self,
        *,
        ref: str | None = None,
        selector: str | None = None,
        text: str | None = None,
    ) -> dict[str, Any]:
        obj_id, meta = self._resolve_object_id(ref=ref, selector=selector, text=text)
        box = self._call_on_object(
            obj_id,
            """function() {
                this.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
                const r = this.getBoundingClientRect();
                return {x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height};
            }""",
        )
        if not isinstance(box, dict) or not box.get("w") or not box.get("h"):
            raise CDPError("Target is hidden. Take a new browser snapshot.")
        x, y = float(box["x"]), float(box["y"])
        self._page_call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        # Hover may have opened a menu or moved the target since we measured it.
        if not self._call_on_object(
            obj_id,
            """function(x, y) {
                if (!this.isConnected || this.matches(':disabled, [aria-disabled=true]'))
                    return false;
                const hit = this.getRootNode().elementFromPoint(x, y);
                return !!hit && this.contains(hit);
            }""",
            [x, y],
        ):
            raise CDPError("Target is disabled or covered. Take a new browser snapshot.")
        self._show_agent_cursor(x, y, click=True)
        for event in ("mousePressed", "mouseReleased"):
            self._page_call(
                "Input.dispatchMouseEvent",
                {"type": event, "x": x, "y": y, "button": "left", "clickCount": 1},
            )
        time.sleep(0.2)
        return {"ok": True, "clicked": meta.get("ref") or selector or text, **self._page_meta()}

    def type_text(
        self,
        text: str,
        *,
        ref: str | None = None,
        selector: str | None = None,
        clear: bool = True,
        submit: bool = False,
    ) -> dict[str, Any]:
        obj_id, meta = self._resolve_object_id(ref=ref, selector=selector)
        guard = self._call_on_object(obj_id, _PREPARE_INPUT, [bool(clear)], by_value=False)
        if not guard:
            raise CDPError("Target is not an editable, focused field. Take a new snapshot.")
        try:
            info = self._call_on_object(guard, "function() { return this.info; }")
            if info.get("x") and info.get("y"):
                self._show_agent_cursor(float(info["x"]), float(info["y"]), click=False)
            if info.get("moveEnd"):
                self._dispatch_key("End")
            if not self._call_on_object(guard, "function() { return this.focused(); }"):
                raise CDPError("Target lost focus. Take a new snapshot before typing.")
            if text or clear:
                self._page_call("Input.insertText", {"text": str(text)})
            check = self._call_on_object(
                guard,
                "function(value, submit) { return this.verify(value, submit); }",
                [str(text), bool(submit)],
            )
            result = {
                "ok": bool(check["matched"]),
                "target": meta.get("ref") or selector,
                "typed_chars": check["typed"],
                "password_masked": bool(info.get("isPassword") or meta.get("is_password")),
                "enter_pressed": False,
                "submitted": False,
            }
            if not check["matched"]:
                result["reason"] = "The field rejected or changed the supplied text."
            elif submit and not check["ready"]:
                result.update(ok=False, reason="The target or focus changed. Enter was not sent.")
            elif submit:
                # Observe a single native Enter. Never retry on cancellation or navigation.
                outcome = self._submit_input(guard, has_form=bool(info.get("hasForm")))
                result["enter_pressed"] = True
                result["submitted"] = outcome["submitted"]
                if not outcome["submitted"] and (outcome["canceled"] or outcome["hasForm"]):
                    result.update(
                        ok=False,
                        reason="Enter was sent but submission was not confirmed. Check the page.",
                    )
            return {**result, **self._page_meta()}
        finally:
            with suppress(CDPError):
                self._page_call("Runtime.releaseObject", {"objectId": guard})

    def _submit_input(self, guard: str, *, has_form: bool) -> dict[str, Any]:
        client, sid = self._client, self._session_id
        if client:
            client.drain_events()
        try:
            self._dispatch_key("Enter")
        finally:
            try:
                outcome = self._call_on_object(guard, "function() { return this.finish(); }")
            except CDPError:
                # A real form navigation can destroy the old execution context
                # before key-up. Only trust a new form event on this CDP session.
                navigated = bool(
                    has_form
                    and client
                    and client.drain_events(
                        lambda event: (
                            event.get("sessionId") == sid
                            and event.get("method")
                            in {"Page.frameRequestedNavigation", "Page.frameScheduledNavigation"}
                            and event.get("params", {}).get("reason")
                            in {"formSubmissionGet", "formSubmissionPost"}
                        )
                    )
                )
                outcome = {"submitted": navigated, "hasForm": has_form, "canceled": True}
        return outcome

    def press_key(self, key: str) -> dict[str, Any]:
        self._dispatch_key(key)
        return {"ok": True, "key": key, **self._page_meta()}

    def _dispatch_key(self, key: str) -> None:
        parts = [p.strip() for p in str(key or "").split("+") if p.strip()]
        if not parts:
            raise ValueError("Specify a key name such as Enter, Tab, Escape, or Control+a")
        modifiers = 0
        mod_map = {"alt": 1, "control": 2, "ctrl": 2, "meta": 4, "cmd": 4, "shift": 8}
        for mod in parts[:-1]:
            bit = mod_map.get(mod.lower())
            if bit is None:
                raise ValueError(f"Unknown key modifier: {mod!r}")
            modifiers |= bit
        main = parts[-1]
        default_code = f"Key{main.upper()}" if len(main) == 1 else main
        default_vk = ord(main.upper()[0]) if len(main) == 1 else 0
        key_val, code_val, vk = _KEY_DEFINITIONS.get(
            main.lower(), (main, default_code, default_vk)
        )
        printable = len(key_val) == 1 and modifiers in (0, mod_map["shift"])
        if printable and modifiers == mod_map["shift"]:
            key_val = key_val.upper()
        base = {
            "key": key_val,
            "code": code_val,
            "windowsVirtualKeyCode": vk,
            "nativeVirtualKeyCode": vk,
            "modifiers": modifiers,
        }
        down_params = {**base, "type": "rawKeyDown" if modifiers and not printable else "keyDown"}
        if printable:
            down_params["text"] = key_val
        elif key_val == "Enter":
            down_params["text"] = "\r"
        self._page_call("Input.dispatchKeyEvent", down_params)
        self._page_call("Input.dispatchKeyEvent", {**base, "type": "keyUp"})

    def select_option(
        self,
        value: str,
        *,
        ref: str | None = None,
        selector: str | None = None,
    ) -> dict[str, Any]:
        obj_id, meta = self._resolve_object_id(ref=ref, selector=selector)
        chosen = self._call_on_object(
            obj_id,
            """function(targetVal) {
                if (this.tagName !== 'SELECT') {
                    throw new Error('Target element is not a <select>');
                }
                if (!this.isConnected || this.matches(':disabled, [aria-disabled=true]'))
                    return null;
                const needle = String(targetVal);
                for (const opt of this.options) {
                    if (opt.value === needle || (opt.textContent || '').trim() === needle) {
                        if (opt.matches(':disabled, [aria-disabled=true]') ||
                            opt.closest('optgroup:disabled, optgroup[aria-disabled=true]'))
                            return null;
                        this.selectedIndex = opt.index;
                        this.dispatchEvent(new Event('input', {bubbles: true}));
                        this.dispatchEvent(new Event('change', {bubbles: true}));
                        return {value: opt.value, label: (opt.textContent || '').trim()};
                    }
                }
                throw new Error('Option not found: ' + needle);
            }""",
            [str(value)],
        )
        if not isinstance(chosen, dict):
            raise CDPError("Dropdown or option is disabled or unavailable.")
        return {"ok": True, "target": meta.get("ref") or selector, "selected": chosen}

    def scroll(
        self,
        *,
        direction: str = "down",
        amount: int = 600,
        ref: str | None = None,
    ) -> dict[str, Any]:
        dist = max(50, min(int(amount), 5000))
        d = direction.strip().lower()
        dx, dy = {"down": (0, dist), "up": (0, -dist), "right": (dist, 0), "left": (-dist, 0)}.get(
            d, (0, 0)
        )
        if dx == 0 and dy == 0:
            raise ValueError("direction must be up, down, left, or right")
        if ref:
            obj_id, _ = self._resolve_object_id(ref=ref)
            pos = self._call_on_object(
                obj_id,
                "function(dx, dy) { this.scrollBy(dx, dy); "
                "return {scrollTop: this.scrollTop, scrollLeft: this.scrollLeft}; }",
                [dx, dy],
            )
        else:
            pos = self._eval(
                f"(() => {{ window.scrollBy({dx}, {dy}); "
                "return {scrollY: Math.round(window.scrollY), scrollX: Math.round(window.scrollX), "
                "height: document.documentElement.scrollHeight}; })()"
            )
        return {"ok": True, "direction": d, "amount": dist, "position": pos}

    def wait(
        self,
        *,
        seconds: float = 1.0,
        text: str | None = None,
        selector: str | None = None,
    ) -> dict[str, Any]:
        budget = max(0.1, min(float(seconds), 15.0))
        deadline = time.monotonic() + budget
        if not text and not selector:
            time.sleep(budget)
            return {"ok": True, "waited_seconds": round(budget, 2), **self._page_meta()}
        while time.monotonic() < deadline:
            if selector:
                expr = f"Boolean(document.querySelector({json.dumps(selector)}))"
                matched = bool(self._eval(expr))
                if matched:
                    return {
                        "ok": True,
                        "matched": "selector",
                        "selector": selector,
                        **self._page_meta(),
                    }
            if text:
                expr = (
                    "String(document.body && document.body.innerText || '')"
                    f".includes({json.dumps(text)})"
                )
                matched = bool(self._eval(expr))
                if matched:
                    return {"ok": True, "matched": "text", "text": text, **self._page_meta()}
            time.sleep(0.2)
        return {
            "ok": False,
            "timed_out": True,
            "text": text,
            "selector": selector,
            **self._page_meta(),
        }


    def tabs(
        self,
        action: str = "list",
        *,
        tab_id: str | None = None,
        url: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        act = str(action or "list").strip().lower()
        # Listing and explicit switches must work even when the last tab vanished.
        client = self._connect_client()
        current = self._target_id or self._cli_state().get("tab_id")
        if act == "list":
            pages = self._page_targets()
            if not any(t.get("targetId") == current for t in pages):
                current = None
            return {
                "browser_mode": self._endpoint.get("mode"),
                "browser": self._endpoint.get("browser"),
                "active_tab_id": current,
                "tabs": [
                    {
                        "tab_id": str(t["targetId"]),
                        "title": str(t.get("title") or ""),
                        "url": str(t.get("url") or ""),
                        "active": str(t["targetId"]) == current,
                        "is_simjecture": self._is_simjecture_tab(str(t.get("url") or "")),
                    }
                    for t in pages
                ],
            }
        if act == "new":
            target_url = validate_navigation_url(url) if url else "about:blank"
            created = client.call("Target.createTarget", {"url": target_url})
            tid = str(created.get("targetId") or "")
            self._attach_target(tid)
            self._remember_cli_tab()
            return {"ok": True, "tab_id": tid, **self._page_meta()}
        if act == "switch":
            target = tab_id
            if not target and query:
                needle = str(query).strip().lower()
                pages = self._page_targets()
                non_sim = [p for p in pages if not self._is_simjecture_tab(str(p.get("url") or ""))]
                for pool in (non_sim, pages):
                    for p in pool:
                        hay = f"{p.get('title', '')} {p.get('url', '')}".lower()
                        if needle in hay:
                            target = str(p["targetId"])
                            break
                    if target:
                        break
            if not target:
                raise ValueError("Specify tab_id or matching query to switch tabs")
            client.call("Target.activateTarget", {"targetId": target})
            self._attach_target(target)
            self._remember_cli_tab()
            return {"ok": True, "tab_id": target, **self._page_meta()}
        if act == "close":
            target = tab_id or current
            if not target:
                raise ValueError("No active tab to close. List tabs and specify a tab ID.")
            pages = self._page_targets()
            page = next((t for t in pages if t.get("targetId") == target), None)
            if page is None or (not tab_id and self._is_simjecture_tab(str(page.get("url")))):
                raise CDPError("Selected tab is unavailable. List tabs and switch to a new target.")
            result = client.call("Target.closeTarget", {"targetId": target})
            if result.get("success") is False:
                raise CDPError("The browser could not close the selected tab.")
            if target == current:
                self._target_id = None
                self._session_id = None
                self._refs.clear()
                self._remember_cli_tab()
            return {"ok": True, "closed_tab_id": target}
        raise ValueError("action must be list, new, switch, or close")

    def back(self) -> dict[str, Any]:
        hist = self._page_call("Page.getNavigationHistory")
        idx = int(hist.get("currentIndex") or 0)
        entries = hist.get("entries") or []
        if idx <= 0 or not entries:
            return {"ok": False, "reason": "Already at earliest history entry", **self._page_meta()}
        self._page_call("Page.navigateToHistoryEntry", {"entryId": entries[idx - 1]["id"]})
        time.sleep(0.25)
        self._refs.clear()
        return {"ok": True, **self._page_meta()}

    def forward(self) -> dict[str, Any]:
        hist = self._page_call("Page.getNavigationHistory")
        idx = int(hist.get("currentIndex") or 0)
        entries = hist.get("entries") or []
        if idx + 1 >= len(entries):
            return {"ok": False, "reason": "Already at latest history entry", **self._page_meta()}
        self._page_call("Page.navigateToHistoryEntry", {"entryId": entries[idx + 1]["id"]})
        time.sleep(0.25)
        self._refs.clear()
        return {"ok": True, **self._page_meta()}

    def extract_text(
        self, *, selector: str | None = None, max_chars: int = 24000
    ) -> dict[str, Any]:
        cap = max(200, min(int(max_chars), 64000))
        if selector:
            expr = (
                f"(() => {{ const el = document.querySelector({json.dumps(selector)}); "
                "return el ? String(el.innerText || el.textContent || '') : null; })()"
            )
        else:
            expr = "String(document.body && document.body.innerText || '')"
        raw = self._eval(expr)
        if raw is None:
            raise ValueError(f"No element matched selector {selector!r}")
        text = str(raw)
        truncated = len(text) > cap
        return {
            "text": text[:cap],
            "truncated": truncated,
            "total_chars": len(text),
            **self._page_meta(),
        }

    def screenshot(
        self,
        output_dir: Path,
        *,
        filename: str | None = None,
        full_page: bool = False,
        include_base64: bool = False,
    ) -> dict[str, Any]:
        """Optional visual capture; Tier 1 browsing never requires screenshots."""
        safe_name = filename or f"browser-{time.time_ns()}.png"
        if not safe_name.lower().endswith(".png"):
            safe_name += ".png"
        dest = screenshot_path(output_dir, safe_name)
        params: dict[str, Any] = {"format": "png"}
        if full_page:
            params["captureBeyondViewport"] = True
        res = self._page_call("Page.captureScreenshot", params, timeout=25.0)
        b64 = str(res.get("data") or "")
        raw = base64.b64decode(b64, validate=True)
        save_screenshot(dest, raw)
        payload: dict[str, Any] = {
            "ok": True,
            "path": str(dest),
            "bytes": len(raw),
            "mime_type": "image/png",
            **self._page_meta(),
        }
        if include_base64:
            payload["data"] = b64
        return payload

    def close(self, *, stop_browser: bool = False, forget_tab: bool = False) -> dict[str, Any]:
        if self._client is not None:
            with suppress(Exception):
                self._client.close()
            self._client = None
        self._target_id = None
        self._session_id = None
        self._refs.clear()
        if forget_tab or stop_browser:
            self._remember_cli_tab()
        stopped = stop_managed_browser(self._state_dir) if stop_browser else False
        return {"ok": True, "stopped_managed_browser": stopped}
