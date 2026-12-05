# Compare scientific coding agents

**Simjecture Bench** (pack `0.3.0`, versioned independently from the app)
evaluates scientific coding agents on deterministic plasma-diagnostics tasks
(`csv-energy` and `rz-diagnostics`). See the
[42-configuration benchmark sweep](../testing/owned-llm-benchmark-20261001.md)
for published results.

## Prepare a task

Open **Benchmarks** in the workspace sidebar, choose **Prepare conversation**,
select your agent and model, and send the prepared request. When it finishes,
return to **Benchmarks** and click **Grade delivered results**. Interactive mode
lets you test an agent in chat without a timer; use **Run your model** or
`simjecture llm-benchmark run` for timed leaderboard trials.

The equivalent CLI is:

```bash
simjecture llm-benchmark list
simjecture llm-benchmark prepare csv-energy --output ./bench/csv
# Give bench/csv/TASK.md to your coding agent; it writes its files in bench/csv.
simjecture llm-benchmark grade csv-energy --submission ./bench/csv \
  --output ./bench/csv-grade.json --model YOUR_MODEL --agent YOUR_AGENT
```

Preparation directories must be new so existing files are never overwritten. The
grader returns exit code 0 for a passing contract, 1 for a failed or incomplete
submission, and 2 for a setup error. Grading runs submitted code in the
configured execution backend (Bubblewrap by default; pass
`--execution-backend proot-cooperative` on dedicated non-root hosts where
namespaces are unavailable). Stop the agent before grading.

## Choose a task

| Task | Suggested agent budget | Input and required work |
|---|---:|---|
| `csv-energy` | 180 s | Two recorded CSV cases; reduce escaped radiation and radiation-stage energy loss, report their difference. |
| `rz-diagnostics` | 900 s | Two recorded 64×4 and 128×4 RZ cases, 401 HDF5 frames each; reduce inward kinetic energy, tracer compression, and radiation windows; deliver numerical plot data and grid differences. |

`csv-energy` requires only the base package; `rz-diagnostics` also requires
`h5py` (included in `simjecture[workspace]` or `simjecture[flash-demo]`). No
FLASH installation is needed to replay recorded diagnostics, and all input hashes
are recorded in `conjecture_solver/llm_bench/data/provenance.json`.

Grading is fully deterministic: the host reruns `reduce.py` on the recorded
cases and three synthetic numerical holdouts (varying energies, clocks, group
counts, leaf/covered blocks, and velocity signs), verifies immutable inputs,
output schemas, and plot arrays, renders canonical RZ plots on pass, and checks
that a findings report was delivered.

## Leaderboard and tradeoffs

The default view is **Official Simjecture results**, showing published trials
across two task tabs (`rz-diagnostics` and `csv-energy`). Local and community
runs appear under **Community & local**.

Sort by completion rate, fastest verified completion (median across passing
runs), or lowest estimated cost per attempt (mean API-equivalent cost across all
graded attempts, including failures). Three charts summarize each task:

- **Finish-time bars** and **cost bars:** Completed configurations sort from low
  to high. Unfinished configurations appear last in red (excluded from
  finish-time ranking), with cost bars showing recorded spend and labeled `≥`
  lower bounds.
- **Cost–time Pareto plot:** Cost runs left to right (log scale) and verified
  finish time runs top to bottom—**upper-left is better**. Outlined points mark
  the observed Pareto frontier for the sample, dashed lines link reasoning
  efforts within the same model and agent, and each model keeps a consistent
  color across all plots.

Cost figures use estimated standard short-context API token rates (including
Grok Build Fast CLI token rates, Groq reference rates for open-weight GPT-OSS,
DeepSeek peak rates, and Gemini introductory rates, while excluding hosted
tools, cache storage, discounts, subscriptions, and hardware). Unreported usage
and interrupted requests with incomplete counters remain unranked for cost. See
the **Methodology** panel in the
[standalone publication](../_static/benchmark-leaderboard.html) for full tariff
references and counter-accounting rules, or export a self-contained HTML
leaderboard with:

```bash
simjecture llm-benchmark export-page --output ./leaderboard.html
```

In the workspace **Benchmarks** tab, **Run your model** starts fresh timed
trials with any installed coding CLI or an API agent configured in **Settings**
(no fixed model allowlist required), polling progress and importing grades
automatically. **Import grades** loads single grade files or `{ "reports": [...] }`
bundles; **Download grades** exports sanitized host grades; **Export summary**
downloads aggregate statistics with per-trial timing/usage counters and source
hashes (without code, credentials, paths, or transcripts). Regrading or
reimporting a trial updates its record without adding duplicate repetitions.

Comparison groups hold task, pack contract, prompt, hardware, execution backend,
harness, runner version, budget, and continuation policy fixed. Compare complete
agent+model configurations across backends, or fix a single agent/version to
compare models directly:

- **Pass rate:** Calculated across all graded trials with a 95% Wilson interval
  (passes verified after the deadline count as timed failures).
- **Time and cost per success:** Total elapsed time or estimated spend across
  all attempts divided by verified successes; median first verified completion
  is shown separately.
- **Built-in API runner defaults:** 8,192 output tokens per request and 24
  action steps per episode (continuing incomplete episodes within the deadline);
  CLI agents keep their native prompts, tools, and defaults.
