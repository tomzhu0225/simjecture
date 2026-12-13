"""Tests for QE v0.9.2 MPI/OpenMP, external HPC registration, init, UPF/LibXC, and physics cards."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from conjecture_solver.deployment import DeploymentManager, DeploymentProfile
from conjecture_solver.mvp_skills import MVPCapabilityConfig, MVPCapabilityInstallation

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "qe_workflow_v092", ROOT / "skills/quantum-espresso/examples/dft_workflow.py"
)
qe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(qe)


@pytest.fixture
def base_case():
    cfg = json.loads((ROOT / "demos/qe_dft_reference/case.json").read_text(encoding="utf-8-sig"))
    cfg["acceptance"] = {}
    cfg["convergence_acceptance"] = {}
    return cfg


def _consent(cfg, folder, mode="full", convergence=False, backend="standalone"):
    folder.mkdir(parents=True, exist_ok=True)
    protocol = folder / "PROTOCOL.md"
    protocol.write_text("Synthetic v0.9.2 test protocol\n", encoding="utf-8")
    plan = qe.build_plan(
        cfg, protocol.read_text(encoding="utf-8"), mode, convergence, backend=backend
    )
    plan_path, receipt = folder / "plan.json", folder / "confirmation.json"
    qe.write_new(plan_path, plan)
    qe.confirm_plan(plan_path, receipt, plan["plan_sha256"], "synthetic-qa")
    return {"protocol": protocol, "plan": plan_path, "confirmation": receipt}


def _make_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_fake_qe_bin(directory: Path, version: str = "7.3.1", *, include_orterun: bool = True):
    directory.mkdir(parents=True, exist_ok=True)
    pw_body = (
        "#!/bin/sh\n"
        f"echo '     Program PWSCF v.{version} starts on 13Dec2026'\n"
        "echo '     Error in routine  read_namelists (2):'\n"
        "echo '     could not find namelist &control'\n"
        "exit 1\n"
    )
    _make_executable(directory / "pw.x", pw_body)
    for name in ("dos.x", "bands.x", "projwfc.x"):
        _make_executable(directory / name, "#!/bin/sh\nexit 0\n")
    if include_orterun:
        _make_executable(directory / "orterun", "#!/bin/sh\nexit 0\n")
    return directory


# --- 1. Multi-core MPI & OpenMP (P1-5) ---


def test_capability_includes_orterun_identity_file():
    cfg = MVPCapabilityConfig.model_validate_json(
        (ROOT / "capabilities/quantum-espresso-7.4.json").read_text(encoding="utf-8")
    )
    assert "bin/orterun" in cfg.identity_files


@pytest.mark.parametrize(
    "field,value",
    [
        ("mpi_ranks", 0),
        ("mpi_ranks", -2),
        ("mpi_ranks", True),
        ("mpi_ranks", 1.5),
        ("mpi_ranks", 2048),
        ("omp_threads", 0),
        ("omp_threads", False),
        ("omp_threads", 512),
    ],
)
def test_mpi_omp_bounds_rejected(base_case, field, value):
    cfg = copy.deepcopy(base_case)
    cfg[field] = value
    with pytest.raises(ValueError, match=field):
        qe.validate_case(qe.resolve_case(cfg))


def test_mpi_product_exceeds_max_cpus_rejected(base_case):
    cfg = copy.deepcopy(base_case)
    cfg["mpi_ranks"] = 64
    cfg["omp_threads"] = 128
    with pytest.raises(ValueError, match="exceeds maximum"):
        qe.validate_case(qe.resolve_case(cfg))


def test_mpi_helper_routes_through_real_mpi_launch_and_enforces_slots(tmp_path, monkeypatch):
    qe_bin = tmp_path / "qe-bin"
    qe_bin.mkdir()
    capture_log = tmp_path / "orterun_capture.json"
    _make_executable(
        qe_bin / "orterun",
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        f"Path({str(capture_log)!r}).write_text(json.dumps({{\n"
        "  'argv': sys.argv[1:],\n"
        "  'OMP_NUM_THREADS': os.environ.get('OMP_NUM_THREADS'),\n"
        "  'OPENBLAS_NUM_THREADS': os.environ.get('OPENBLAS_NUM_THREADS'),\n"
        "}))\n"
        "xml = Path('out/sample.save/data-file-schema.xml')\n"
        "xml.parent.mkdir(parents=True, exist_ok=True)\n"
        f"xml.write_bytes(Path({str(ROOT / 'tests/fixtures/qe_scf_smoke.xml')!r}).read_bytes())\n"
        "print('JOB DONE.')\n",
    )
    _make_executable(qe_bin / "pw.x", "#!/bin/sh\nexit 0\n")
    mpi_helper = ROOT / "src/conjecture_solver/mpi_launch.py"
    monkeypatch.setenv("QE_BIN", str(qe_bin))
    monkeypatch.setenv("SIMJECTURE_MPI_HELPER", str(mpi_helper))
    monkeypatch.setenv("SIMJECTURE_CPU_SLOTS", "4")
    monkeypatch.setenv("SIMJECTURE_EXECUTION_BACKEND", "process-cooperative")

    receipts = []
    qe.run_command(
        "pw.x", "&CONTROL calculation='scf' /\n", tmp_path / "scf", 20, receipts,
        mpi_ranks=2, omp_threads=2,
    )
    assert receipts[0]["mpi_ranks"] == 2 and receipts[0]["omp_threads"] == 2
    assert receipts[0]["command"][1] == str(mpi_helper)
    assert "--launcher" in receipts[0]["command"]
    assert str(qe_bin / "orterun") in receipts[0]["command"]
    observed = json.loads(capture_log.read_text(encoding="utf-8"))
    assert "--nooversubscribe" in observed["argv"]
    assert observed["argv"][observed["argv"].index("--host") + 1] == "localhost:4"
    assert observed["argv"][observed["argv"].index("-n") + 1] == "2"
    assert observed["OMP_NUM_THREADS"] == "2"
    assert observed["OPENBLAS_NUM_THREADS"] == "2"

    # Over-requesting beyond SIMJECTURE_CPU_SLOTS must fail before launch.
    monkeypatch.setenv("SIMJECTURE_CPU_SLOTS", "2")
    with pytest.raises(ValueError, match="Reserve resources"):
        qe.run_command(
            "pw.x", "&CONTROL calculation='scf' /\n", tmp_path / "scf2", 20, [],
            mpi_ranks=2, omp_threads=2,
        )

    # Inside Simjecture without SIMJECTURE_MPI_HELPER must fail rather than bypass helper.
    monkeypatch.setenv("SIMJECTURE_CPU_SLOTS", "4")
    monkeypatch.delenv("SIMJECTURE_MPI_HELPER")
    with pytest.raises(RuntimeError, match="SIMJECTURE_MPI_HELPER"):
        qe.run_command(
            "pw.x", "&CONTROL calculation='scf' /\n", tmp_path / "scf3", 20, [],
            mpi_ranks=2, omp_threads=1,
        )


def test_standalone_multirank_uses_orterun_or_mpirun_and_rejects_missing(tmp_path, monkeypatch):
    qe_bin = tmp_path / "standalone-bin"
    qe_bin.mkdir()
    _make_executable(qe_bin / "pw.x", "#!/bin/sh\nexit 0\n")
    _make_executable(qe_bin / "mpirun", "#!/bin/sh\nexit 0\n")
    monkeypatch.setenv("QE_BIN", str(qe_bin))
    monkeypatch.delenv("SIMJECTURE_MPI_HELPER", raising=False)
    monkeypatch.delenv("SIMJECTURE_CPU_SLOTS", raising=False)
    monkeypatch.delenv("SIMJECTURE_EXECUTION_BACKEND", raising=False)
    cmd = qe._build_solver_command(qe_bin / "pw.x", "pw.in", qe_bin, mpi_ranks=3, omp_threads=2)
    assert cmd == [str(qe_bin / "mpirun"), "-np", "3", str(qe_bin / "pw.x"), "-in", "pw.in"]

    (qe_bin / "mpirun").unlink()
    monkeypatch.setattr(qe.shutil, "which", lambda _name: None)
    with pytest.raises(RuntimeError, match="orterun or mpirun"):
        qe._build_solver_command(qe_bin / "pw.x", "pw.in", qe_bin, mpi_ranks=2, omp_threads=1)


def test_launcher_propagates_mpi_omp_assigned_cpus_and_rejects_mismatch(
    base_case, tmp_path, monkeypatch
):
    spec = importlib.util.spec_from_file_location(
        "qe_launcher_mpi", ROOT / "scripts/run_qe_in_simjecture.py"
    )
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    pseudo = tmp_path / "pseudo"
    pseudo.mkdir()
    for s in base_case["species"]:
        payload = b"synthetic PP"
        (pseudo / s["pseudo"]).write_bytes(payload)
        s["sha256"] = hashlib.sha256(payload).hexdigest()
    base_case["mpi_ranks"] = 4
    base_case["omp_threads"] = 2
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(base_case), encoding="utf-8")
    cfg = qe.load_case(case_path, mode="scf-only")
    files = _consent(cfg, tmp_path / "consent", mode="scf-only", backend="simjecture")
    captured = {}

    class Registry:
        def __contains__(self, name):
            return name == "quantum-espresso-7.4"

        def get(self, name):
            return SimpleNamespace(runtime_root=tmp_path / "rt")

        def descriptors(self):
            return [{"name": "quantum-espresso-7.4"}]

    class Sandbox:
        def __init__(self, workspace, config, registry):
            captured["sandbox"] = self
            captured["workspace"] = workspace

        def run_capability(self, name, argv, **kwargs):
            captured["assigned_cpus"] = getattr(self, "assigned_cpus", None)
            res_dir = captured["workspace"] / "result"
            res_dir.mkdir()
            plan_sha = json.loads((captured["workspace"] / "plan.json").read_text())["plan_sha256"]
            (res_dir / "summary.json").write_text(
                json.dumps({"status": "passed", "approved_plan_sha256": plan_sha})
            )
            return SimpleNamespace(returncode=0, model_dump_json=lambda **k: "{}")

    monkeypatch.setattr(
        launcher.MVPCapabilityRegistry, "discover", classmethod(lambda cls, *a, **k: Registry())
    )
    monkeypatch.setattr(launcher, "BubblewrapSandbox", Sandbox)
    base_argv = [
        "launcher", "--project", str(ROOT), "--case", str(case_path),
        "--protocol", str(files["protocol"]), "--plan", str(files["plan"]),
        "--confirmation", str(files["confirmation"]), "--pseudo-dir", str(pseudo),
    ]
    # Mismatched CLI --mpi-ranks rejected before launch.
    monkeypatch.setattr(
        sys, "argv", [*base_argv, "--output", str(tmp_path / "bad"), "--mpi-ranks", "2"]
    )
    with pytest.raises(SystemExit) as err:
        launcher.main()
    assert err.value.code == 2 and not (tmp_path / "bad").exists()

    out = tmp_path / "ok"
    monkeypatch.setattr(
        sys, "argv", [*base_argv, "--output", str(out), "--mpi-ranks", "4", "--omp-threads", "2"]
    )
    assert launcher.main() == 0
    assert captured["assigned_cpus"] == 8
    disc = json.loads((out / "discovery.json").read_text(encoding="utf-8"))
    assert disc["resource_limits"]["mpi_ranks"] == 4
    assert disc["resource_limits"]["omp_threads"] == 2
    assert disc["resource_limits"]["cpus"] == 8
    assert disc["resources"] == {"cpus": 8}


# --- 2. External / HPC QE Registration (P0-3) ---


def test_deployment_manager_supports_external_qe_source_prefix_and_bin_and_rejects_bad(
    tmp_path, monkeypatch
):
    from conjecture_solver.deployment import DeploymentCheck, DeploymentCheckStatus

    root = tmp_path / "proj"
    (root / "capabilities").mkdir(parents=True)
    (root / "environments").mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='test'\n", encoding="utf-8")
    (root / "capabilities/quantum-espresso-7.4.json").write_bytes(
        (ROOT / "capabilities/quantum-espresso-7.4.json").read_bytes()
    )
    _make_executable(root / "skills/quantum-espresso/scripts/bootstrap.sh", "#!/bin/sh\nexit 0\n")
    manager = DeploymentManager(root)
    monkeypatch.setattr(
        DeploymentManager,
        "_core_checks",
        lambda _self, *, probe: [
            DeploymentCheck(name="core.ok", status=DeploymentCheckStatus.PASS, detail=str(probe))
        ],
    )
    ext_prefix = tmp_path / "spack-qe-7.3"
    _make_fake_qe_bin(ext_prefix / "bin", version="7.3.1")
    for supplied in (ext_prefix, ext_prefix / "bin"):
        report = manager.install(DeploymentProfile.QUANTUM_ESPRESSO, source=supplied, dry_run=True)
        assert report.planned is True
        assert "--source" in report.command
        assert str(supplied.resolve()) in report.command

    bad_dir = tmp_path / "incomplete-qe"
    bad_dir.mkdir()
    _make_executable(bad_dir / "pw.x", "#!/bin/sh\nexit 1\n")
    bad_report = manager.install(DeploymentProfile.QUANTUM_ESPRESSO, source=bad_dir, dry_run=True)
    assert bad_report.planned is False and bad_report.ready is False
    src_check = next(c for c in bad_report.checks if c.name == "install.quantum-espresso.source")
    assert "dos.x" in src_check.detail and "bands.x" in src_check.detail


def test_external_qe_registration_dereferences_symlinks_verifies_version_and_passes_capability(
    tmp_path, monkeypatch
):
    real_bin = _make_fake_qe_bin(tmp_path / "real-spack-bin", version="7.3.1")
    symlink_bin = tmp_path / "module-bin"
    symlink_bin.mkdir()
    for name in ("pw.x", "dos.x", "bands.x", "projwfc.x", "orterun"):
        (symlink_bin / name).symlink_to(real_bin / name)

    runtime_dir = tmp_path / ".runtime"
    prefix = runtime_dir / "quantum-espresso-7.4"
    res = subprocess.run(
        [
            sys.executable,
            str(ROOT / "skills/quantum-espresso/scripts/finalize_runtime.py"),
            "--external-qe",
            str(symlink_bin),
            str(prefix),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    record = json.loads((prefix / "share/build-record.json").read_text(encoding="utf-8"))
    assert record["registration_mode"] == "external"
    assert record["version"] == "7.3.1"
    assert record["mpi_launcher"] == "external-orterun"
    for name in ("pw.x", "dos.x", "bands.x", "projwfc.x", "orterun"):
        assert (prefix / "bin" / name).is_file()
        assert not (prefix / "bin" / name).is_symlink()

    # Must satisfy MVPCapabilityInstallation.read() with zero symlink/identity errors!
    cap_dir = tmp_path / "capabilities"
    cap_dir.mkdir()
    cap_path = cap_dir / "quantum-espresso-7.4.json"
    cap_path.write_bytes((ROOT / "capabilities/quantum-espresso-7.4.json").read_bytes())
    installed = MVPCapabilityInstallation.read(cap_path)
    installed.assert_runtime_identity()

    # runtime_smoke.py must accept the recorded 7.3.1 external version cleanly.
    smoke_cwd = tmp_path / "smoke-work"
    smoke_cwd.mkdir()
    monkeypatch.chdir(smoke_cwd)
    monkeypatch.setenv("QE_BIN", str(prefix / "bin"))
    with pytest.raises(SystemExit) as smoke_exit:
        runpy.run_path(str(ROOT / "skills/quantum-espresso/examples/runtime_smoke.py"))
    assert smoke_exit.value.code == 0
    smoke_report = json.loads((smoke_cwd / "qe_runtime_smoke.json").read_text(encoding="utf-8"))
    assert smoke_report["expected_version"] == "7.3.1"
    assert smoke_report["orterun_present"] is True

    # Reject QE 6.8 before creating prefix.
    bad_ver = _make_fake_qe_bin(tmp_path / "qe-6.8-bin", version="6.8")
    bad_prefix = runtime_dir / "bad-ver-prefix"
    bad_res = subprocess.run(
        [
            sys.executable,
            str(ROOT / "skills/quantum-espresso/scripts/finalize_runtime.py"),
            "--external-qe",
            str(bad_ver),
            str(bad_prefix),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert bad_res.returncode != 0
    assert not bad_prefix.exists()

    # Refuse to overwrite an unmanaged existing prefix.
    unmanaged = runtime_dir / "unmanaged-qe"
    unmanaged.mkdir(parents=True)
    (unmanaged / "user_data.txt").write_text("precious", encoding="utf-8")
    unm_res = subprocess.run(
        [
            sys.executable,
            str(ROOT / "skills/quantum-espresso/scripts/finalize_runtime.py"),
            "--external-qe",
            str(real_bin),
            str(unmanaged),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert unm_res.returncode != 0
    assert "unmanaged" in (unm_res.stdout + unm_res.stderr).lower()
    assert (unmanaged / "user_data.txt").read_text(encoding="utf-8") == "precious"


def test_bootstrap_external_qe_skips_micromamba_download(tmp_path):
    project = tmp_path / "proj"
    scripts = project / "skills/quantum-espresso/scripts"
    scripts.mkdir(parents=True)
    for name in ("bootstrap.sh", "prerequisites.sh", "finalize_runtime.py"):
        shutil.copyfile(ROOT / "skills/quantum-espresso/scripts" / name, scripts / name)
    (project / "scripts").mkdir()
    # Poison runtime_environment.sh to fail if bootstrap.sh tries to run conda/micromamba!
    (project / "scripts/runtime_environment.sh").write_text(
        "echo 'MUST NOT RUN CONDA' >&2; exit 99\n", encoding="utf-8"
    )
    ext_bin = _make_fake_qe_bin(tmp_path / "hpc-qe/bin", version="7.4")
    prefix = tmp_path / "rt/quantum-espresso-7.4"
    env = os.environ.copy() | {"SIMJECTURE_BOOTSTRAP_PYTHON": sys.executable}
    res = subprocess.run(
        [
            "/bin/bash", str(scripts / "bootstrap.sh"), "--prefix", str(prefix),
            "--project-root", str(project), "--external-qe", str(ext_bin.parent),
        ],
        env=env, capture_output=True, text=True, timeout=20, check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "MUST NOT RUN CONDA" not in res.stderr
    assert (prefix / "share/build-record.json").is_file()


# --- 3. Structure Import (`init`), SSSP Table, UPF z_valence & LibXC (P1-7) ---


def test_parse_cif_triclinic_uncertainties_oxidation_and_symops():
    # Triclinic cell with uncertainties, oxidation state, comments, semicolon block.
    triclinic = """
