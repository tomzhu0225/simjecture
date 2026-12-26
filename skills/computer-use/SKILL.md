---
name: computer-use
description: Use a browser or Windows desktop with the user's permission. Inspect page elements and desktop UI controls before acting.
---

# Simjecture Computer Use

Browser control and experimental Windows desktop control have separate permissions.
Both are available locally and disabled in hosted mode.

## Ask for access

Call the relevant tool directly. By default Simjecture asks in the chat and waits
for the user. **Allow for this chat** applies to the current conversation until
revoked. **Allow always** applies across the workspace. Only the user grants
access. Respect a denial, cancellation or takeover and stop the operation.
After an approval, check the result before retrying an action that could submit
a form or change data.

The user can revoke chat access beside the composer. Turning off the corresponding
switch in **Settings → Computer use** revokes existing grants across the workspace
and restores approval per conversation.

## Browser control

When Playwright is available, use it from the first action. Start with
`browser_tabs(action="list")` to identify the right tab. Avoid
navigating away from a user's work. Use a new tab for unrelated pages.
Prefer `browser_snapshot()` for DOM and accessibility information. Use a
screenshot when the content is visual, such as a plot or canvas.

Use the tools and argument names advertised by the connected server. Each
provider has its own tab identifiers and element references.

| Action | Playwright (MCP or API) | Built-in CDP controller |
| --- | --- | --- |
| Select a tab | `browser_tabs(action="select", index=1)` | `browser_tabs(action="switch", tab_id="…")` |
| Open a URL | `browser_navigate(url=…)` | `browser_navigate(url=…)` |
| Click a button | `browser_click(target="e3")` | `browser_click(ref="e3")` |
| Fill a field | `browser_type(target="e2", text="query")` | `browser_type(ref="e2", text="query")` |
| Choose an option | `browser_select_option(target="e5", values=["A"])` | `browser_select(ref="e5", value="A")` |
| Press Enter | `browser_press_key(key="Enter")` | `browser_press(key="Enter")` |

Use the references in the latest snapshot. Refresh after navigation, tab changes
or page updates. Set `submit=True` when typing to press Enter once.

With the [Playwright Extension](https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm)
the user picks an existing signed-in Edge or Chrome tab before clicking
**Allow** in the extension. An empty selection opens a blank tab. If the
expected tab is missing, ask the user to add it to the Simjecture tab group.
If Playwright cannot connect, explain the problem and stop. Do not open a
separate browser profile or use desktop control to work around it.

## CLI fallback

When Playwright is absent and no browser tools are attached, use the workspace
path and conversation ID provided by Simjecture. The built-in CDP controller
can attach to a local debugging endpoint or launch a separate browser profile.
Check the tab list before assuming a site is signed in. Replace the example
reference with one from the snapshot.

```bash
simjecture computer browser --workspace "$ROOT" --project "$ID" navigate https://example.com
simjecture computer browser --workspace "$ROOT" --project "$ID" snapshot
simjecture computer browser --workspace "$ROOT" --project "$ID" click --ref e1
```

## Experimental Windows desktop control

Desktop control requires Windows or WSL2 with Windows interop. Approval may
install `windows-mcp` into `%LOCALAPPDATA%\Simjecture`.

1. With `windows-mcp`, start with `Snapshot(use_vision=False)` for UI Automation
   labels or `Screenshot()` for a visual check. Use `Click(label=…)`, `Type(text=…)`,
   `Shortcut(shortcut="ctrl+s")` or `App(mode="switch", name=…)` as needed.
2. With built-in tools use `desktop_snapshot`, `desktop_click`, `desktop_type`
   and `desktop_hotkey`. The CLI equivalent starts with
   `simjecture computer desktop --workspace "$ROOT" --project "$ID" snapshot`.
3. The desktop indicator shows active control. Yield immediately when the user
   moves the mouse or types. Release control when finished using
   `ControlStatus(release=True)` or `desktop_control_status(release=True)`.
