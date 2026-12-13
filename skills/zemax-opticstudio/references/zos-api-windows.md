# ZOS-API Standalone on Windows: `.NET 4.8`, COM STA, Artifacts & FlexNet Hygiene

## 1. Windows Python venv and `.NET Framework 4.8` (`netfx`)

Ansys Zemax OpticStudio ships `ZOSAPI_NetHelper.dll`, `ZOSAPI.dll`, and
`ZOSAPI_Interfaces.dll` targeting **.NET Framework 4.8 (`netfx`)**, not `.NET Core`.
Because Simjecture launches Windows Python with `-I -B -u -X utf8`, Windows
user-site packages (`%APPDATA%\Python`) are deliberately ignored.

Create a dedicated Windows virtual environment (Python 3.9–3.12):

```powershell
py -3.12 -m venv C:\Simjecture\zemax-venv
C:\Simjecture\zemax-venv\Scripts\python.exe -m pip install "pythonnet>=3.0.3"
```

Optional user scripts (`project.python`) may also install `zospy`, `numpy`, or
`scipy` inside that same venv, while the core Simjecture adapter requires only
the Python standard library plus `pythonnet`.

## 2. Mandatory initialization order

Every Standalone worker initializes in strict order:

1. `kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)` to suppress Windows Error
   Reporting and modal critical-error popups for child `OpticStudio.exe` trees.
2. `ole32.CoInitializeEx(None, 0x2)` (`COINIT_APARTMENTTHREADED`) on the main
   thread, accepting `S_OK (0x00000000)` or `S_FALSE (0x00000001)` and failing
   explicitly on `RPC_E_CHANGED_MODE (0x80010106)` (OpticStudio WPF/COM calls
   deadlock or fail under MTA threads).
3. `pythonnet.load("netfx")` before importing `clr`.
4. `ZOSAPI_NetHelper.ZOSAPI_Initializer.Initialize(str(installation))` with the
   explicit `--installation` path, followed by verifying that
   `GetZemaxDirectory()` canonicalizes to the exact selected installation so
   Windows registry entries never silently bind a different OpticStudio release.

## 3. Binary, UTF-16LE, and `.ZRD` artifact hygiene

- **Prefer `.zar` archives** so glass catalogs (`.agf`), coatings
  (`COATING.DAT`), and CAD geometry are self-contained inside the SHA-256 input
  snapshot. Extract `.zar` only inside `job/work/` via `LoadFile(path, False)`.
- **UTF-16LE `.zmx` and `GetTextFile()` exports**: modern OpticStudio writes
  UTF-16LE with BOM (`FF FE`) or Windows ACP text. `zemax_windows.py` decodes
  UTF-16LE/BE, UTF-8, and `GetACP()` into canonical UTF-8 LF text before
  artifact sealing.
- **Companion `.CFG` files**: opaque binary analysis settings files are never
  staged implicitly; include a `.cfg` only via explicit `--extra-input` when
  reproducing a GUI preset.
- **PNG plot limits**: `ExportImage` PNGs are verified to be `<= 2048x2048` and
  `< 4 MiB` so both the web viewer and multimodal review tools inspect them.
- **`.ZRD` ray-database guard**: Non-Sequential `.ZRD` dumps can reach several
  GiB and stall post-run SHA-256 inventorying. The worker isolates `.ZRD` files
  under `job/scratch/` outside `job/work/` unless `retain_zrd: true` is passed.

## 4. FlexNet seat serialization and graceful shutdown

- **Seat-pool locking (`lock_scope = "seat-pool"`)**: all OpticStudio versions
  on the workstation share `seat-0.lock .. seat-(N-1).lock` controlled by
  `SIMJECTURE_ZEMAX_MAX_SEATS` (default `1`). Side-by-side 2024 R2 and 2025 R1
  installations never race over a single floating seat.
- **License diagnostics**: immediately after `CreateNewApplication()`, the
  adapter inspects `IsValidLicenseForAPI` and `LicenseStatus`. Tier/expired
  errors fail fast (`ZemaxLicensePermanentError`), whereas floating LAN seat
  contention emits `stage="license_wait"` in `job/stage.json` and retries with
  bounded exponential backoff inside `license_wait_seconds`.
- **Two-stage graceful stop**: normal exit wraps `CloseApplication()` in a
  daemon watchdog (`close_seconds`, default `15 s`). On `cancel` or overall
  `timeout`, the supervisor writes `job/soft-stop` and waits `GRACE_SECONDS`
  (`10 s`) for clean seat return before invoking `TerminateJobObject()` plus a
  `2 s` post-kill cooldown prior to releasing the seat lock.
