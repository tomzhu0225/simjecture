# Contributing

[中文操作指南：安装、Fork、开发和提交 PR](docs/zh-cn/research-group-guide.md)。

Thanks for helping improve Simjecture. You can contribute without running a full
research campaign or installing a scientific solver. Useful contributions include:

- reporting a reproducible bug or a confusing part of the interface;
- improving an example, installation step, or explanation;
- adding a small deterministic regression test;
- improving a runtime integration, scientific validation, or evidence workflow.

For a first change, pick one unclear documentation step or an edge case in an
existing test module. Keep it small enough to explain and review on its own.
Discuss large changes or scientific-policy changes with the maintainer before
investing in an implementation.

For scientific tools, diagnostics and studies, the
[contribution map](docs/development/contributing.md) links each kind of contribution
to a concrete starting point. [Open a contribution proposal](https://github.com/tomzhu0225/simjecture/issues/new/choose)
if you would like help choosing the scope. Domain review and clear documentation
are as useful as code: a well-explained numerical limitation can improve the next
research run.

## Report a problem

Include the exact package version and Git commit, operating system, execution
backend, minimal reproduction, expected result, and observed result. Identify
whether you are using a stable release or a preview; their features may differ.
Redact credentials and private paths. For security-sensitive issues, follow
[SECURITY.md](SECURITY.md) rather than posting the details publicly.

## Start developing

Use Linux (or WSL), Python 3.11+, and uv. From a source checkout:

```bash
uv sync --frozen
uv run pytest tests/test_models.py
```

The default `dev` dependency group includes pytest and Ruff. The example test
module checks model validation without provider credentials or a solver. Install
additional dependencies only when they are needed for your contribution.

## Check the part you changed

- **Python:** run `uv run ruff check .` and the affected test modules, then broaden
  coverage as appropriate. Follow nearby code, use clear names and consistent type
  annotations, and avoid unrelated reformatting. Ruff's rules are in
  [pyproject.toml](pyproject.toml)
- **CI rules and test budgets:** run
  `uv run python scripts/check_ci_rules.py --verify-pytest-collect` and
  `uv run pytest tests/test_ci_rules.py`. See
  [CI and testing](docs/development/ci-and-testing.md) and [AGENTS.md](AGENTS.md)
  for `< 5-minute` duration budgets, LPT sharding, browser-fixture isolation, and
  parallel-safety rules
- **Public models:** regenerate with `uv run simjecture schemas --output schemas`,
  then run `uv run simjecture schemas --output schemas --check` and relevant tests
- **Documentation:** use `uv sync --frozen --group docs`, then
  `uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html`.
  Run `uv run python scripts/check_docs_links.py docs/_build/html` as well.
  Check changed examples and links; see [documentation development](docs/development/documentation.md)
- **Browser UI:** add the `browser` dependency group with
  `uv sync --frozen --group browser`, install Chromium with
  `uv run playwright install chromium`, and run the affected browser tests.
  Add `--extra workspace` to the sync command when testing workspace features
- **Hosted service:** add `--extra public` and run `tests/test_public*.py`.
  General executor qualification additionally requires a dedicated Linux host,
  reserved job accounts, Landlock and libseccomp; the operator examples under
  `scripts/setup_public_*` must be adapted to that host
- **MCP interfaces:** install `--extra mcp` for the low-level compatibility bridge
  or `--extra knowledge` for the knowledge library. Run `tests/test_mcp_server.py`
  and `tests/test_knowledge.py` for protocol changes
- **Execution backends and scientific runtimes:** follow the relevant capability
  guide and probe the actual backend before testing. See
  [adding a capability](docs/how-to/add-a-capability.md) and
  [restricted hosts](docs/how-to/restricted-containers.md)

The [CI workflow](.github/workflows/ci.yml) covers the broader integration and
release suite; you do not need its full environment for every contribution.
Bubblewrap requires working user namespaces, and PRoot requires working tracing.
Note any unavailable prerequisites or skipped checks in your PR, and keep
regression tests offline without real provider credentials or paid model calls.

## Keep research records trustworthy

Simjecture is a research harness: agents choose scientific details; the harness
controls permissions, provenance, resource limits, and evidence eligibility.
Keep UI projections separate from durable scientific state, validate untrusted
inputs at their boundary, and do not bypass permission or evidence gates.

Label fixtures, commissioning runs, discovery runs, and confirmation evidence clearly,
and preserve original records when appending corrections. For workflow-specific rules,
see [evidence and claims](docs/concepts/evidence-and-claims.md) and
[methods review](docs/how-to/minimal-oversight.md).

## Before opening a pull request

- Use a focused branch from the intended base, and explain the change and any
  compatibility or migration effects
- Add deterministic regression tests for changed behavior, including relevant
  failure, restart, and recovery paths. Use fixtures and temporary directories
- Update affected examples, user documentation, and the changelog for user-visible
  changes. For UI changes, include desktop/narrow screenshots and the interaction tested
- List the tests and commands you ran along with any skipped checks
- Review the diff for secrets, generated output, and unrelated changes, then request
  maintainer review. Scientific-policy, security-boundary, and release changes
  require appropriate maintainer review before merging

## License and provenance

By contributing, you agree that your contribution is licensed under the
[Apache License 2.0](LICENSE). Identify upstream sources and retain required
copyright/license notices. Do not contribute code, data, solver material, or
unpublished third-party artifacts you lack permission to redistribute. Keep local
runtime installations, bulk simulation output, and credentials out of commits.
Cite scientific and software sources precisely, including versions and commits
when reporting results. See [CITATION.cff](CITATION.cff) and
[third-party notices](THIRD_PARTY_NOTICES.md).
