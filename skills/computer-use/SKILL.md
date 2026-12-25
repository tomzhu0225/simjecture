---
name: computer-use
description: Control an external web browser (including Windows Edge/Chrome from WSL2) via DOM/ARIA accessibility snapshots without relying on screenshots.
---

# Simjecture Computer Use (Built-in Capability)

Simjecture ships built-in, permission-gated external browser control across all
supported backends (`agy`, `grok`, `codex`, `codex-glm`, and the built-in API
agent).

## Permission Model

Computer Use is **fail-closed** and disabled in hosted mode:
- Default global policy is **Ask per session**.
- Call browser tools directly (`browser_navigate(...)` or `simjecture computer browser ... navigate <URL>`). When permission has not been granted yet, Simjecture automatically shows an approval banner in the chat and waits for the user to click **Allow this session** or **Allow always**, then executes immediately in the same turn.
- Users can revoke access anytime in **Settings → Computer use**.

## DOM/ARIA-First Workflow (No Screenshots Needed)

Always prefer semantic DOM/ARIA snapshots over screenshots:
1. When Microsoft's official **Playwright Extension** is installed in Edge/Chrome
   (`https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm`),
   Simjecture automatically attaches Microsoft's `@playwright/mcp` (`playwright` MCP)
   directly to your existing logged-in Edge/Chrome tabs in the background (grouped in
   a blue "Simjecture" tab group). Call `browser_tabs(action="list")` first to see
   open tabs and `browser_tabs(action="switch", ...)` to jump to the right tab.
   If the extension is not installed yet, Simjecture falls back to its built-in
   DOM/ARIA browser engine (matching the browser Simjecture is open in).
2. Call `browser_navigate(url=...)` — opens the URL and returns an ARIA tree
   with interactive element refs (`e1`, `e2`, ...).
3. Inspect the returned `tree` and `elements` list (`[e1] link "Docs"`,
   `[e2] searchbox "Search"`, `[e3] button "Submit"`).
4. Interact semantically:
   - `browser_click(ref="e3")`
   - `browser_type(ref="e2", text="query", submit=True)`
   - `browser_select(ref="e5", value="Option A")`
   - `browser_press(key="Enter")` / `browser_scroll(direction="down")`
   - `browser_snapshot()` after dynamic updates to refresh refs.
   - `browser_extract_text()` for clean full-page or section text.
5. Only use `browser_screenshot` when inspecting visual layouts, plots, or
   `<canvas>` elements that have no DOM text.

## CLI Fallback (One-Shot / Non-MCP Agents)

If MCP tools are not yet attached in the current turn, invoke the CLI directly
(it automatically prompts for permission and proceeds once the user clicks Allow):

```bash
simjecture computer browser --workspace <ROOT> --project <ID> navigate https://example.com
simjecture computer browser --workspace <ROOT> --project <ID> snapshot
simjecture computer browser --workspace <ROOT> --project <ID> click --ref e1
```


## Tier 2: Experimental Desktop Control (Windows & WSL2 → Windows)

When permitted (`--tier desktop`), Simjecture attaches the standardized
MIT-licensed **`windows-mcp`** MCP server directly on Windows (or natively
over WSL2 → Windows stdio, auto-installed via SHA-256-verified `uv` into
`%LOCALAPPDATA%\Simjecture` on first use):

1. Prefer `Snapshot(use_vision=False)` for fast UI Automation element labels,
   window handles, and display geometry, or `Screenshot()` for visual context.
2. Act with `Click(loc=[x, y] | label=id)`, `Type(text=..., press_enter=...)`,
   `Shortcut(shortcut="win" | "ctrl+s")`, `App(mode="launch"|"switch", name=...)`,
   `Move(...)`, `Scroll(...)`, and `WaitFor(...)`.
3. Visual control indicator & safety: `windows-mcp` automatically renders a
   glowing blue border around active monitors, a top control banner, and a
   cursor ring with click ripples while AI controls the desktop. Moving your
   mouse or pressing a key immediately yields control back to you. Always call
   `ControlStatus(release=true)` when your desktop task is done.
