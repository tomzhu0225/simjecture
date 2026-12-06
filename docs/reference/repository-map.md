# Repository map

| Path | Purpose |
|---|---|
| `src/conjecture_solver/` | Typed models, ledgers, sandbox, orchestration, providers, CLI, and local web UI |
| `packages/simjecture-monitor/` | Optional scientific-attention client, contract schemas, admission gate, GPU scorer, and offline SFT/RL training tools |
| `skills/` | Versioned model-readable interfaces and scientific practice |
| `capabilities/` | Harness-owned executable runtime manifests; optional solver binaries remain local and untracked |
| `environments/` | Release-pinned operator provisioning specifications |
| `schemas/` | Public, committed JSON Schemas |
| `demos/` | Recorded autonomous runs, compact audit records, and reproduction inputs |
| `research/` | Campaign specifications, study proposals, and research inputs |
| `packaging/` | Release installer scripts and distribution packaging assets |
| `media/` | Media assets used across documentation and releases |
| `ci/` | Committed CI test-timing baselines and ratcheting duration budgets |
| `scripts/` | Deployment, qualification, audit, and maintenance utilities |
| `tests/` | Deterministic, integration, replay, and scientific regression tests |
| `docs/` | Curated documentation |
| `AGENTS.md` | Contributor and coding-agent CI budget, test-isolation, and security-governance rules |

Local runtimes, provider credentials, mutable ledgers, and bulk raw campaign
artifacts are ignored by Git. A small release demo may commit a curated portable
record. Large scientific campaigns should publish compact audit records in the
repository and deposit complete immutable artifacts in a DOI-bearing data
archive.
