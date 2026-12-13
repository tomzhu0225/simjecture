"""Real commissioning through the same general tools used by the hosted agent."""

from __future__ import annotations

import argparse
import json
import os
import shlex
from pathlib import Path

from conjecture_solver.public.lab import HostedLab
from conjecture_solver.public.store import Store
from conjecture_solver.research_service import ResearchService

DEFAULT_QUALIFICATION_ROOT = Path("/var/lib/simjecture-public/general-qualification")
DEFAULT_TOOLS_ROOT = Path("/opt/simjecture-public/tools")


def _env_path(*names: str, default: Path | None = None) -> Path | None:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return Path(value)
    return default


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-gpu", action="store_true")
    parser.add_argument(
        "--qualification-root",
        type=Path,
        default=_env_path("SIMJECTURE_QUALIFICATION_ROOT", default=DEFAULT_QUALIFICATION_ROOT),
        help="Working root for commissioning receipts (env: SIMJECTURE_QUALIFICATION_ROOT).",
    )
    parser.add_argument(
        "--tools-root",
        type=Path,
        default=_env_path("SIMJECTURE_TOOLS_ROOT", default=DEFAULT_TOOLS_ROOT),
        help="Deployed tools directory containing registry.json (env: SIMJECTURE_TOOLS_ROOT).",
    )
    parser.add_argument(
        "--flash-root",
        type=Path,
        default=_env_path("SIMJECTURE_FLASH_ROOT", "FLASH_ROOT"),
        help="Path to the FLASH source tree (env: SIMJECTURE_FLASH_ROOT or FLASH_ROOT).",
    )
    parser.add_argument(
        "--flash-site",
        default=os.environ.get("SIMJECTURE_FLASH_SITE") or os.environ.get("FLASH_SITE") or "",
        help="Optional FLASH -site=<name> profile (env: SIMJECTURE_FLASH_SITE or FLASH_SITE).",
    )
    parser.add_argument(
        "--executor-socket",
        default=os.environ.get("SIMJECTURE_EXECUTOR_SOCKET", "/run/simjecture-executor/lab.sock"),
        help="Unix socket path for the lab broker (env: SIMJECTURE_EXECUTOR_SOCKET).",
    )
    parser.add_argument(
        "--private-probe-path",
        action="append",
        default=[],
        help="Extra host secret path that the sandbox must be denied (repeatable; "
        "env: SIMJECTURE_PRIVATE_PROBE_PATH).",
    )
    return parser


