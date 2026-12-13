"""Runtime smoke check for Quantum ESPRESSO (PW/PP binaries and version)."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

bindir = Path(os.environ.get("QE_BIN", Path(sys.executable).parent))
checks = {
    "completed": False,
    "executables_present": False,
    "version_matches": False,
    "expected_no_input_diagnostic": False,
}
report = {
    "checks": checks,
    "scope": "deployment availability, not numerical validity",
    "orterun_present": (bindir / "orterun").is_file(),
}
expected_version = "7.4"
record_path = bindir.parent / "share/build-record.json"
if record_path.is_file():
    try:
        build_record = json.loads(record_path.read_text(encoding="utf-8"))
        recorded_version = build_record.get("version")
        if (
            build_record.get("registration_mode") == "external"
            and isinstance(recorded_version, str)
            and re.fullmatch(r"7\.\d+(?:\.\d+)?", recorded_version)
        ):
            expected_version = recorded_version
    except (OSError, ValueError, TypeError):
        pass
try:
    checks["executables_present"] = all(
        (bindir / n).is_file() for n in ("pw.x", "dos.x", "bands.x", "projwfc.x")
    )
    result = subprocess.run(
        [str(bindir / "pw.x")], input="", capture_output=True, text=True, timeout=30, check=False
    )
    report["startup_stdout"] = result.stdout
    report["startup_stderr"] = result.stderr
    report["startup_returncode"] = result.returncode
    report["expected_version"] = expected_version
    text = result.stdout + result.stderr
    checks["expected_no_input_diagnostic"] = (
        result.returncode == 1
        and "Error in routine  read_namelists" in text
        and "could not find namelist &control" in text
    )
    checks["version_matches"] = (
        re.search(rf"\bPWSCF\s+v\.{re.escape(expected_version)}(?=\s|$)", result.stdout)
        is not None
    )
    checks["completed"] = True
except (OSError, subprocess.SubprocessError) as error:
    report["error"] = str(error)
Path("qe_runtime_smoke.json").write_text(json.dumps(report, indent=2) + "\n")
raise SystemExit(0 if all(checks.values()) else 1)