data_feo_triclinic
_audit_creation_method
;
Synthetic triclinic test CIF
with multi-line semicolon block
;
_cell_length_a   4.1234(5) # angstrom
_cell_length_b   4.5678(9)
_cell_length_c   5.1111(3)
_cell_angle_alpha 78.5(1)
_cell_angle_beta  83.2(2)
_cell_angle_gamma 69.4(1)
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Fe1 Fe2+ 0.0000(0) 0.0000 0.0000 1.0
O1  O2-  0.5000(4) 0.5000 0.5000 1.0
"""
    res = qe.parse_cif(triclinic)
    cell = np.asarray(res["cell_angstrom"])
    assert np.linalg.det(cell) > 0
    lengths = np.linalg.norm(cell, axis=1)
    np.testing.assert_allclose(lengths, [4.1234, 4.5678, 5.1111], rtol=1e-6)
    alpha = np.degrees(np.arccos(np.dot(cell[1], cell[2]) / (lengths[1] * lengths[2])))
    beta = np.degrees(np.arccos(np.dot(cell[0], cell[2]) / (lengths[0] * lengths[2])))
    gamma = np.degrees(np.arccos(np.dot(cell[0], cell[1]) / (lengths[0] * lengths[1])))
    np.testing.assert_allclose([alpha, beta, gamma], [78.5, 83.2, 69.4], atol=1e-6)
    assert [a["species"] for a in res["atoms"]] == ["Fe", "O"]

    # Symmetrized FCC Cu CIF: 1 asymmetric atom expanded to 4 conventional atoms.
    fcc_cif = """