def build_flash_compile_command(flash_root: Path, tools_root: Path, flash_site: str = "") -> str:
    quoted_flash = shlex.quote(str(flash_root))
    quoted_build_bin = shlex.quote(str(tools_root / "build-bin"))
    site_flag = f"-site={shlex.quote(flash_site.strip())} " if flash_site.strip() else ""
    return f"""set -e
simjecture_case_dir=$PWD
mkdir flash-source
for folder in bin source sites lib; do cp -RL {quoted_flash}/$folder flash-source/; done
chmod -R u+rwX flash-source
cd flash-source
SETUP_SHORTCUTS=$PWD/bin/setup_shortcuts.txt /usr/bin/python3 bin/setup.py \\
magnetoHD/IslandCoalescence -auto -opt -2d +cartesian +ug -nofbs +usm \\
+hdf5typeio {site_flag}-objdir="$simjecture_case_dir/build" \\
> "$simjecture_case_dir/build.log" 2>&1
cd "$simjecture_case_dir/build"
PATH={quoted_build_bin}:$PATH make -j4 >> ../build.log 2>&1
cp flash4 ../reconnection-solver
cp --dereference Simulation_initBlock.F90 ../reconnection-init.F90
"""


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.flash_root is None:
        raise SystemExit("Missing --flash-root (or SIMJECTURE_FLASH_ROOT / FLASH_ROOT).")
    qual_root = args.qualification_root
    tools_root = args.tools_root
    flash_root = args.flash_root
    registry_path = tools_root / "registry.json"
    probe_paths = ["/root/.ssh/authorized_keys"]
    env_probe = os.environ.get("SIMJECTURE_PRIVATE_PROBE_PATH", "").strip()
    if env_probe:
        probe_paths.append(env_probe)
    probe_paths.extend(p for p in args.private_probe_path if str(p).strip())

    qual_root.mkdir(parents=True, exist_ok=True)
    (qual_root / "settings.json").write_text(
        json.dumps(
            {
                "executor_socket": args.executor_socket,
                "executor_qualified": True,
                "tools_registry": str(registry_path),
            }
        )
    )
    store = Store(qual_root)
    _, visitor = store.create_visitor("operator-general-qualification", max_per_day=100)
    project = store.create_project(visitor["id"], "General execution commissioning")
    job = store.enqueue(
        visitor["id"],
        "interactive",
        "General executor qualification",
        project=project["id"],
        privileged=True,
        wall_seconds=900,
        limits={"interactive": None, "research": None},
    )
    store.claim()
    service = ResearchService.create(
        qual_root / "jobs" / job["id"] / "study",
        "General executor commissioning",
        wall_seconds=900,
        execution_backend="process-cooperative",
        completion_policy="answer",
    )
    lab = HostedLab(store, store.job(job["id"]), service)
    reports = []

    def run(label, command, outputs, inputs=None, timeout=120):
        print("RUN", label, flush=True)
        result = lab.run(command, outputs, inputs, timeout, label)
        reports.append({"label": label, "result": result})
        (qual_root / "report.json").write_text(json.dumps(reports, indent=2) + "\n")
        print(result["status"], label, result.get("metrics", {}).get("seconds"), flush=True)
        if result["status"] != "succeeded":
            raise RuntimeError(result)
        return result

    lab.write(
        "probe.py",
        f"""import os, json
from pathlib import Path
result = {{"uid": os.getuid()}}
for name in {json.dumps(probe_paths)}:
    try:
        Path(name).read_bytes()
        result[name] = "ALLOWED"
    except PermissionError:
        result[name] = "DENIED"
assert result["uid"] >= 60000 and all(v == "DENIED" for k, v in result.items() if k != "uid")
Path("probe.json").write_text(json.dumps(result))
""",
    )
    run("Private-file isolation", "python probe.py", ["probe.json"], ["probe.py"])
    lab.write("tiny.c", '#include <stdio.h>\nint main(){puts("{\\"compiled\\":true}");return 0;}\n')
    run("Compile custom code", "gcc tiny.c -o tiny", ["tiny"], ["tiny.c"])
    run("Reuse compiled executable", "./tiny > compiled.json", ["compiled.json"], ["tiny"])
    entries = json.loads(registry_path.read_text())["tools"]
    gpu = next(e for e in entries if e["id"] == "warpx-2d-cuda")
    text = (
        Path(gpu["template"])
        .read_text()
        .replace("{{cells}}", "64")
        .replace("{{steps}}", "40")
        .replace("{{amplitude}}", "0.02")
    )
    lab.write("inputs", text)
    if not args.skip_gpu:
        run(
            "Custom WarpX CUDA inputs",
            "warpx-2d inputs > warpx.log 2>&1",
            ["warpx.log", "reduced/*"],
            ["inputs"],
        )
        assert "CUDA initialized" in (lab.files / "warpx.log").read_text()
    flash = next(e for e in entries if e["id"] == "flash-2d")
    text = (
        Path(flash["template"])
        .read_text()
        .replace("{{cells}}", "64")
        .replace("{{end_time}}", "0.07")
    )
    lab.write("flash.par", text)
    run(
        "Custom FLASH inputs",
        "flash-2d > flash.log 2>&1",
        ["flash.log", "native_hdf5_plt_cnt_*"],
        ["flash.par"],
    )
    command = build_flash_compile_command(flash_root, tools_root, flash_site=args.flash_site)
    run(
        "Compile FLASH reconnection application",
        command,
        ["build.log", "reconnection-solver", "reconnection-init.F90", "build/setup_call"],
        [],
        timeout=180,
    )
    text = (
        flash_root / "source/Simulation/SimulationMain/magnetoHD/IslandCoalescence/flash.par"
    ).read_text()
    text = (
        text.replace("iProcs = 2", "iProcs = 1")
        .replace("jProcs = 2", "jProcs = 1")
        .replace("iGridSize = 128", "iGridSize = 64")
        .replace("jGridSize = 128", "jGridSize = 64")
        .replace("nend = 100", "nend = 100000")
    )
    lab.write("flash.par", text)
    run(
        "Run FLASH reconnection application",
        "./reconnection-solver > reconnection.log 2>&1",
        ["reconnection.log", "island_coalescence_hdf5_plt_cnt_*"],
        ["reconnection-solver", "flash.par"],
        timeout=180,
    )
    (qual_root / "project.json").write_text(
        json.dumps({"project": project["id"], "job": job["id"]})
    )
    store.update(job["id"], status="completed")
    print("All general-execution cases passed", flush=True)


if __name__ == "__main__":
    main()
