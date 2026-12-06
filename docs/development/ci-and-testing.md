# CI and testing

Simjecture enforces a `< 5-minute` end-to-end CI wall-clock budget alongside 100%
preservation of sandbox, web-security, supply-chain, and scientific-integrity
checks. Contributors and coding agents must follow the rules summarized in
`AGENTS.md` and enforced statically and at runtime in CI.

## Partitioned 7-shard LPT architecture

The `deterministic-core-tests` matrix uses `scripts/ci_shard.py` (100% Python
stdlib) to discover `test_*.py` files from `pyproject.toml` `testpaths` and pack
them with deterministic integer-millisecond Longest Processing Time (LPT) scheduling
across two pools:

- **4 core shards (`--pool core`):** non-browser tests run with
  `pytest -n 2 --dist=worksteal` and skip Playwright/Chromium installation.
- **3 browser shards (`--pool browser`):** Playwright tests—detected via Python AST
  (`imports_playwright`), not filename suffixes alone—run serially (`-n 0`) to avoid
  Chromium memory and DOM contention while installing `--only-shell chromium`.

`scripts/ci_shard.py capabilities` inspects each shard's assigned files and emits
`NEEDS_EGL`, `NEEDS_NODE`, and `NEEDS_CJK_FONT` to `$GITHUB_OUTPUT` so optional OS,
Node.js, and CJK font dependencies follow files when LPT rebalances. Bubblewrap
(`bwrap`), both unprivileged user-namespace `sysctl`s, and a fail-closed `bwrap`
smoke probe run unconditionally on every Linux test shard.

## Coverage collection

Test shards run with `COVERAGE_CORE=sysmon`, a shard-unique `COVERAGE_FILE`, and
`--cov=conjecture_solver --cov-report=`. Do not enable `--cov-context=test` or
`--cov-branch` on Python 3.12; both disable `sysmon` and fall back to slow `ctrace`.
The required `deterministic-core` gate (`if: always()`, asserting every
`deterministic-core-*` dependency succeeded) downloads all seven coverage files into
an isolated directory, verifies exact regular-file count, and runs
`coverage combine` plus `coverage report --skip-empty` once via locked
`uv sync --frozen --only-group dev`.

## Duration budgets and refreshing `ci/test_timings.json`

`scripts/ci_shard.py run --ci-strict` enforces live JUnit XML limits on every shard:

| Scope | Unit / core | Browser (Playwright) |
|---|---|---|
| Single test | `<= 15s` | `<= 25s` |
| Single file | `<= 45s` | `<= 60s` |
| Shard pytest total | `<= 180s` warn / `<= 210s` fail | `<= 180s` warn / `<= 210s` fail |

Static LPT validation additionally enforces projected CI wall time `<= 270s`
(including `60s` setup budget) and skew ratio `<= 1.20`. Newly added `test_*.py`
files are scheduled automatically with conservative defaults (`5.0s` unit / `15.0s`
browser); deleted or renamed stale paths fail until pruned. Temporary entries in
`budget_overrides` require `max_seconds <= 120.0` and a `reason`, and auto-ratchet:
once a file drops below the standard ceiling, the override fails as an orphan.

Refresh `ci/test_timings.json` from downloaded CI JUnit XML artifacts and inspect
the resulting shard balance:

```bash
uv run python scripts/ci_shard.py refresh --junit /path/to/pytest-junit-*.xml \
  --output ci/test_timings.json --ema 0.7 --prune-missing
uv run python scripts/ci_shard.py plan --core-shards 4 --browser-shards 3
```

## Playwright deterministic-wait and isolation recipes

Reuse `tests/conftest.py` fixtures: session-scoped `chromium_browser` paired with a
fresh function-scoped `browser.new_context()` (`browser_context`, `make_context`, or
`page_expect` closing contexts in `try/finally`), `serve_http`/`serve_asgi`
(ephemeral `port=0`), `make_web_app(tmp_path)` (`scan_roots=(tmp_path,)`), and
`maybe_screenshot()` (opt-in via `SIMJECTURE_SAVE_SCREENSHOTS=1`).

- **Replace `page.wait_for_timeout(...)` for UI updates** with web-first assertions:
  `expect(page.locator("#status")).to_have_text("Ready")` or
  `expect(modal).to_be_hidden()`.
- **Replace sleep loops for DOM/JS state** with `locator.wait_for(state="attached")`
  or `page.wait_for_function("() => window.__ready === true")`.
- **Replace server/process startup sleeps** with `serve_http`/`serve_asgi` readiness
  events or `child.wait(timeout=...)`.

## Automated governance gate (`scripts/check_ci_rules.py`)

`scripts/check_ci_rules.py` runs in `< 0.5s` inside `deterministic-core-integration`
and `tests/test_ci_rules.py`:

| Family | Enforced invariants |
|---|---|
| `CI-COV-*` | `testpaths` completeness (`packages/*/tests`), zero `*_test.py` or stray `test_*.py`, `ci_shard.py verify` partition coverage, `--verify-pytest-collect` parity, zero tracked `.service.lock` files |
| `CI-SEC-*` | Workflow supply-chain hardening (`contents: read`, 40-char SHA pinning, `UV_FROZEN=1`/`--frozen`, zero `release.yml` caching, zero `${{` in `run:`, required ruleset checks, `if: always()` gate), `bwrap` + Windows `3.9`/`3.12` checks, all integration/WarpX/recorded-study commands, AST sandbox/auth/403/`study:`/CSP/XSS and 7-point `conftest.py` isolation checks, protected security/tamper tests, and `--ci-strict` forbidden CI skips |
| `CI-PERF-*` | Bounded job `timeout-minutes` ceilings, `ci_shard.py` + `--junitxml` + `--ci-strict` wiring, projected LPT wall `<= 270s` and skew `<= 1.20`, per-file budgets and orphan-override ratcheting, timing manifest integrity, `fail-fast: false` |
| `CI-LINT-*` | AST bans on `time.sleep` in browser tests, `.wait_for_timeout(...)` (`> 250ms` banned; `<= 250ms` requires `# ci-rule: allow-wait-for-timeout reason=...`), inline `chromium.launch()`/`sync_playwright()`, unit `time.sleep(x > 0.25)` without `# ci-rule: allow-sleep reason=...`, bare `os.chdir(...)`, and hardcoded `/tmp/` writes |

Run `uv run python scripts/check_ci_rules.py --verify-pytest-collect` and
`uv run pytest tests/test_ci_rules.py` before opening a PR. See
[CONTRIBUTING.md](https://github.com/tomzhu0225/simjecture/blob/main/CONTRIBUTING.md)
for general setup and [documentation development](documentation.md) for Sphinx checks.