data_cu_fcc
_cell_length_a 3.6
_cell_length_b 3.6
_cell_length_c 3.6
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
loop_
_space_group_symop_operation_xyz
'x, y, z'
'x, y+1/2, z+1/2'
'x+1/2, y, z+1/2'
'x+1/2, y+1/2, z'
'-x, -y, -z'
loop_
_atom_site_label
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
Cu1 0.0 0.0 0.0
"""
    fcc = qe.parse_cif(fcc_cif)
    assert len(fcc["atoms"]) == 4
    assert all(a["species"] == "Cu" for a in fcc["atoms"])


@pytest.mark.parametrize(
    "bad_cif,pattern",
    [
        ("data_x\n_cell_length_a 5\n", "missing required cell"),
        (
            "data_x\n_cell_length_a 5\n_cell_length_b 5\n_cell_length_c 5\n"
            "_cell_angle_alpha 130\n_cell_angle_beta 130\n_cell_angle_gamma 130\n",
            "Invalid cell angles",
        ),
        (
            "data_x\n_cell_length_a 5\n_cell_length_b 5\n_cell_length_c 5\n"
            "_cell_angle_alpha 90\n_cell_angle_beta 90\n_cell_angle_gamma 90\n"
            "loop_\n_atom_site_label\n_atom_site_fract_x\n_atom_site_fract_y\n"
            "_atom_site_fract_z\n_atom_site_occupancy\nSi1 0 0 0 0.5\n",
            "Partial occupancy",
        ),
        (
            "data_x\n_cell_length_a 5\n_cell_length_b 5\n_cell_length_c 5\n"
            "_cell_angle_alpha 90\n_cell_angle_beta 90\n_cell_angle_gamma 90\n"
            "loop_\n_space_group_symop_operation_xyz\n'__import__(\"os\"), y, z'\n"
            "loop_\n_atom_site_label\n_atom_site_fract_x\n_atom_site_fract_y\n_atom_site_fract_z\n"
            "Si1 0 0 0\n",
            "could not convert|Invalid",
        ),
    ],
)
def test_parse_cif_adversarial_rejection(bad_cif, pattern):
    with pytest.raises(ValueError, match=pattern):
        qe.parse_cif(bad_cif)


def test_parse_poscar_left_handed_negative_volume_selective_dynamics_and_xyz(tmp_path):
    # Left-handed POSCAR with negative volume scale (-40.0 A^3) and Selective dynamics.
    poscar = """Left-handed diamond Si
