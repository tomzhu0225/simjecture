# Run Ansys Zemax OpticStudio from WSL

The `zemax` adapter in [`simjecture windows`](windows-applications.md) runs
Ansys Zemax OpticStudio on the host Windows workstation from WSL via ZOS-API
Standalone (`.NET Framework 4.8` / `pythonnet`) on a COM STA main thread.

Jobs run directly under your Windows user account outside Linux Bubblewrap and
record exploratory receipts (`stage="exploration"`, `evidence_eligible=false`).
Native agents can load the `zemax-opticstudio` skill
(`read_skill(name="zemax-opticstudio")`).

## 1. Prepare a Windows Python virtual environment

Because Simjecture launches Windows Python with `-I -B -u -X utf8` (ignoring
`%APPDATA%\Python` user-site installs), install `pythonnet>=3.0.3` inside a
dedicated Windows Python 3.9–3.12 virtual environment:

```powershell
py -3.12 -m venv C:\Simjecture\zemax-venv
C:\Simjecture\zemax-venv\Scripts\python.exe -m pip install "pythonnet>=3.0.3"
```

## 2. Check and inspect without consuming a license seat

Discovery works without Windows Python or OpticStudio:

```bash
simjecture windows describe --application zemax
```

Verify Windows Python, `pythonnet` (`netfx`), `ZOSAPI_NetHelper.dll`,
`ZOSAPI.dll`, `ZOSAPI_Interfaces.dll`, and `OpticStudio.exe` with **zero
license seat consumption**:

```bash
simjecture windows check --application zemax \
  --installation '/mnt/c/Program Files/Ansys Zemax OpticStudio 2024 R2' \
  --python '/mnt/c/Simjecture/zemax-venv/Scripts/python.exe' \
  --timeout 90
```

Inspect closed `.zmx` (UTF-16LE or ANSI) and `.zar` archives completely offline
(no COM/CLR startup and zero license seat consumed):

```bash
simjecture windows inspect --application zemax \
  --installation '/mnt/c/Program Files/Ansys Zemax OpticStudio 2024 R2' \
  --python '/mnt/c/Simjecture/zemax-venv/Scripts/python.exe' \
  --project '/mnt/c/work/doublet.zmx'
```

To inspect an already-open OpticStudio GUI session with **Programming →
Interactive Extension** enabled without editing or closing it, pass
`--extension`:

```bash
simjecture windows inspect --application zemax \
  --installation '/mnt/c/Program Files/Ansys Zemax OpticStudio 2024 R2' \
  --python '/mnt/c/Simjecture/zemax-venv/Scripts/python.exe' \
  --extension
```

## 3. Submit sequential analyses or native ZOS-API scripts

Prefer self-contained `.zar` archives so custom `.agf` glass catalogs,
`COATING.DAT`, and CAD parts are sealed inside the input snapshot. For loose
`.zmx` or `.zos` files, pass required companion files explicitly with
repeatable `--extra-input PATH`:

```bash
simjecture windows submit --application zemax \
  --installation '/mnt/c/Program Files/Ansys Zemax OpticStudio 2024 R2' \
  --python '/mnt/c/Simjecture/zemax-venv/Scripts/python.exe' \
  --project '/mnt/c/work/doublet.zar' \
  --job-root '/mnt/c/work/application-jobs' \
  --operation sequential.analyze \
  --arguments '{"lens_units":"MM","parameters":[{"surface":1,"field":"thickness","value":6.0}],"analyses":["paraxial","spot_diagram","fft_mtf","wavefront_map"],"exports":["json","csv","png"]}' \
  --timeout 600
```

For custom ZOS-API workflows, use `--operation project.python` with
`--script ./automation.py` and `--arguments '{"parameters":{},"script":"inputs/automation.py"}'`.
Your script receives `TheApplication`, `TheSystem`, `ZOSAPI`, `work_directory`,
`scratch_directory`, `parameters`, and `result`.

Track submitted jobs with the shared lifecycle commands:

```bash
simjecture windows status '/mnt/c/work/application-jobs/zemax_JOB_ID'
simjecture windows wait '/mnt/c/work/application-jobs/zemax_JOB_ID'
simjecture windows cancel '/mnt/c/work/application-jobs/zemax_JOB_ID'
simjecture windows artifacts '/mnt/c/work/application-jobs/zemax_JOB_ID'
```

## 4. License serialization, graceful shutdown, and artifact hygiene

- **Seat-pool locking**: Zemax jobs declare `lock_scope = "seat-pool"`,
  sharing `seat-0.lock .. seat-(N-1).lock` across all OpticStudio versions on
  the workstation. Control seat concurrency with `SIMJECTURE_ZEMAX_MAX_SEATS`
  (default `1`).
- **FlexNet contention vs permanent license errors**: after
  `CreateNewApplication()`, the adapter inspects `IsValidLicenseForAPI` and
  `LicenseStatus`. Tier/expired errors fail fast; floating seat contention
  logs `stage="license_wait"` in `job/stage.json` and retries with bounded
  backoff inside `timeouts.license_wait_seconds`.
- **Two-stage graceful shutdown**: on `cancel` or timeout, the supervisor
  signals `job/soft-stop` and allows a 10 s grace window for daemon-watched
  `CloseApplication()` to return the FlexNet seat cleanly before invoking
  `TerminateJobObject()` plus a 2 s cooldown before releasing the seat lock.
- **Artifact hygiene**: `GetTextFile()` UTF-16LE/ACP exports are transcoded to
  UTF-8, PNG exports are guarded (`<= 2048x2048`, `< 4 MiB`), and bulky `.ZRD`
  ray databases are moved to `job/scratch/` outside `job/work/` unless
  `retain_zrd: true` is specified.

## 5. Independent optical physics verification

After a job reaches `succeeded`, run the pure-Python optical physics oracles in
`conjecture_solver.zemax_oracles` (`verify_zemax_job_results(job_dir)`) to
check:

1. Parameter read-back fidelity (`rel_tol=1e-12`).
2. Paraxial first-order ABCD ray-transfer matrix (`EFFL`, `BFL`, `WFNO`,
   `ENPD`, `EXPD`, `MAGN`, Petzval radius, symplectic `|det(M) - 1| < 1e-12`).
3. Raw ray-trace intercept vs `IAS_Spot` RMS/GEO spot consistency and vignetting.
4. Wavefront Error (WFE), orthonormal Zernike fit residual, and Maréchal/Strehl
   ratio consistency.
5. MTF normalization, non-negativity, circular-aperture diffraction ceiling,
   and cutoff frequency `1 / (lambda * F/#)`.
6. Passive coating energy conservation (`R + T <= 1`), NSC flux conservation
   with `1 / sqrt(N)` shot-noise scaling, Cloude coherency PSD, and Stokes
   physicality — with cross-check hooks against Simjecture's sandboxed
   [Optics PRT and Mitsuba Polarized](optics-and-polarized-raytracing.md)
   capabilities.

Run the offline Fraunhofer doublet and Cooke triplet preflight check anytime:

```bash
uv run python skills/zemax-opticstudio/examples/doublet_preflight.py
```
