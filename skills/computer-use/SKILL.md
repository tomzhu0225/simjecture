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
- Users can grant **Allow this session** (for one conversation) or **Allow always**
  (and can revoke all permissions anytime in **Settings → Computer use**).
- If a tool call returns `code: "permission_required"`, pause and tell the user
  that an approval banner is waiting in Simjecture (they can click **Allow this
  session** or **Allow always**, then continue).

## DOM/ARIA-First Workflow (No Screenshots Needed)

Always prefer semantic DOM/ARIA snapshots over screenshots:
1. Call `browser_navigate(url=...)` — opens the URL in Simjecture's managed
   Windows Edge/Chrome window (or local Chromium) and returns an ARIA tree with
   interactive element refs (`e1`, `e2`, ...).
2. Inspect the returned `tree` and `elements` list (`[e1] link "Docs"`,
   `[e2] searchbox "Search"`, `[e3] button "Submit"`).
3. Interact semantically:
   - `browser_click(ref="e3")`
   - `browser_type(ref="e2", text="query", submit=True)`
   - `browser_select(ref="e5", value="Option A")`
   - `browser_press(key="Enter")` / `browser_scroll(direction="down")`
   - `browser_snapshot()` after dynamic updates to refresh refs.
   - `browser_extract_text()` for clean full-page or section text.
4. Only use `browser_screenshot` when inspecting visual layouts, plots, or
   `<canvas>` elements that have no DOM text.

## CLI Fallback (One-Shot / Non-MCP Agents)

If MCP tools are not yet attached in the current turn, request permission or
invoke the CLI directly:

```bash
simjecture computer request-permission --workspace <ROOT> --project <ID> --tier browser --reason "..."
simjecture computer browser --workspace <ROOT> --project <ID> navigate https://example.com
simjecture computer browser --workspace <ROOT> --project <ID> snapshot
simjecture computer browser --workspace <ROOT> --project <ID> click --ref e1
```
