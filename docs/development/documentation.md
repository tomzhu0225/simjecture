# Documentation development

The public documentation uses Sphinx, MyST Markdown and the
[Furo theme](https://pradyunsg.me/furo/). Its light/dark identity uses the application's
approved brand assets directly; `docs/_static/docs.css` supplies the landing-page
layout and typography. Search, mobile navigation, source links and theme switching
come from Furo.

```bash
uv sync --frozen --group docs
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

The rendered site is published at [drawingsword.com/simjecture](https://drawingsword.com/simjecture/).
The `Publish documentation` workflow builds and checks relevant changes on `main`
before deploying to GitHub Pages. Pull requests run the same Sphinx and local-link
checks in CI. Publication does not require a package release, and the release
number shown in the sidebar comes from package metadata.

Treat warnings as build failures. Keep pages in one of four roles:

- tutorials teach through a complete learning path;
- how-to guides solve a specific operational task;
- reference documents the exact public interface;
- explanation describes architecture, scientific reasoning, and limitations.

Current user guides should stay in those four roles. Dated research and release
acceptance records stay at their existing `research/` and `testing/` paths and are
grouped in the [archive](../archive/index.md). Incremental implementation notes belong
in Git history.

## Give each fact one home

- `README.md`: the research loop, a concrete evidence example, quickstart and next steps
- `CONTRIBUTING.md`: ways to help, minimal setup and contribution-specific checks
- Installation and how-to guides: complete task recipes and their prerequisites
- Reference: exact command interfaces, compatibility aliases and import names
- Explanation: architecture, scientific contracts and limitations
- `CHANGELOG.md`: release changes; GitHub Releases use the matching section, as
  described in the [release process](releasing.md)
- Dated archive records: validation commands, measurements, context and known limits

When behavior changes, update its owning guide and link to it from entry points.
Do not copy the release diary, test totals, or the full CLI recipe into every page.
Keep historical reports intact and attach clearly labeled corrections when needed.
Change user guides when their instructions or claims change, rather than when the
package number changes.

Check CLI examples against `--help` and API claims against source and tests. Build
with warnings as errors and run `scripts/check_docs_links.py`. When an example requires
credentials, licensed solver source, GPU hardware, SSH workers, or Docker, state those
prerequisites upfront.

See [CONTRIBUTING.md](https://github.com/tomzhu0225/simjecture/blob/main/CONTRIBUTING.md)
for backend probes, coding checks, pull-request expectations, and licensing.

Use placeholders for credentials and local output directories in examples; never paste
real keys, private URLs, or unpublished third-party artifacts into documentation.

## Keep release maintenance small

| Kind of page | Version policy |
|---|---|
| README, installation and everyday guides | Use the latest stable installer or an unpinned stable package install. Describe behavior without repeating the current release number. |
| Generated site chrome | Read the build version from `pyproject.toml` in `docs/conf.py`. |
| Changelog and release acceptance | Record the exact version, tested commit, commands and outcomes once. Acceptance pages are indexed by the archive's glob toctree. |
| Scientific demos and audits | Freeze the original software, model, solver and data identities. Append corrections; do not relabel an old run as a new release. |
| Independently versioned capabilities and benchmarks | Keep their actual runtime or task-pack versions. They need not match the application version. |

A guide that requires a new feature should state that requirement where the user
needs it, especially during a preview. Do not remove dependency or compatibility
constraints merely to make text look evergreen. General instructions follow the
stable behavior; versioned records explain exactly what happened on an earlier
checkout.

## Editorial guidelines

- Lead entry pages with what the workflow does—framing a question, searching for
  counterexamples, committing repairs, and independent review—using crisp, direct
  engineering prose.
- State model assumptions and technical scope plainly once rather than repeating
  negative caveats at the end of every paragraph.
- Publish new demo records with their inputs, software and model versions, recorded
  outcomes, and a reproducible verification command, keeping credentials and private
  session details out of committed files.
- Keep historical demos clearly labeled with their original workflow and version so
  readers can distinguish current walkthroughs from archived runs.

For visual changes, inspect the generated site in light and dark modes at both desktop
and mobile widths, exercise search and sidebar navigation, and verify any raw HTML
landing-page links (Sphinx does not check destinations inside raw HTML blocks).
