# Simjecture Agent & Contributor Governance Rules

Every pull request, script, and test must obey two non-negotiable contracts:

1. **Hard `< 5-minute` CI wall-clock budget:** end-to-end CI stays below 5 minutes
   (projected shard wall `<= 270s` including `60s` setup overhead; bounded job
   `timeout-minutes` ceilings enforced).
2. **100% security and scientific-integrity preservation:** never weaken, mock out,
   or delete sandbox (`bwrap` + userns `sysctl`s + smoke probe), Windows boundary
   (`3.9` and `3.12`), auth/403/`--read-only`/CSRF/CSP/XSS, read-only `study:` root,
   symlink/hardlink/path-traversal, SHA-256 ledger/receipt, `--assert-falsified`
   benchmark, `simjecture schemas --output schemas --check`, 11 recorded-study
   audit, `warpx-instrument`, or SHA-pinned `uv sync --frozen` workflow checks.

## Test naming and duration budgets

- Place all tests under `pyproject.toml` `testpaths` (`tests/**/test_*.py` or
  `packages/*/tests/test_*.py`). Never create `*_test.py` files or stray
  `test_*.py` files outside `testpaths`.
- Respect per-test and per-file runtime ceilings enforced live from JUnit XML:
  - **Unit / core tests:** `<= 15s` per test, `<= 45s` per file.
  - **Browser (Playwright) tests:** `<= 25s` per test, `<= 60s` per file.
  - Split oversized modules or lift immutable setup to module-scoped fixtures
    instead of breaching budgets.
- `ci/test_timings.json` auto-ratchets. Newly added `test_*.py` files are
  auto-scheduled by `scripts/ci_shard.py` with conservative defaults (`5s` unit,
  `15s` browser) so PRs do not conflict on the manifest. Prune deleted/renamed
  paths via `scripts/ci_shard.py refresh --prune-missing`. Any temporary entry in
  `budget_overrides` requires `max_seconds <= 120.0` and a `reason`, and must be
  deleted once the file falls below the standard ceiling (orphan overrides fail).
- Never add unconditional `@pytest.mark.skip` or `@pytest.mark.xfail`. Under
  `--ci-strict`, any CI skip mentioning `bwrap`/`bubblewrap`, Linux namespaces,
  Playwright/Chromium, Node.js, or headless EGL fails the build.

## Browser and server fixtures (`tests/conftest.py`)

- Reuse the session-scoped `chromium_browser` fixture with a fresh function-scoped
  `browser.new_context()` (via `browser_context`, `make_context`, or `page_expect`
  with `try/finally: context.close()`). Never share a `BrowserContext` or `Page`
  across tests.
- Never call `.chromium.launch(...)` or `sync_playwright(...)` inline in test files
  (unless justified with `# ci-rule: allow-dedicated-browser reason=...`).
- Never call `time.sleep(...)` or `page.wait_for_timeout(...)` in browser tests.
  Use Playwright web-first assertions (`expect(...)`, `locator.wait_for()`,
  `page.wait_for_function(...)`). A `<= 250ms` settle wait requires
  `# ci-rule: allow-wait-for-timeout reason=...`; `> 250ms` is banned.
- In non-browser tests, avoid literal `time.sleep(x > 0.25)` unless justified with
  `# ci-rule: allow-sleep reason=...`; use `child.wait(timeout=...)` and event or
  adaptive-backoff polling instead.
- Gate diagnostic/preview screenshots with `maybe_screenshot()` (writes only when
  `SIMJECTURE_SAVE_SCREENSHOTS=1`). Use `serve_http`/`serve_asgi` for fast
  shutdown and deterministic server readiness.

## Parallel (`pytest-xdist`) isolation

Core shards execute with `-n 2 --dist=worksteal`; every test must be worker-safe:

- Write all temporary files to `tmp_path`. Never write to hardcoded `/tmp/...`,
  tracked `demos/`, or shared repo-root `artifacts/`.
- Pass `scan_roots=(tmp_path,)` and `runs_root=tmp_path` (or use `make_web_app`)
  whenever constructing workspace/web applications so tests never scan `demos/` or
  leave untracked `.service.lock` files.
- Bind test servers to ephemeral `port=0` and switch working directories with
  `monkeypatch.chdir(...)` (never bare `os.chdir(...)`).
- Restore process-global signal handlers and reap child processes in `finally:`.
- Keep tests offline: intercept external fetches locally, never require paid API
  keys, and never run live `sudo` or `apt-get` commands.

## Required pre-PR checks

Run these checks before opening or updating a PR:

```bash
uv run python scripts/check_ci_rules.py --verify-pytest-collect
uv run pytest tests/test_ci_rules.py
uv run ruff check .
uv run python scripts/ci_shard.py plan --core-shards 4 --browser-shards 3
```

When editing `docs/`, also build with Sphinx `-W` and verify local links. For full
CI architecture, timing-refresh steps, Playwright recipes, and rule IDs, see
[docs/development/ci-and-testing.md](docs/development/ci-and-testing.md) and
[CONTRIBUTING.md](CONTRIBUTING.md).