-40.0
2.735 0.000 2.735
0.000 2.735 2.735
2.735 2.735 0.000
Si
2
Selective dynamics
Direct
0.00 0.00 0.00 T T T
0.25 0.25 0.25 F F F
"""
    raw_cell = np.array([[2.735, 0.0, 2.735], [0.0, 2.735, 2.735], [2.735, 2.735, 0.0]])
    assert np.linalg.det(raw_cell) < 0
    scale = (40.0 / abs(np.linalg.det(raw_cell))) ** (1.0 / 3.0)
    orig_cart = np.array([0.25, 0.25, 0.25]) @ (raw_cell * scale)

    parsed = qe.parse_poscar(poscar)
    cell = np.asarray(parsed["cell_angstrom"])
    assert parsed["right_handed_flipped"] is True
    assert np.linalg.det(cell) == pytest.approx(40.0, rel=1e-9)
    new_cart = np.array(parsed["atoms"][1]["fractional"]) @ cell
    np.testing.assert_allclose(new_cart, orig_cart, atol=1e-12)

    # Extended XYZ (left-handed slab with vacuum along z >= 15 A) and plain XYZ with --cell.
    extxyz = (
        '2\nLattice="0 3.0 0 3.0 0 0 0 0 18.0" Properties=species:S:1:pos:R:3\n'
        "C 0.0 0.0 9.0\nC 1.5 1.5 9.0\n"
    )
    xyz_res = qe.parse_xyz(extxyz)
    assert xyz_res["right_handed_flipped"] is True
    assert np.linalg.det(xyz_res["cell_angstrom"]) == pytest.approx(162.0)
    assert xyz_res["atoms"][1]["fractional"][2] == pytest.approx(0.5)

    plain_xyz = "1\nplain atom\nSi 0.0 0.0 0.0\n"
    with pytest.raises(ValueError, match="Lattice"):
        qe.parse_xyz(plain_xyz)
    plain_ok = qe.parse_xyz(plain_xyz, cell_override=qe._parse_cell_arg("5.43,5.43,5.43"))
    assert np.linalg.det(plain_ok["cell_angstrom"]) == pytest.approx(5.43**3)


def test_cli_init_emits_valid_case_and_protocol_with_sssp_and_local_upf(tmp_path, monkeypatch):
    poscar_path = tmp_path / "POSCAR"
    poscar_path.write_text(
        "SiO2 test slab\n1.0\n4.9 0 0\n0 4.9 0\n0 0 18.0\nSi O\n1 2\nDirect\n"
        "0.0 0.0 0.5\n0.25 0.25 0.5\n0.75 0.75 0.5\n",
        encoding="utf-8",
    )
    pseudo_dir = tmp_path / "upfs"
    pseudo_dir.mkdir()
    o_upf = (
        b'<UPF version="2.0.1">\n'
        b'<PP_HEADER element="O" pseudo_type="US" z_valence="6.000000000000000E+000" />\n'
        b"</UPF>\n"
    )
    (pseudo_dir / "o_pbe_v1.2.uspp.F.UPF").write_bytes(o_upf)

    out_dir = tmp_path / "initialized"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "dft_workflow.py", "init", "--structure", str(poscar_path),
            "--output", str(out_dir), "--pseudo-dir", str(pseudo_dir),
            "--relax-mode", "relax",
        ],
    )
    qe.main()
    case_path = out_dir / "case.json"
    proto_path = out_dir / "PROTOCOL.md"
    assert case_path.is_file() and proto_path.is_file()
    cfg = qe.load_case(case_path)
    assert cfg["ecutwfc_ry"] == 75 and cfg["ecutrho_ry"] == 600
    assert cfg["scf_k"][2] == 1 and cfg["dos_k"][2] == 1  # Vacuum axis z >= 15 A
    assert cfg["relax_mode"] == "relax"
    by_sp = {s["label"]: s for s in cfg["species"]}
    assert by_sp["Si"]["sha256"] == qe.PSEUDO_LIBRARY["Si"]["sha256"]
    assert by_sp["O"]["sha256"] == hashlib.sha256(o_upf).hexdigest()
    plan = qe.build_plan(cfg, qe.read_protocol(proto_path))
    assert plan["schema_version"] == "qe-plan-1"

    # Refuses overwrite without --force.
    with pytest.raises(FileExistsError):
        qe.init_case_from_structure(poscar_path, case_path, proto_path)


def test_verify_pseudos_upf_z_valence_nbnd_and_tot_charge_checks(base_case, tmp_path):
    pseudo_dir = tmp_path / "pseudo"
    pseudo_dir.mkdir()
    # UPF v2 XML with 4 valence electrons per Si -> 8 total electrons (min_occ = 4).
    upf_v2 = (
        b'<UPF version="2.0.1">\n'
        b'<PP_HEADER\n  element="Si"\n  pseudo_type="US"\n'
        b'  z_valence="4.000000000000000D+00"\n/>\n</UPF>\n'
    )
    p = pseudo_dir / base_case["species"][0]["pseudo"]
    p.write_bytes(upf_v2)
    base_case["species"][0]["sha256"] = hashlib.sha256(upf_v2).hexdigest()

    # Valid nbnd=12 passes and returns parsed z_valence.
    meta = qe.verify_pseudos(qe.resolve_case(base_case), pseudo_dir)
    assert meta["Si"]["z_valence"] == pytest.approx(4.0)

    # Under-allocated nbnd=3 < 8/2 = 4 must fail with actionable message.
    too_few = copy.deepcopy(base_case)
    too_few["nbnd"] = 3
    with pytest.raises(ValueError, match=r"Insufficient nbnd=3.*8.*4"):
        qe.verify_pseudos(qe.resolve_case(too_few), pseudo_dir)

    # Smeared occupations with nbnd == n_elec/2 (no empty bands) must fail.
    smeared = copy.deepcopy(base_case)
    smeared.update(occupations="smearing", smearing="mv", degauss_ry=0.02, nbnd=4)
    with pytest.raises(ValueError, match=r"Insufficient nbnd=4.*smearing"):
        qe.verify_pseudos(qe.resolve_case(smeared), pseudo_dir)

    # Under-allocated scf_nbnd must fail too.
    bad_scf_nbnd = copy.deepcopy(base_case)
    bad_scf_nbnd["scf_nbnd"] = 2
    with pytest.raises(ValueError, match="Insufficient scf_nbnd=2"):
        qe.verify_pseudos(qe.resolve_case(bad_scf_nbnd), pseudo_dir)

    # UPF v1 legacy header format also parsed cleanly; tot_charge >= n_elec rejected.
    upf_v1 = b"<PP_HEADER>\n  4.000000  Z valence\n</PP_HEADER>\n"
    p.write_bytes(upf_v1)
    base_case["species"][0]["sha256"] = hashlib.sha256(upf_v1).hexdigest()
    assert qe.verify_pseudos(qe.resolve_case(base_case), pseudo_dir)["Si"]["z_valence"] == 4.0
    charged = copy.deepcopy(base_case)
    charged["tot_charge"] = 9.0
    with pytest.raises(ValueError, match="Non-positive total valence electron"):
        qe.verify_pseudos(qe.resolve_case(charged), pseudo_dir)


@pytest.mark.parametrize("func", ["SCAN", "r2SCAN", "M06L", "TPSS", "XC-GGA_X_PBE+GGA_C_PBE"])
def test_libxc_functional_rejected_unless_build_reports_libxc(
    base_case, tmp_path, monkeypatch, func
):
    monkeypatch.delenv("SIMJECTURE_QE_LIBXC", raising=False)
    monkeypatch.delenv("QE_BIN", raising=False)
    cfg = copy.deepcopy(base_case)
    cfg["functional"] = func
    with pytest.raises(ValueError, match="requires LibXC"):
        qe.validate_case(qe.resolve_case(cfg))

    # Build record declaring libxc=True permits the functional cleanly.
    rt = tmp_path / "ext-qe"
    (rt / "bin").mkdir(parents=True)
    (rt / "share").mkdir(parents=True)
    (rt / "share/build-record.json").write_text(json.dumps({"libxc": True}), encoding="utf-8")
    monkeypatch.setenv("QE_BIN", str(rt / "bin"))
    assert qe.validate_case(qe.resolve_case(cfg))["functional"] == func


# --- 4. Essential DFT Physics Controls & Flexible Workflow Modes (P1-4, P1-9) ---


def test_optional_pw_input_physics_cards_and_plan_provenance(base_case):
    cfg = copy.deepcopy(base_case)
    cfg.update(
        k_shift=[1, 1, 0],
        nstep=80,
        cell_factor=2.5,
        diagonalization="cg",
        mixing_mode="local-TF",
        vdw_corr="dft-d3",
        assume_isolated="2D",
        cell_dofree="2Dxy",
        disk_io="low",
        hubbard={
            "projection": "ortho-atomic",
            "terms": [
                {"kind": "U", "species": "Si", "manifold": "3p", "value_ev": 2.5},
                {
                    "kind": "V",
                    "species": "Si",
                    "manifold": "3p",
                    "species2": "Si",
                    "manifold2": "3s",
                    "site1": 1,
                    "site2": 2,
                    "value_ev": 0.4,
                },
            ],
        },
    )
    resolved = qe.validate_case(qe.resolve_case(cfg))
    vc_in = qe.pw_input(
        resolved, "vc-relax", resolved["cell_angstrom"], resolved["atoms"], [6, 6, 1]
    )
    assert "nstep=80," in vc_in
    assert "disk_io='low'," in vc_in
    assert "vdw_corr='dft-d3'," in vc_in
    assert "assume_isolated='2D'," in vc_in
    assert "diagonalization='cg'," in vc_in
    assert "mixing_mode='local-TF'," in vc_in
    assert "cell_factor=2.5," in vc_in
    assert "6 6 1 1 1 0" in vc_in
    assert "HUBBARD (ortho-atomic)\nU Si-3p 2.5\nV Si-3p Si-3s 1 2 0.4\n" in vc_in

    plan = qe.build_plan(resolved, "Physics cards provenance protocol")
    pc = plan["qe_defaults"]["physics_controls"]
    assert pc["vdw_corr"] == "dft-d3"
    assert pc["assume_isolated"] == "2D"
    assert pc["diagonalization"] == "cg"
    assert pc["mixing_mode"] == "local-TF"
    assert pc["disk_io"] == "low"
    assert pc["k_shift"] == [1, 1, 0]
    assert pc["nstep"] == 80
    assert pc["cell_factor"] == 2.5
    assert pc["hubbard"]["projection"] == "ortho-atomic"

    # Changing a physics card must change the canonical plan SHA-256!
    cfg2 = copy.deepcopy(cfg)
    cfg2["vdw_corr"] = "ts"
    plan2 = qe.build_plan(cfg2, "Physics cards provenance protocol")
    assert plan2["plan_sha256"] != plan["plan_sha256"]

    # gamma_only emits K_POINTS gamma on SCF but keeps crystal_b on bands; rvv10 maps input_dft.
    gamma_cfg = copy.deepcopy(base_case)
    gamma_cfg.update(
        gamma_only=True, dos_occupations="fixed", dos_degauss_ry=0.02, vdw_corr="rvv10"
    )
    g_resolved = qe.validate_case(qe.resolve_case(gamma_cfg))
    g_scf = qe.pw_input(
        g_resolved, "scf", g_resolved["cell_angstrom"], g_resolved["atoms"], [1, 1, 1]
    )
    g_bands = qe.pw_input(g_resolved, "bands", g_resolved["cell_angstrom"], g_resolved["atoms"])
    assert "K_POINTS gamma\n" in g_scf and "input_dft='rvv10'" in g_scf and "vdw_corr=" not in g_scf
    assert "K_POINTS crystal_b\n" in g_bands


@pytest.mark.parametrize(
    "updates,mode,pattern",
    [
        ({"relax_mode": "invalid"}, "full", "relax_mode"),
        ({"k_shift": [1, 2, 0]}, "full", "k_shift"),
        ({"k_shift": [True, 0, 0]}, "full", "k_shift"),
        ({"gamma_only": True, "k_shift": [1, 0, 0]}, "scf-only", "conflicts"),
        ({"gamma_only": True}, "full", "tetrahedra"),
        ({"nstep": 0}, "full", "nstep"),
        ({"cell_factor": 1.0}, "full", "cell_factor"),
        ({"diagonalization": "unknown"}, "full", "diagonalization"),
        ({"mixing_mode": "bad"}, "full", "mixing_mode"),
        ({"vdw_corr": "dft-d9"}, "full", "vdw_corr"),
        ({"functional": "LDA", "vdw_corr": "rvv10"}, "full", "rVV10"),
        ({"assume_isolated": "2D", "cell_dofree": "all", "relax_mode": "vc-relax"}, "full", "2Dxy"),
        ({"disk_io": "none"}, "full", "disk_io='none'"),
        ({"hubbard": {"projection": "ortho-atomic", "terms": []}}, "full", "nonempty"),
        (
            {
                "hubbard": {
                    "terms": [{"kind": "U", "species": "Fe", "manifold": "3d", "value_ev": 4.0}]
                }
            },
            "full",
            "not configured",
        ),
        (
            {
                "hubbard": {
                    "terms": [{"kind": "U", "species": "Si", "manifold": "9z", "value_ev": 1.0}]
                }
            },
            "full",
            "manifold",
        ),
        (
            {
                "hubbard": {
                    "terms": [{"kind": "U", "species": "Si", "manifold": "3p", "value_ev": -1.0}]
                }
            },
            "full",
            "non-negative",
        ),
    ],
)
def test_invalid_physics_controls_rejected(base_case, updates, mode, pattern):
    cfg = copy.deepcopy(base_case)
    cfg.update(updates)
    with pytest.raises(ValueError, match=pattern):
        qe.build_plan(cfg, "Validation protocol", mode=mode)


@pytest.mark.parametrize("relax_mode", ["relax", "none"])
def test_full_workflow_relax_modes_and_reference_qualification(
    base_case, tmp_path, monkeypatch, relax_mode
):
    cfg = copy.deepcopy(base_case)
    cfg["relax_mode"] = relax_mode
    cfg["pdos"] = False
    cfg["nbnd"] = 3
    cfg["path"] = [
        {"label": "G", "k": [0.0, 0.0, 0.0], "points": 1},
        {"label": "X", "k": [0.5, 0.0, 0.0], "points": 0},
    ]
    pseudo = tmp_path / "pseudo"
    pseudo.mkdir()
    for sp in cfg["species"]:
        blob = b"synthetic"
        (pseudo / sp["pseudo"]).write_bytes(blob)
        sp["sha256"] = hashlib.sha256(blob).hexdigest()

    plan = qe.build_plan(cfg, "Relax mode protocol", mode="full", backend="standalone")
    assert ("relax" in plan["steps"]) == (relax_mode != "none")
    assert ("relax/pw.out" in plan["expected_products"]) == (relax_mode != "none")
    assert "cell_dofree" in plan["inactive_parameters"]

    # Build a synthetic 2-kpoint 3-band scalar XML fixture matching cell_angstrom.
    xml_template = tmp_path / "pw_tpl.xml"
    tree = ET.parse(ROOT / "tests/fixtures/qe_scf_smoke.xml")
    out_node = tree.getroot().find("output")
    struct = out_node.find("atomic_structure")
    for idx in range(3):
        struct.find(f"cell/a{idx + 1}").text = " ".join(
            map(str, np.asarray(cfg["cell_angstrom"][idx]) / qe.BOHR_ANGSTROM)
        )
    for node, atom in zip(struct.findall("atomic_positions/atom"), cfg["atoms"], strict=True):
        cart = np.asarray(atom["fractional"]) @ np.asarray(cfg["cell_angstrom"]) / qe.BOHR_ANGSTROM
        node.text = " ".join(map(str, cart))
    bs = out_node.find("band_structure")
    bs.clear()
    ET.SubElement(bs, "lsda").text = "false"
    ET.SubElement(bs, "noncolin").text = "false"
    ET.SubElement(bs, "spinorbit").text = "false"
    ET.SubElement(bs, "nelec").text = "2.0"
    ET.SubElement(bs, "fermi_energy").text = "0.0"
    ET.SubElement(bs, "occupations_kind").text = "fixed"
    ET.SubElement(bs, "nbnd").text = "3"
    for ik, kvec in enumerate(([0.0, 0.0, 0.0], [0.5, 0.0, 0.0])):
        ks = ET.SubElement(bs, "ks_energies")
        ET.SubElement(ks, "k_point", weight="0.5").text = " ".join(map(str, kvec))
        ET.SubElement(ks, "eigenvalues").text = " ".join(
            map(str, np.array([-1.0 + 0.1 * ik, 1.0, 2.0]) / qe.HARTREE_EV)
        )
        ET.SubElement(ks, "occupations").text = "1.0 0.0 0.0"
    tree.write(xml_template, encoding="utf-8")

    pw_calcs = []

    def fake_cmd(binary, text, directory, timeout, receipts, label=None):
        directory.mkdir(parents=True, exist_ok=True)
        stem = label or binary.replace(".x", "")
        (directory / f"{stem}.in").write_text(text, encoding="utf-8")
        (directory / f"{stem}.out").write_text(
            "End of BFGS Geometry Optimization\nJOB DONE.\n", encoding="utf-8"
        )
        receipts.append({"binary": binary, "stage": directory.name})
        if binary == "pw.x":
            calc = re.search(r"calculation='([^']+)'", text).group(1)
            pw_calcs.append(calc)
            if calc == "relax":
                assert "&CELL" not in text
            t = ET.parse(xml_template)
            t.getroot().find("input/control_variables/calculation").text = calc
            if calc == "relax":
                opt = ET.SubElement(t.getroot().find("output/convergence_info"), "opt_conv")
                ET.SubElement(opt, "convergence_achieved").text = "true"
            dst = qe.xml_at(directory)
            dst.parent.mkdir(parents=True, exist_ok=True)
            t.write(dst, encoding="utf-8")
        elif binary == "dos.x":
            np.savetxt(directory / "dos.dat", [[-1.0, 0.2, 0.0], [1.0, 0.3, 1.0]])
        elif binary == "bands.x":
            lines = [
                " &plot nbnd= 3, nks= 2 /",
                "0.0 0.0 0.0", "-1.000 1.000 2.000",
                "0.5 0.0 0.0", "-0.900 1.000 2.000",
            ]
            (directory / "bands.dat").write_text("\n".join(lines) + "\n", encoding="utf-8")
        else:
            root_el = ET.Element("PROJECTIONS")
            ET.SubElement(
                root_el, "HEADER", **{
                    "NUMBER_OF_K-POINTS": "2", "NUMBER_OF_BANDS": "3",
                    "NUMBER_OF_SPIN_COMPONENTS": "1", "NUMBER_OF_ATOMIC_WFC": "1",
                },
            )
            est = ET.SubElement(root_el, "EIGENSTATES")
            for ik, kvec in enumerate(([0.0, 0.0, 0.0], [0.5, 0.0, 0.0])):
                ET.SubElement(est, "K-POINT").text = " ".join(map(str, kvec))
                ev = np.array([-1.0 + 0.1 * ik, 1.0, 2.0]) * 2.0 / qe.HARTREE_EV
                ET.SubElement(est, "E").text = " ".join(map(str, ev))
                pr = ET.SubElement(est, "PROJS")
                ET.SubElement(
                    pr, "ATOMIC_WFC", index="1", spin="1"
                ).text = "0.5 0.0 0.5 0.0 0.5 0.0"
            p_xml = directory / "out/sample.save/atomic_proj.xml"
            p_xml.parent.mkdir(parents=True, exist_ok=True)
            ET.ElementTree(root_el).write(p_xml, encoding="utf-8")

    monkeypatch.setattr(qe, "run_command", fake_cmd)
    files = _consent(cfg, tmp_path / "consent", mode="full", backend="standalone")
    out = tmp_path / "run"
    summary = qe.run(cfg, pseudo, out, **files)
    assert summary["status"] == "passed"
    assert summary["relax_mode"] == relax_mode
    expected_calcs = (
        ["relax", "scf", "nscf", "bands"] if relax_mode == "relax" else ["scf", "nscf", "bands"]
    )
    assert pw_calcs == expected_calcs
    assert (out / "relax").exists() == (relax_mode == "relax")
    qual = qe.reference_qualification(out)
    assert qual["status"] == "qualified", qual


# --- 5. analyze_reference.py No-Dirty-Repo Guard (P1-10) ---


def test_analyze_reference_refuses_dirtying_tracked_demos_without_explicit_output(tmp_path):
    tracked_record = ROOT / "demos/qe_dft_reference/record/full_reference"
    default_reassessment = tracked_record / "si_reference_reassessment.json"
    assert not default_reassessment.exists()

    # Running without --output against tracked demos/ must fail with exit 2 and write nothing!
    res = subprocess.run(
        [
            sys.executable,
            str(ROOT / "demos/qe_dft_reference/analyze_reference.py"),
            str(tracked_record),
        ],
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert res.returncode == 2
    assert "Refusing to write inside tracked demos/" in res.stderr
    assert not default_reassessment.exists()

    # Explicit --output outside demos/ succeeds in writing the report without dirtying demos/.
    ext_out = tmp_path / "reassessment/report.json"
    res2 = subprocess.run(
        [
            sys.executable, str(ROOT / "demos/qe_dft_reference/analyze_reference.py"),
            str(tracked_record), "--output", str(ext_out),
        ],
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert res2.returncode == 1  # archived full_reference lacks relax XML
    assert ext_out.is_file()
    assert not default_reassessment.exists()
    data = json.loads(ext_out.read_text(encoding="utf-8"))
    assert data["qualification"]["status"] == "unqualified"


# --- 6. Additional Adversarial & CLI Provenance Tests ---


def test_cli_plan_mpi_omp_provenance_and_run_mismatch_rejection(base_case, tmp_path, monkeypatch):
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(base_case), encoding="utf-8")
    proto_path = tmp_path / "PROTOCOL.md"
    proto_path.write_text("CLI MPI/OpenMP plan protocol\n", encoding="utf-8")
    plan_path = tmp_path / "plan.json"
    conf_path = tmp_path / "conf.json"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "dft_workflow.py", "plan", "--case", str(case_path), "--protocol", str(proto_path),
            "--plan", str(plan_path), "--mode", "scf-only", "--backend", "standalone",
            "--mpi-ranks", "4", "--omp-threads", "2",
        ],
    )
    qe.main()
    plan = qe.read_plan(plan_path)
    assert plan["effective_case"]["mpi_ranks"] == 4
    assert plan["effective_case"]["omp_threads"] == 2
    assert plan["parameter_sources"]["mpi_ranks"] == "CLI flag"
    assert plan["execution_limits"]["parallelism"] == {"mpi_ranks": 4, "omp_threads": 2, "cpus": 8}

    qe.confirm_plan(plan_path, conf_path, plan["plan_sha256"], "qa-user")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "dft_workflow.py", "run", "--case", str(case_path), "--protocol", str(proto_path),
            "--plan", str(plan_path), "--confirmation", str(conf_path),
            "--pseudo-dir", str(tmp_path), "--output", str(tmp_path / "out"),
            "--mpi-ranks", "2",
        ],
    )
    with pytest.raises(SystemExit) as err:
        qe.main()
    assert err.value.code == 2 and not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "fmt,payload",
    [
        ("poscar", "short\n1.0\n"),
        ("poscar", "zero scale\n0.0\n1 0 0\n0 1 0\n0 0 1\nSi\n1\nDirect\n0 0 0\n"),
        ("poscar", "vasp4\n1.0\n5 0 0\n0 5 0\n0 0 5\n1\nDirect\n0 0 0\n"),
        ("poscar", "singular\n1.0\n1 0 0\n2 0 0\n0 0 1\nSi\n1\nDirect\n0 0 0\n"),
        ("poscar", "truncated\n1.0\n5 0 0\n0 5 0\n0 0 5\nSi\n3\nDirect\n0 0 0\n"),
        ("xyz", "notanint\ncomment\nSi 0 0 0\n"),
        ("xyz", '2\nLattice="5 0 0 0 5 0 0 0 5"\nSi 0 0 0\n'),
        ("xyz", '1\nLattice="5 0 0 0 5 0 0 0 5"\nSi nan 0 0\n'),
        ("cif", "data_empty\n_cell_length_a 5\n_cell_length_b 5\n_cell_length_c 5\n"
         "_cell_angle_alpha 90\n_cell_angle_beta 90\n_cell_angle_gamma 90\n"),
    ],
)
def test_structure_parsers_adversarial_malformed_inputs(tmp_path, fmt, payload):
    ext = {"poscar": "POSCAR", "xyz": "bad.xyz", "cif": "bad.cif"}[fmt]
    p = tmp_path / ext
    p.write_text(payload, encoding="utf-8")
    with pytest.raises(ValueError):
        qe.load_structure(p, fmt=fmt)


def test_parse_upf_malformed_and_collinear_nbnd_check(base_case, tmp_path):
    p_dir = tmp_path / "upf"
    p_dir.mkdir()
    bad_upf = b'<UPF version="2.0.1"><PP_HEADER z_valence="-4.0" /></UPF>'
    (p_dir / "bad.UPF").write_bytes(bad_upf)
    with pytest.raises(ValueError, match="non-positive z_valence"):
        qe.parse_upf_metadata(p_dir / "bad.UPF")

    # Collinear spin-polarized case with nbnd == n_elec/2 must fail.
    fe_upf = b'<UPF version="2.0.1"><PP_HEADER z_valence="16.0" pseudo_type="US" /></UPF>'
    (p_dir / "fe.UPF").write_bytes(fe_upf)
    mag_case = copy.deepcopy(base_case)
    mag_case.update(
        spin="collinear",
        nspin=2,
        occupations="fixed",
        starting_magnetization={"Fe": 0.3},
        species=[
            {
                "label": "Fe",
                "mass": 55.845,
                "pseudo": "fe.UPF",
                "sha256": hashlib.sha256(fe_upf).hexdigest(),
            }
        ],
        atoms=[{"species": "Fe", "fractional": [0, 0, 0]}],
        nbnd=8,
    )
    with pytest.raises(ValueError, match="collinear spin-polarized"):
        qe.verify_pseudos(qe.resolve_case(mag_case), p_dir)


# --- 7. Regression Tests for QA Review Items ---


@pytest.mark.parametrize("pass_cli_flags_on_run", [True, False])
def test_cli_plan_confirm_run_roundtrip_with_cli_mpi_omp_flags(
    base_case, tmp_path, monkeypatch, pass_cli_flags_on_run
):
    pseudo = tmp_path / "pseudo"
    pseudo.mkdir()
    for sp in base_case["species"]:
        blob = b"synthetic PP"
        (pseudo / sp["pseudo"]).write_bytes(blob)
        sp["sha256"] = hashlib.sha256(blob).hexdigest()
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(base_case), encoding="utf-8")
    proto_path = tmp_path / "PROTOCOL.md"
    proto_path.write_text("CLI MPI/OMP end-to-end roundtrip protocol\n", encoding="utf-8")
    plan_path = tmp_path / "plan.json"
    conf_path = tmp_path / "conf.json"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "dft_workflow.py", "plan", "--case", str(case_path), "--protocol", str(proto_path),
            "--plan", str(plan_path), "--mode", "scf-only", "--backend", "standalone",
            "--mpi-ranks", "4", "--omp-threads", "2",
        ],
    )
    qe.main()
    plan = qe.read_plan(plan_path)
    qe.confirm_plan(plan_path, conf_path, plan["plan_sha256"], "qa-roundtrip")

    observed = {}

    def fake_run_command(binary, text, directory, timeout, receipts, label=None, **kw):
        observed.update(binary=binary, kw=kw)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "pw.in").write_text(text, encoding="utf-8")
        (directory / "pw.out").write_text("JOB DONE.\n", encoding="utf-8")
        xml = qe.xml_at(directory)
        xml.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "tests/fixtures/qe_scf_smoke.xml", xml)
        receipts.append({"binary": binary, **kw})

    monkeypatch.setattr(qe, "run_command", fake_run_command)
    out_dir = tmp_path / f"run_{pass_cli_flags_on_run}"
    run_argv = [
        "dft_workflow.py", "run", "--case", str(case_path), "--protocol", str(proto_path),
        "--plan", str(plan_path), "--confirmation", str(conf_path),
        "--pseudo-dir", str(pseudo), "--output", str(out_dir),
    ]
    if pass_cli_flags_on_run:
        run_argv += ["--mpi-ranks", "4", "--omp-threads", "2"]
    monkeypatch.setattr(sys, "argv", run_argv)
    qe.main()
    summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "passed"
    assert summary["parallelism"] == {"mpi_ranks": 4, "omp_threads": 2, "cpus": 8}
    assert observed["kw"] == {"mpi_ranks": 4, "omp_threads": 2}


@pytest.mark.parametrize("pass_cli_flags", [True, False])
def test_launcher_roundtrip_with_cli_planned_mpi_omp_forwards_argv(
    base_case, tmp_path, monkeypatch, pass_cli_flags
):
    spec = importlib.util.spec_from_file_location(
        "qe_launcher_cli_rt", ROOT / "scripts/run_qe_in_simjecture.py"
    )
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    pseudo = tmp_path / "pseudo"
    pseudo.mkdir()
    for sp in base_case["species"]:
        blob = b"synthetic PP"
        (pseudo / sp["pseudo"]).write_bytes(blob)
        sp["sha256"] = hashlib.sha256(blob).hexdigest()
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(base_case), encoding="utf-8")
    proto_path = tmp_path / "PROTOCOL.md"
    proto_path.write_text("Simjecture CLI MPI/OMP plan protocol\n", encoding="utf-8")
    plan_path = tmp_path / "plan.json"
    conf_path = tmp_path / "conf.json"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "dft_workflow.py", "plan", "--case", str(case_path), "--protocol", str(proto_path),
            "--plan", str(plan_path), "--mode", "scf-only", "--backend", "simjecture",
            "--mpi-ranks", "4", "--omp-threads", "2",
        ],
    )
    qe.main()
    plan = qe.read_plan(plan_path)
    qe.confirm_plan(plan_path, conf_path, plan["plan_sha256"], "qa-simjecture")

    captured = {}

    class Registry:
        def __contains__(self, name):
            return name == "quantum-espresso-7.4"

        def get(self, name):
            return SimpleNamespace(runtime_root=tmp_path / "rt")

        def descriptors(self):
            return [{"name": "quantum-espresso-7.4"}]

    class Sandbox:
        def __init__(self, workspace, config, registry):
            captured["workspace"] = workspace

        def run_capability(self, name, argv, **kwargs):
            captured["argv"] = argv
            captured["assigned_cpus"] = getattr(self, "assigned_cpus", None)
            res = captured["workspace"] / "result"
            res.mkdir()
            (res / "summary.json").write_text(
                json.dumps({"status": "passed", "approved_plan_sha256": plan["plan_sha256"]})
            )
            return SimpleNamespace(returncode=0, model_dump_json=lambda **k: "{}")

    monkeypatch.setattr(
        launcher.MVPCapabilityRegistry, "discover", classmethod(lambda cls, *a, **k: Registry())
    )
    monkeypatch.setattr(launcher, "BubblewrapSandbox", Sandbox)
    out = tmp_path / f"launch_{pass_cli_flags}"
    argv = [
        "launcher", "--project", str(ROOT), "--case", str(case_path),
        "--protocol", str(proto_path), "--plan", str(plan_path),
        "--confirmation", str(conf_path), "--pseudo-dir", str(pseudo), "--output", str(out),
    ]
    if pass_cli_flags:
        argv += ["--mpi-ranks", "4", "--omp-threads", "2"]
    monkeypatch.setattr(sys, "argv", argv)
    assert launcher.main() == 0
    assert captured["assigned_cpus"] == 8
    assert "--mpi-ranks" in captured["argv"] and "4" in captured["argv"]
    assert "--omp-threads" in captured["argv"] and "2" in captured["argv"]


def test_lanthanides_and_actinides_cif_symbols_and_atomic_masses(tmp_path):
    assert len(qe.ATOMIC_MASSES) == 118
    cif = """
