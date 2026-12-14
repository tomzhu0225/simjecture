---
name: zemax-opticstudio
description: Run Ansys Zemax OpticStudio ZOS-API Standalone analyses and trusted automation scripts from WSL with seat-pool license locking, UTF-16LE/binary hygiene, and quantitative optical physics verification oracles.
---

# Ansys Zemax OpticStudio (`simjecture windows --application zemax`)

`simjecture windows` invokes a host Windows Ansys Zemax OpticStudio installation
from WSL via a dedicated Windows Python 3.9+ virtual environment containing
`pythonnet` (.NET Framework 4.8 `netfx`). Jobs execute directly under the Windows
user account outside Linux Bubblewrap and record exploratory receipts
(`stage="exploration"`, `evidence_eligible=false`).

## References and preflight

- Windows `.NET 4.8` / COM STA / `.zar` / FlexNet seat guide:
  [references/zos-api-windows.md](references/zos-api-windows.md)
- Quantitative physics verification gates & `optics-prt-1.0` cross-checks:
  [references/optical-invariants.md](references/optical-invariants.md)
- Offline deterministic doublet + Cooke triplet preflight oracle check:
  `examples/doublet_preflight.py`

## Zero-license discovery, check, and offline inspection

Inspect schemas without any Windows installation:

```bash
simjecture windows describe --application zemax
```

Verify Windows Python, `pythonnet` (`netfx`), `ZOSAPI_NetHelper.dll`,
`ZOSAPI.dll`, `ZOSAPI_Interfaces.dll`, and `OpticStudio.exe` without consuming
a license seat:

```bash
simjecture windows check --application zemax \
  --installation '/mnt/c/Program Files/Ansys Zemax OpticStudio 2024 R2' \
  --python '/mnt/c/Simjecture/zemax-venv/Scripts/python.exe' \
  --timeout 90
```

Inspect closed `.zmx` (UTF-16LE or ANSI) and `.zar` archives completely offline
(zero license seat consumed), or connect read-only to an already-open GUI
session with Interactive Extension enabled (`--extension`):

```bash
simjecture windows inspect --application zemax \
  --installation '/mnt/c/Program Files/Ansys Zemax OpticStudio 2024 R2' \
  --python '/mnt/c/Simjecture/zemax-venv/Scripts/python.exe' \
  --project '/mnt/c/work/doublet.zmx'
```

## Submitting sequential and scripted jobs

Prefer self-contained `.zar` archives over loose `.zmx` files so custom `.agf`
glass catalogs, `COATING.DAT`, and CAD parts travel with the snapshot. For loose
`.zmx`/`.zos` projects, declare companion dependencies explicitly with repeatable
`--extra-input PATH` (do not rely on ambient Windows glass directories).

- **`sequential.analyze`**: stages the project, optionally applies LDE surface
  edits verified with `rel_tol=1e-12` read-back and optional `lens_units` guard
  (`MM`, `CM`, `IN`, `M`), runs requested ZOS-API analyses (`paraxial`,
  `spot_diagram`, `fft_mtf`, `huygens_mtf`, `wavefront_map`, `zernike_standard`,
  `batch_ray_trace`, `polarization_pupil`), transcodes UTF-16LE/ACP text exports
  to UTF-8, validates PNG exports (`<= 2048x2048`, `< 4 MiB`), and isolates bulky
  `.ZRD` files outside `job/work/` unless `retain_zrd: true`.
- **`project.python`**: stages `--script PATH` as `inputs/automation.py` with
  owned `TheApplication`, `TheSystem`, `ZOSAPI`, `work_directory`,
  `scratch_directory`, `parameters`, and `result` (trusted host code).

## Units, licensing, and verification discipline

- Always record **lens units** (`MM`/`CM`/`IN`/`M`), **wavelength units**
  (micrometers in `.zmx` `WAVM`), **wavefront error** (waves at primary
  wavelength), and **MTF frequency** (`lp/mm` in image space).
- Jobs serialize host-wide across OpticStudio versions using `seat-pool` locks
  (`SIMJECTURE_ZEMAX_MAX_SEATS`, default `1`). On cancel or timeout, the
  supervisor waits up to 10 s for graceful `CloseApplication()` before hard
  `TerminateJobObject()` and a 2 s FlexNet seat-reclaim cooldown.
- After every run, execute `conjecture_solver.zemax_oracles.verify_zemax_job_results()`
  on the sealed job directory and cross-check critical polarization or thin-film
  claims against Simjecture's sandboxed `optics-prt-1.0` or `mitsuba-polarized-1.0`.
