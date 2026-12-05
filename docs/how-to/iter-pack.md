# ITER ecosystem pack

The ITER ecosystem pack packages CHERAB, Raysect, and IMAS-Python/IMAS-Validator
in an isolated runtime for synthetic fusion diagnostics (independent of ITER
Organization; works with any configured agent and model).

## Install and run

In **Research tools**, open the **ITER pack** card and select **Install**.
The installer creates a separate managed environment and runs its numerical
preflight through the configured execution backend. **Run demo** creates a
conversation and opens a monitored simulation with downloadable JSON, netCDF,
CSV and a three-panel figure without consuming LLM tokens.

While setup runs, the card shows an indeterminate progress bar and elapsed time;
open the card to view live logs.
If installation or readiness fails, the card shows **Needs attention** and opens
the failure details. **Diagnose with agent** prepares a repair conversation with
the saved error, recent output and the ITER pack instructions. Review the draft,
choose your agent/model and send it to start recovery. **Retry installation**
repeats the installer and preserves earlier logs under the tool's `attempts/`
directory.

Equivalent CLI commands, from a deployment checkout:

```bash
simjecture install iter-pack
simjecture doctor --profile iter-pack
```

The runtime includes CHERAB 1.5.0, compatible Raysect 0.8.1.post1, pinned
CHERAB-ITER and CHERAB-IMAS source revisions, IMAS-Python and IMAS-Validator.
Build records retain package versions, requirements and installation duration.
The older NumPy/Raysect dependencies stay outside Simjecture's Python environment.
On hosts without a supported system Python, the installer provisions a local
Python 3.12 environment with the existing Micromamba bootstrap. Git and a C
compiler are required for the CHERAB extensions. No GPU or scheduler is needed.

The offline example checks:

- Raysect integration through a uniform sphere against its analytic chord length.
- CHERAB free-free emission scaling with electron and ion density.
- IMAS schema validation and a netCDF profile round-trip with an explicit DD version.
- Construction of three five-channel bolometer cameras from upstream mock IDS data.
- The CHERAB-ITER compiled geometry helper against a finite-difference derivative.

These offline checks verify the local installation; production studies require
real instrument geometry, atomic data, and domain validation.

## Use with an agent

Choose your backend/model in the workspace and ask, for example:

> Use the ITER pack to compare two synthetic plasma emission profiles from
> different viewing angles. Start from the working demo, quantify which signals
> distinguish them, and retain the assumptions and output plots.

The `iter-pack` skill is available through `read_skill` to API agents and through
files to native CLI agents. It links focused references rather than duplicating
upstream manuals. It explains data dictionary compatibility, atomic-data needs,
ray sampling, geometry provenance and the distinction between measured signals
and reconstructed profiles. In studies, the registered capability runs through `lab.run`, and installed
source packages stay readable.

## Shell-script startup errors on WSL

An immediate `/usr/bin/env: 'bash\r': No such file or directory` error means
the checkout has Windows CRLF line endings. The repository stores shell scripts
with Unix LF endings and enforces `eol=lf`, including when Git uses
`core.autocrlf=true`. For an older or already converted checkout, repair the file
before retrying installation:

```bash
sed -i 's/\r$//' skills/iter-pack/scripts/bootstrap.sh
```

If the error names plain `bash` without a carriage return, check that Bash is
installed and on `PATH`.

## Separate solver integrations

| Tool | Workspace action | Setup mode |
| --- | --- | --- |
| CHERAB / Raysect / IMAS | Install, Check readiness, Run demo | Managed one-click install |
| JOREK | Install with agent; check registered builds | Agent-assisted local build |
| SOLPS-ITER | Install with agent | Agent-assisted local build (experimental) |
| DINA-PS | Install with agent | Agent-assisted local build (experimental) |

JOREK, SOLPS-ITER, and DINA-PS are installed separately from user-supplied builds
via **Install with agent**. Guided setup records the source revision, build
configuration, model/harmonics scope, and build logs before registering the
compiled executable. See the [acceptance report](../testing/iter-pack-acceptance.md)
for measured installation timings and dependency notes.