data_lanthanide_oxides
_cell_length_a 5.4
_cell_length_b 5.5
_cell_length_c 7.6
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
Nd1 Nd3+ 0.0 0.0 0.0
Gd1 Gd3+ 0.25 0.0 0.0
Sm1 Sm3+ 0.5 0.0 0.0
Ho1 Ho3+ 0.75 0.0 0.0
Yb1 Yb2+ 0.0 0.5 0.0
Pu1 Pu4+ 0.5 0.5 0.0
Ni1 Ni3+ 0.25 0.5 0.5
O1  O2-  0.5 0.5 0.5
"""
    cif_path = tmp_path / "lanthanides.cif"
    cif_path.write_text(cif, encoding="utf-8")
    case_out = tmp_path / "case.json"
    generated = qe.init_case_from_structure(cif_path, case_out)
    species_map = {s["label"]: s["mass"] for s in generated["species"]}
    assert list(species_map) == ["Nd", "Gd", "Sm", "Ho", "Yb", "Pu", "Ni", "O"]
    assert species_map["Nd"] == pytest.approx(144.242)
    assert species_map["Gd"] == pytest.approx(157.25)
    assert species_map["Sm"] == pytest.approx(150.36)
    assert species_map["Ho"] == pytest.approx(164.9303)
    assert species_map["Yb"] == pytest.approx(173.045)
    assert species_map["Pu"] == pytest.approx(244.0)


def test_external_qe_post_copy_probe_failure_and_managed_to_external_clean_switch(tmp_path):
    # Case A: pw.x depends on a sibling file beside $0; passes pre-copy, fails post-copy!
    rel_bin = tmp_path / "relative-origin-qe/bin"
    rel_bin.mkdir(parents=True)
    (rel_bin / "sibling.flag").write_text("present", encoding="utf-8")
    _make_executable(
        rel_bin / "pw.x",
        "#!/bin/sh\n"
        'dir="$(cd "$(dirname "$0")" && pwd)"\n'
        'if [ ! -f "$dir/sibling.flag" ]; then echo "missing $ORIGIN lib" >&2; exit 127; fi\n'
        "echo 'Program PWSCF v.7.3.1'\n"
        "echo 'Error in routine  read_namelists (2):'\n"
        "echo 'could not find namelist &control'\n"
        "exit 1\n",
    )
    for name in ("dos.x", "bands.x", "projwfc.x", "orterun"):
        _make_executable(rel_bin / name, "#!/bin/sh\nexit 0\n")

    rt_root = tmp_path / ".runtime"
    broken_prefix = rt_root / "quantum-espresso-broken"
    res = subprocess.run(
        [
            sys.executable,
            str(ROOT / "skills/quantum-espresso/scripts/finalize_runtime.py"),
            "--external-qe", str(rel_bin), str(broken_prefix),
        ],
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert res.returncode != 0
    assert "rc=127" in (res.stdout + res.stderr)
    assert not (broken_prefix / "share/build-record.json").exists()
    state = json.loads((rt_root / "install-state/quantum-espresso-broken.json").read_text())
    assert state["ready"] is False

    # Case B: Switching managed conda prefix -> external removes stale conda-meta/ and lib/.
    managed_prefix = rt_root / "quantum-espresso-7.4"
    (managed_prefix / "conda-meta").mkdir(parents=True)
    (managed_prefix / "conda-meta/history").write_text("old conda", encoding="utf-8")
    (managed_prefix / "lib").mkdir()
    (managed_prefix / "lib/stale.so").write_bytes(b"stale")
    (managed_prefix / "share").mkdir()
    (managed_prefix / "share/build-record.json").write_text(
        json.dumps({"profile": "quantum-espresso", "registration_mode": "managed"}),
        encoding="utf-8",
    )
    (rt_root / "install-state").mkdir(parents=True, exist_ok=True)
    (rt_root / "install-state/quantum-espresso-7.4.json").write_text(
        json.dumps({"profile": "quantum-espresso", "ready": True}), encoding="utf-8"
    )
    clean_ext = _make_fake_qe_bin(tmp_path / "clean-ext/bin", version="7.4")
    res2 = subprocess.run(
        [
            sys.executable,
            str(ROOT / "skills/quantum-espresso/scripts/finalize_runtime.py"),
            "--external-qe", str(clean_ext), str(managed_prefix),
        ],
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert res2.returncode == 0, res2.stderr
    assert not (managed_prefix / "conda-meta").exists()
    assert not (managed_prefix / "lib/stale.so").exists()
    rec = json.loads((managed_prefix / "share/build-record.json").read_text(encoding="utf-8"))
    assert rec["registration_mode"] == "external"


def test_structure_parser_p2_edge_cases():
    # 2-coordinate POSCAR atom line and 2-component lattice vector rejected.
    bad_atom_poscar = "bad\n1.0\n5 0 0\n0 5 0\n0 0 5\nSi\n1\nDirect\n0.0 0.0\n"
    with pytest.raises(ValueError, match="need 3"):
        qe.parse_poscar(bad_atom_poscar)
    bad_lat_poscar = "bad\n1.0\n5 0\n0 5 0\n0 0 5\nSi\n1\nDirect\n0 0 0\n"
    with pytest.raises(ValueError, match="need 3"):
        qe.parse_poscar(bad_lat_poscar)

    # Zero denominator in CIF symop raises ValueError (never ZeroDivisionError).
    with pytest.raises(ValueError, match="Invalid rational"):
        qe._parse_symop_expr("x+1/0, y, z")

    # Multi-structure CIF rejected cleanly (never merges block 2 lattice onto block 1 atoms).
    multi_cif = """
data_phase1
_cell_length_a 4.0
_cell_length_b 4.0
_cell_length_c 4.0
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
loop_
_atom_site_label
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
Si1 0 0 0
data_phase2
_cell_length_a 6.0
_cell_length_b 6.0
_cell_length_c 6.0
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
loop_
_atom_site_label
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
Ge1 0 0 0
"""
    with pytest.raises(ValueError, match="multiple structure data_ blocks"):
        qe.parse_cif(multi_cif)

    # Metadata-only data_global followed by one structure block parses cleanly.
    meta_plus_one = """
data_global
_audit_author_name 'QA User'
data_si
_cell_length_a 5.43
_cell_length_b 5.43
_cell_length_c 5.43
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
loop_
_atom_site_label
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
Si1 0 0 0
"""
    parsed = qe.parse_cif(meta_plus_one)
    assert len(parsed["atoms"]) == 1 and parsed["atoms"][0]["species"] == "Si"
    assert np.linalg.det(parsed["cell_angstrom"]) == pytest.approx(5.43**3)
