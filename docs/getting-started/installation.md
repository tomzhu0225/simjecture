# Installation

## One-command workspace installation

On Linux or inside an existing WSL distribution:

```bash
curl -fsSL https://github.com/tomzhu0225/simjecture/releases/latest/download/install.sh | bash
```

This command installs the latest stable release. The downloaded installer pins
its own release bundle and checksum so files from different versions never mix.
Existing projects, provider settings, runtimes, and older program versions are
preserved. For reproducible studies, select a versioned installer from the
[release page](https://github.com/tomzhu0225/simjecture/releases) and record its
version and checksum alongside your study.

No Git, Python environment, or CLI agent setup is required in advance. The bootstrap
fetches the versioned workspace bundle, verifies its SHA-256 checksum, installs `uv`
and Python 3.12 when needed, installs locked workspace dependencies, and starts the
browser interface on localhost. In **Settings → API connection**, add a compatible
API endpoint and key, or select an already installed CLI agent in the composer.

The installer uses `~/simjecture` by default:

- `app/<version>/`: source and an isolated Python environment for that release;
- `.runtime/`: shared installed scientific tools;
- `artifacts/projects/`: permanent conversations, input files and simulation/study outputs;
- `start-workspace`: start the installed version again.

An unrelated existing destination is never overwritten. Set `SIMJECTURE_INSTALL_DIR`
to choose another folder. Re-running the installer retries incomplete setup, and a new
release installs beside the old version before switching the launcher. It does not
remove older versions or research outputs.

To install without starting, or choose a different web port:

```bash
curl -fsSL https://github.com/tomzhu0225/simjecture/releases/latest/download/install.sh | bash -s -- --no-start
~/simjecture/start-workspace --port 8765
```

On Debian/Ubuntu the installer attempts to install Bubblewrap with `apt`; a non-root
user may see a `sudo` password prompt. `--no-system-packages` skips that step. On
container hosts that restrict user namespaces, see
[restricted containers](../how-to/restricted-containers.md) to configure PRoot or
native execution explicitly.

### Stable and experimental updates

The local workspace checks for stable releases by default. To try a release
candidate (RC), turn on **Settings → Environment → Show experimental releases**.
This preference is saved in the current browser. Stable updates stay available
separately. Choose **Review** to see which version would be installed, then
confirm or cancel. An experimental build may contain bugs. Save your work and
back up important projects before installing.

![Example of the optional experimental release card and its Review button](../_static/guides/experimental-updates.png)

Turning the switch off hides future previews and leaves the installed version
in place. When the final stable release is available, the usual **Update**
button offers it even if you turned previews off.

If you use the CLI, `simjecture update --check --preview` checks for a candidate
without installing it. Run `simjecture update --preview` to review the version
and confirm. The flag applies only to that command. For Git checkouts the
updater fast-forwards to the selected version's tag on `origin`.

Versions through 0.9.5 only check for stable releases. To try an RC from one
of those versions, use the versioned installer in the candidate's
[GitHub release notes](https://github.com/tomzhu0225/simjecture/releases).

### Managed installation and restricted hosts

On namespace-restricted hosts, a root invocation prepares a dedicated non-root
account and uses `/srv/simjecture` by default. The printed launcher handles future
root invocations by dropping privileges. A visible warning explains cooperative
PRoot execution. Existing unrelated installations are preserved.

Research tool Install buttons provision their own compatible dependencies using
managed environments and a shared package cache. System scientific compilers,
MPI and HDF5 do not have to be installed by hand. FLASH still requires the user's
licensed source and an application choice; FLASH and CUDA use the built-in agent
for configuration, build, registration and actual backend readiness checks.

### SSH servers

The workspace runs on the SSH server. Experiments run there by default; select
additional SSH workers through Machines. The installer prints a forwarding
command; run it on your local computer, for example:

```bash
ssh -N -L 8766:127.0.0.1:8765 user@your-server
```

Open `http://localhost:8766` locally. Use the SSH host and port you normally connect to;
behind a relay/NAT they may differ from the server's own address. The GUI is not exposed
as a public listener. Keep the server terminal open or use a session manager; detached
agents and simulation jobs keep their own deadlines if the web server closes.

### Source checkout

Developers can install from their current checkout with `bash scripts/install-workspace.sh`,
or manage dependencies themselves:

```bash
git clone https://github.com/tomzhu0225/simjecture.git
cd simjecture
uv sync --frozen --extra workspace
uv run simjecture doctor --profile core
uv run simjecture web
```

## Headless Python package

For a package-only installation and terminal automation with an existing native
agent, follow [Run a headless study](../how-to/headless-studies.md). That guide
covers package installation, the separate Bubblewrap prerequisite and a complete
launch/monitor/resume recipe.

## Agent login and API credentials

You can run Simjecture with either a compatible API endpoint or an installed native
CLI agent:

- **Compatible API:** open **Settings → API connection** in the workspace to save a
  base URL and API key (stored in a private mode-0600 file), or pass a private
  `--provider-config` file to `simjecture study --backend builtin` (requires the
  `workspace` extra). Keep credentials out of research files and version control.
- **Native CLI agents:** install and sign in to `codex`, `codex-glm`, `grok`, or `agy`
  on the machine running Simjecture, then select that agent and model in the workspace
  composer or CLI launcher. Native CLI agents keep their existing tools and host login.

See the [research workspace guide](research-workspace.md) for a walkthrough of
workspace setup.

## Optional simulation runtimes

The default Python sandbox includes NumPy, SciPy, and Matplotlib. Scientific runtimes
such as WarpX (CPU and CUDA), FLASH, Lean 4, FreeCAD, Gmsh, Elmer, Quantum ESPRESSO,
Warp LBM, ITER diagnostics, and EOS/opacity/atomic-physics tools (`atomec`, `feos`,
`material-eos`, `singularity-eos`, `m-aneos`, `optab`, `fac`) are installed on demand
into `.runtime/` and mounted read-only during experiments.

Install or verify a managed profile from the **Research tools** catalog in the browser
or from the command line:

```bash
uv run simjecture install warpx-cpu
uv run simjecture doctor --json
```

`simjecture install` is idempotent when a profile is already healthy; pass `--dry-run`
to preview commands or `--repair` to rebuild an unhealthy managed environment. CUDA
builds are kept separate rather than overwritten in place to preserve instrument
reproducibility.

FLASH source is obtained directly from the
[FLASH Center](https://flash.rochester.edu/site/flashcode/coderequest.html) under its
upstream license; Simjecture ships the `flash-mhd` skill and capability interface
without redistributing FLASH source or binaries. After building and registering a local
FLASH application, verify it with `uv run simjecture doctor --profile flash`.

For the full profile catalog and per-solver instructions, see
[deploying runtimes](../how-to/deploy-runtimes.md) and
[material EOS and opacity](../how-to/material-eos.md).

## Local web interface

The browser interface is included with the core installation and opens recorded studies
without Node.js or a model connection:

```bash
uv run simjecture web demos/kepler_energy/record --read-only
```

Running `simjecture web` opens the research workspace at `/`; the experiment monitor is
available at `/monitor`, and headless `status` and `watch` commands work over SSH. See
[Web interface](web-interface.md) and [SSH worker setup](../how-to/ssh-workers.md).