- **Archive views:** **Quality × time** plots pass rate against mean elapsed
  time; **Cost × time** colors points by pass rate. In archive summaries,
  configurations with fewer than five trials are marked provisional.

For a controlled runner, pass measurements through `grade --metadata trial.json`:

```json
{
  "model": "gpt-6.1-sol",
  "model_version": "gpt-6.1-sol",
  "agent": "codex",
  "agent_version": "RECORD_INSTALLED_VERSION",
  "settings": {"reasoning_effort": "high", "service_tier": "standard"},
  "comparison": {
    "protocol": "controlled",
    "budget_seconds": 180,
    "hardware": "RECORD_FIXED_HARDWARE",
    "harness_version": "RECORD_INSTALLED_VERSION",
    "runner_version": "RECORD_INSTALLED_VERSION",
    "prompt_sha256": "REPLACE_WITH_64_HEX_DIGITS",
    "continuation_policy": "original-deadline-generic"
  },
  "wall_seconds": null,
  "first_verified_completion_seconds": null,
  "input_tokens": null,
  "cached_input_tokens": null,
  "cache_write_input_tokens": null,
  "output_tokens": null,
  "requests_without_usage": null,
  "max_request_input_tokens": null,
  "reported_cost_usd": null
}
```

Replace placeholders with the runner's actual records without inventing unknown
counters, and include the Git commit in harness/runner version labels for
development builds. Record `first_verified_completion_seconds` around the host
verifier call; trial identity and task contract hashes are assigned by the host.

```bash
simjecture llm-benchmark grade csv-energy --submission ./trial-1 \
  --output ./trial-1-grade.json --metadata ./trial-1-metadata.json
simjecture llm-benchmark leaderboard --reports ./trial-*-grade.json \
  --output ./leaderboard.json
```

Published official grades ship with the task pack; local trials and community
submissions appear in separate `community-controlled` comparison groups with
their self-reported hardware and protocol metadata.

### Run a custom model from the terminal

Create a configuration array, for example:

```json
[
  {"id":"sol-high", "backend":"codex", "model":"gpt-6.1-sol", "effort":"high"},
  {"id":"custom-api", "backend":"builtin", "model":"YOUR_MODEL_ID",
   "provider_config":"/absolute/path/to/private-provider.json"}
]
```

The private provider file contains `model`, `backend`, `base_url`, `api_key`,
and optionally `protocol: "native-tools"` (keep it out of public submissions;
native CLIs use their existing logins). Supported backends are `codex`,
`codex-glm`, `grok`, `agy`, and `builtin`. AGY uses its model-profile ID for
effort, while Codex accepts its native effort levels (including `ultra` where
supported).

```bash
simjecture llm-benchmark run --config models.json --output ./model-trials \
  --repeats 5 --workers 4
```

Use `--workspace /path/to/runs/.workspace` to import grades into an existing GUI,
`--tasks csv-energy` to run a single task, or `--numerical-python /path/to/python`
to choose the agent's numerical environment. The timed runner reserves 10 seconds
for final verification, returns only failed public-case field labels on
continuation (without hidden fixtures), and grades submitted reducers in
Bubblewrap.

Private traces and provider files stay local; share only `trials/*/public-grade.json`
or exports from **Download grades**. To submit community results, open a pull
request adding your bundle under `src/conjecture_solver/llm_bench/results/community/`
with your hardware, software, agent settings, and runner protocol. Accepted
bundles load automatically under `community-controlled` (as do imported external
GUI grades).

## Export for Harbor

```bash
simjecture llm-benchmark export csv-energy --output ./harbor-tasks/csv-energy
simjecture llm-benchmark export rz-diagnostics --output ./harbor-tasks/rz-diagnostics
```

The export follows [Harbor's task format](https://docs.harborframework.com/core-concepts/tasks/overview):
instructions, Docker environment, task configuration, verifier and oracle solution.
It requests schema 1.3, an unprivileged agent with public networking, a fixed timeout,
and a [separate verifier container](https://docs.harborframework.com/core-concepts/tasks/separate-verifier).
Only declared artifacts transfer to the verifier. The verifier runs submitted code
under an unprivileged UID and retains grading authority in its root process; its
test code and reference reductions are not included in the agent image.

Harbor export is experimental. Use a Harbor release supporting schema 1.3 and
separate verifier containers on a Docker host, and validate exported tasks with
Harbor's oracle and no-op controls before running paid model trials.

## Record a fair comparison

Hold model, agent/version, prompt, task version, budget, continuation policy,
output limits, execution profile, and hardware fixed (or report any differences).
Continuation should keep the original deadline and use a generic progress
reminder rather than custom hints. Run multiple fresh trials, randomize model
order, and include failed attempts alongside passes.

Record first verified completion time, input/output tokens, cached input,
reasoning output, and requests with unknown usage (do not include keys, private
reasoning, or raw credential-bearing transcripts in public exports). For the
earlier live-simulation pilot that motivated this pack, see the
[MiMo/DeepSeek pilot](../testing/mimo-flash-comparison.md).

## Add live simulation work

To add a live FLASH benchmark variant, supply a qualified runtime, its exact
experiment launcher, and pinned source/template/table hashes. Verify the launcher
first with [guided commissioning](guided-commissioning.md) and the
[research service](research-service.md), freeze grids, duration, diagnostic
cadence, and comparison rules, separate agent time from solver time, and publish
it as a new task version with oracle and no-op checks.
