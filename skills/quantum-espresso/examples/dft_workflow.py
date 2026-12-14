"""Configurable QE 7.4 scalar/collinear DFT workflow. No material defaults.

Run 'fetch' outside the offline sandbox, then 'run' with a fresh output folder.
All solver inputs, logs, hashes, XML-derived arrays and command receipts are kept.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import warnings
import xml.etree.ElementTree as ET
from datetime import UTC
from pathlib import Path

import numpy as np

HARTREE_EV = 27.211386245988
BOHR_ANGSTROM = 0.529177210903
HARTREE_BOHR3_KBAR = 294210.156965221
_FORTRAN_EXPONENT_RE = re.compile(r"(?<=\d)([+-]\d{3})(?=\s|$)")
_FILBAND_TOKEN_RE = re.compile(
    r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[EeDd][+-]?\d+)?|[+-]?(?:NaN|Infinity|Inf)\b",
    re.I,
)
_FETCH_RETRIES = 3
_FETCH_BACKOFF_SECONDS = 0.5
MAX_MPI_RANKS = 1024
MAX_OMP_THREADS = 256
MAX_TOTAL_CPUS = 4096
VALID_CELL_DOFREE = frozenset(
    {
        "all",
        "shape",
        "x",
        "y",
        "z",
        "xy",
        "xz",
        "yz",
        "2Dxy",
        "2Dshape",
        "epitaxial_a",
        "epitaxial_b",
        "epitaxial_c",
    }
)
VALID_RELAX_MODES = frozenset({"vc-relax", "relax", "none"})
VALID_DIAGONALIZATIONS = frozenset({"david", "cg", "ppcg", "rmm-davidson"})
VALID_MIXING_MODES = frozenset({"plain", "local-TF", "TF"})
VALID_VDW_CORR = frozenset({"none", "dft-d3", "grimme-d3", "ts", "xdm", "rvv10"})
VALID_ASSUME_ISOLATED = frozenset({"none", "2D", "esm", "martyna-tuckerman"})
VALID_DISK_IO = frozenset({"low", "medium", "high", "none"})
VALID_HUBBARD_PROJECTIONS = frozenset({"ortho-atomic", "atomic", "norm-atomic", "wf", "pseudo"})
VALID_HUBBARD_KINDS = frozenset({"U", "J0", "B", "E2", "E3", "J", "V"})
_HUBBARD_MANIFOLD_RE = re.compile(r"^[1-7][spdf]$")
LIBXC_ONLY_FUNCTIONALS = frozenset(
    {
        "SCAN",
        "R2SCAN",
        "R2SCAN0",
        "SCAN0",
        "M06L",
        "M06-L",
        "M06",
        "M062X",
        "M06-2X",
        "MN15",
        "MN15L",
        "MN15-L",
        "TPSS",
        "REVTPSS",
        "MS0",
        "MS1",
        "MS2",
        "WB97X",
        "WB97X-D",
        "CAM-B3LYP",
        "LC-WPBE",
    }
)
_LIBXC_PREFIX_RE = re.compile(r"^(?:XC-|LDA_[XC]|GGA_[XC]|MGGA_[XC]|HYB_)", re.I)


def is_libxc_functional(functional):
    upper = str(functional).strip().upper()
    return (
        upper in LIBXC_ONLY_FUNCTIONALS
        or _LIBXC_PREFIX_RE.match(upper) is not None
        or "LIBXC" in upper
        or "+XC_" in upper
    )


def qe_supports_libxc(qe_bin=None, build_record=None):
    override = os.environ.get("SIMJECTURE_QE_LIBXC", "").strip().lower()
    if override in {"1", "true", "yes"}:
        return True
    if override in {"0", "false", "no"}:
        return False
    record = build_record
    bindir = Path(qe_bin) if qe_bin else (
        Path(os.environ["QE_BIN"]) if os.environ.get("QE_BIN") else None
    )
    if record is None and bindir is not None:
        candidate = bindir.parent / "share/build-record.json"
        if candidate.is_file():
            try:
                record = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                record = None
    if isinstance(record, dict):
        if isinstance(record.get("libxc"), bool):
            return record["libxc"]
        pkgs = record.get("conda_packages")
        if isinstance(pkgs, list):
            return any(str(p.get("name", "")).lower().startswith("libxc") for p in pkgs)
    if bindir is not None and (bindir / "pw.x").is_file() and shutil.which("ldd"):
        pw_path = bindir / "pw.x"
        try:
            with pw_path.open("rb") as stream:
                magic = stream.read(4)
            if magic == b"\x7fELF":
                res = subprocess.run(
                    ["ldd", str(pw_path)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    check=False,
                )
                return "libxc" in (res.stdout + res.stderr).lower()
        except (OSError, subprocess.SubprocessError):
            pass
    return False


def check_libxc_functional(functional, *, qe_bin=None, build_record=None):
    if is_libxc_functional(functional) and not qe_supports_libxc(
        qe_bin=qe_bin, build_record=build_record
    ):
        raise ValueError(
            f"Functional {functional!r} requires LibXC support, which is not enabled in the "
            "configured QE build (the managed Simjecture QE 7.4 lockfile omits LibXC). "
            "Choose a QE built-in functional (e.g. PBE, PBEsol, LDA, PZ, revPBE, BLYP, vdw-df2) "
            "or register a LibXC-enabled external QE 7.x build via "
            "'simjecture install quantum-espresso --source /path/to/qe'."
        )


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def dump(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def read_protocol(path):
    return Path(path).read_bytes().decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def load_qe_table(path):
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    normalized = _FORTRAN_EXPONENT_RE.sub(r"E\1", text)
    return np.loadtxt(io.StringIO(normalized))


def _merge_control(cfg, control):
    merged = dict(cfg, **control)
    if "starting_magnetization" in control and isinstance(cfg.get("starting_magnetization"), dict):
        merged["starting_magnetization"] = {
            **cfg["starting_magnetization"],
            **control["starting_magnetization"],
        }
    return merged


SMEARING_CODES = {
    "gaussian": 0,
    "gauss": 0,
    "mp": 1,
    "methfessel-paxton": 1,
    "mv": -1,
    "cold": -1,
    "marzari-vanderbilt": -1,
    "fd": -99,
    "fermi-dirac": -99,
}
OCCUPATIONS = {"fixed", "smearing", "tetrahedra", "tetrahedra_lin", "tetrahedra_opt"}


def electronic_settings(cfg):
    """Resolve physics settings without inferring a material from its label."""
    spin = cfg.get("spin")
    if spin not in {None, "nonmagnetic", "collinear"} or cfg.get("noncolin") or cfg.get("lspinorb"):
        raise ValueError("Noncollinear/SOC input and spinor postprocessing are not implemented")
    nspin = cfg.get("nspin", 2 if spin == "collinear" else 1)
    if isinstance(nspin, bool) or nspin not in (1, 2):
        raise ValueError("nspin must be 1 or 2; spinor processing is not implemented")
    if spin is not None and nspin != (2 if spin == "collinear" else 1):
        raise ValueError("Conflicting spin and nspin configuration")
    if "tot_magnetization" in cfg:
        raise ValueError(
            "Constrained two-Fermi magnetization is not implemented by this bands workflow"
        )
    occ = cfg["occupations"]
    dos_occ = cfg.get("dos_occupations", "tetrahedra" if occ == "fixed" else occ)
    band_occ = cfg.get("band_occupations", "fixed" if occ.startswith("tetrahedra") else occ)
    if (
        occ not in OCCUPATIONS
        or dos_occ not in OCCUPATIONS
        or band_occ not in {"fixed", "smearing"}
    ):
        raise ValueError("Invalid occupation mode; path bands cannot use tetrahedra")
    smear = cfg.get("smearing")
    width = cfg.get("degauss_ry")
    if "smearing" in (occ, dos_occ, band_occ) and (
        smear not in SMEARING_CODES or width is None or not math.isfinite(width) or width <= 0
    ):
        raise ValueError("Smearing occupations require smearing and positive degauss_ry")
    bz_sum = dos_occ if dos_occ.startswith("tetrahedra") else "smearing"
    dos_smear = cfg.get("dos_smearing", smear or "gaussian")
    dos_width = cfg.get("dos_degauss_ry", width)
    if bz_sum == "smearing" and (
        dos_smear not in SMEARING_CODES
        or dos_width is None
        or not math.isfinite(dos_width)
        or dos_width <= 0
    ):
        raise ValueError("Gaussian DOS integration requires dos_degauss_ry or degauss_ry")
    magnetization = {
        x["label"]: x["starting_magnetization"]
        for x in cfg["species"]
        if "starting_magnetization" in x
    }
    magnetization.update(cfg.get("starting_magnetization", {}))
    if not set(magnetization) <= {x["label"] for x in cfg["species"]}:
        raise ValueError("Starting magnetization species is not configured")
    if any(not math.isfinite(value) for value in magnetization.values()):
        raise ValueError("Invalid starting magnetization")
    if nspin == 1 and any(value != 0 for value in magnetization.values()):
        raise ValueError("Nonzero starting magnetization needs nspin=2")
    if "tot_charge" in cfg and not math.isfinite(cfg["tot_charge"]):
        raise ValueError("Invalid total charge")
    if "scf_nbnd" in cfg and (not isinstance(cfg["scf_nbnd"], int) or cfg["scf_nbnd"] < 1):
        raise ValueError("scf_nbnd must be a positive integer")
    if cfg.get("energy_reference", "auto") not in {"auto", "vbm", "fermi", "absolute"}:
        raise ValueError("Unknown energy_reference")
    if "energy_zero_ev" in cfg and not math.isfinite(cfg["energy_zero_ev"]):
        raise ValueError("Invalid energy_zero_ev")
    return dict(
        nspin=nspin,
        occupations=occ,
        dos_occupations=dos_occ,
        band_occupations=band_occ,
        smearing=smear,
        degauss_ry=width,
        dos_bz_sum=bz_sum,
        dos_smearing=dos_smear,
        dos_degauss_ry=dos_width,
        starting_magnetization=magnetization,
    )


CASE_DEFAULTS = {
    "occupations": "fixed",
    "pdos": True,
    "mixing_beta": 0.5,
    "electron_maxstep": 150,
    "energy_reference": "auto",
    "projection_states": [1],
    "plot_energy_ev": [-8, 8],
    "ecutwfc_ry": 50,
    "ecutrho_ry": 400,
    "conv_thr_ry": 1e-8,
    "forc_conv_thr_ry_bohr": 1e-4,
    "etot_conv_thr_ry": 1e-6,
    "press_conv_thr_kbar": 0.5,
    "cell_dofree": "all",
    "relax_mode": "vc-relax",
    "dos_delta_ev": 0.02,
    "command_timeout_seconds": 900,
    "mpi_ranks": 1,
    "omp_threads": 1,
    "scf_k": [6, 6, 6],
    "relax_k": [6, 6, 6],
    "dos_k": [8, 8, 8],
    "acceptance": {},
    "convergence": [],
    "convergence_acceptance": {},
}
LAUNCHER_DEFAULTS = {"memory_mib": 1024, "workspace_mib": 512, "wall_seconds": 3600}
OBSERVABLES = {
    "path_gap_ev",
    "max_force_ry_bohr",
    "mean_total_magnetization_muB_per_atom",
    "total_magnetization_muB_per_cell",
    "total_energy_ev",
}


def resolve_case(cfg):
    cfg = copy.deepcopy(cfg)
    sources = cfg.pop("_parameter_sources", {})
    for key in cfg:
        if key != "profiles" and not key.startswith("_"):
            sources.setdefault(key, "explicit case")
    for key, value in CASE_DEFAULTS.items():
        if key not in cfg:
            cfg[key] = copy.deepcopy(value)
            sources[key] = "builtin CASE_DEFAULTS"
    limits = cfg.get("launcher_limits", {})
    if not isinstance(limits, dict) or set(limits) - LAUNCHER_DEFAULTS.keys():
        raise ValueError("Unknown launcher_limits")
    for key, value in LAUNCHER_DEFAULTS.items():
        sources.setdefault(
            "launcher_limits." + key,
            sources.get("launcher_limits", "explicit case")
            if key in limits
            else "builtin LAUNCHER_DEFAULTS",
        )
        limits.setdefault(key, value)
        if isinstance(limits[key], bool) or not isinstance(limits[key], int) or limits[key] <= 0:
            raise ValueError("Launcher limits must be positive integers")
    if limits["memory_mib"] < 256 or limits["workspace_mib"] < 64:
        raise ValueError("Choose at least 256 MiB memory and 64 MiB workspace")
    cfg["launcher_limits"] = limits
    sources.setdefault("launcher_limits", "resolved per-field; see launcher_limits.*")
    settings = electronic_settings(cfg)
    for key in (
        "nspin",
        "dos_occupations",
        "band_occupations",
        "dos_smearing",
        "dos_degauss_ry",
        "starting_magnetization",
    ):
        if key not in cfg:
            cfg[key] = settings[key]
            sources[key] = "derived by electronic_settings from disclosed case/defaults"
    cfg["_parameter_sources"] = sources
    return cfg


def load_case(path, profile=None, mode=None):
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if any(key.startswith("_") for key in cfg):
        raise ValueError("Reserved internal case fields")
    sources = {key: "explicit case" for key in cfg if key != "profiles"}
    if profile:
        defaults = cfg.get("profiles", {}).get(profile)
        if defaults is None:
            raise ValueError(f"Unknown profile {profile}")
        shadowed = []
        for key, value in defaults.items():
            if key not in cfg:
                cfg[key] = copy.deepcopy(value)
                sources[key] = f"profile {profile} (fill missing only)"
            else:
                shadowed.append(key)
        if shadowed:
            names = ", ".join(sorted(shadowed))
            if len(shadowed) == len(defaults):
                warnings.warn(
                    f"Profile {profile!r} had no effect because all its keys ({names}) are "
                    "already set at the top level of the case file (profiles fill missing fields "
                    "only). Use a separate case file or remove top-level keys to apply profile "
                    "defaults.",
                    UserWarning,
                    stacklevel=2,
                )
            else:
                warnings.warn(
                    f"Profile {profile!r} keys shadowed by explicit case fields "
                    f"(fill-missing-only): {names}.",
                    UserWarning,
                    stacklevel=2,
                )
    cfg["_parameter_sources"] = sources
    cfg = resolve_case(cfg)
    return validate_case(cfg, mode)


def _validate_hubbard(hubbard, species_labels):
    if not isinstance(hubbard, dict):
        raise ValueError("hubbard must be a mapping with projection and terms")
    unknown_keys = set(hubbard) - {"projection", "terms"}
    if unknown_keys:
        raise ValueError(f"Unsupported hubbard fields: {sorted(unknown_keys)}")
    projection = hubbard.get("projection", "ortho-atomic")
    if projection not in VALID_HUBBARD_PROJECTIONS:
        raise ValueError(
            f"hubbard.projection must be one of {sorted(VALID_HUBBARD_PROJECTIONS)}"
        )
    terms = hubbard.get("terms")
    if not isinstance(terms, list) or not terms:
        raise ValueError("hubbard.terms must be a nonempty list of DFT+U/V terms")
    for term in terms:
        if not isinstance(term, dict):
            raise ValueError("Each hubbard term must be a mapping")
        kind = term.get("kind", "U")
        if kind not in VALID_HUBBARD_KINDS:
            raise ValueError(f"Unsupported hubbard term kind: {kind!r}")
        sp = term.get("species")
        manifold = term.get("manifold")
        val = term.get("value_ev")
        if sp not in species_labels:
            raise ValueError(f"Hubbard species {sp!r} is not configured in case.species")
        if not isinstance(manifold, str) or not _HUBBARD_MANIFOLD_RE.fullmatch(manifold):
            raise ValueError(
                f"Invalid hubbard manifold {manifold!r} (expected e.g. '3d', '2p', '4f')"
            )
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise ValueError("hubbard value_ev must be a finite number")
        if kind == "U" and val < 0:
            raise ValueError("hubbard U value_ev must be non-negative")
        if kind == "V":
            allowed = {
                "kind", "species", "manifold", "species2", "manifold2",
                "site1", "site2", "value_ev",
            }
            if set(term) - allowed:
                raise ValueError(f"Unsupported hubbard V term keys: {sorted(set(term) - allowed)}")
            if term.get("species2") not in species_labels:
                raise ValueError(f"Hubbard V species2 {term.get('species2')!r} is not configured")
            m2 = term.get("manifold2")
            if not isinstance(m2, str) or not _HUBBARD_MANIFOLD_RE.fullmatch(m2):
                raise ValueError(f"Invalid hubbard manifold2 {m2!r}")
            for sk in ("site1", "site2"):
                sv = term.get(sk)
                if isinstance(sv, bool) or not isinstance(sv, int) or sv < 1:
                    raise ValueError(f"hubbard V {sk} must be a positive integer")
        else:
            allowed = {"kind", "species", "manifold", "value_ev"}
            if set(term) - allowed:
                raise ValueError(f"Unsupported hubbard term keys: {sorted(set(term) - allowed)}")


def _validate_physics_controls(cfg, labels, mode):
    if cfg.get("relax_mode") not in VALID_RELAX_MODES:
        raise ValueError(f"relax_mode must be one of {sorted(VALID_RELAX_MODES)}")
    if "k_shift" in cfg:
        ks = cfg["k_shift"]
        if (
            not isinstance(ks, list)
            or len(ks) != 3
            or any(isinstance(v, bool) or not isinstance(v, int) or v not in (0, 1) for v in ks)
        ):
            raise ValueError("k_shift must be three binary integers [0|1, 0|1, 0|1]")
    if "gamma_only" in cfg and not isinstance(cfg["gamma_only"], bool):
        raise ValueError("gamma_only must be a boolean")
    if cfg.get("gamma_only"):
        if "k_shift" in cfg and any(v != 0 for v in cfg["k_shift"]):
            raise ValueError("gamma_only=true conflicts with nonzero k_shift")
        if mode != "scf-only" and electronic_settings(cfg)["dos_occupations"].startswith(
            "tetrahedra"
        ):
            raise ValueError(
                "gamma_only=true is incompatible with tetrahedra dos_occupations; "
                "set dos_occupations='smearing' or 'fixed', or use mode='scf-only'"
            )
    if "nstep" in cfg:
        ns = cfg["nstep"]
        if isinstance(ns, bool) or not isinstance(ns, int) or not 1 <= ns <= 10000:
            raise ValueError("nstep must be an integer in [1, 10000]")
    if "cell_factor" in cfg:
        cf = cfg["cell_factor"]
        if (
            isinstance(cf, bool)
            or not isinstance(cf, (int, float))
            or not math.isfinite(cf)
            or not 1.0 < cf <= 20.0
        ):
            raise ValueError("cell_factor must be a finite number in (1.0, 20.0]")
    if "diagonalization" in cfg and cfg["diagonalization"] not in VALID_DIAGONALIZATIONS:
        raise ValueError(f"diagonalization must be one of {sorted(VALID_DIAGONALIZATIONS)}")
    if "mixing_mode" in cfg and cfg["mixing_mode"] not in VALID_MIXING_MODES:
        raise ValueError(f"mixing_mode must be one of {sorted(VALID_MIXING_MODES)}")
    if "vdw_corr" in cfg:
        if cfg["vdw_corr"] not in VALID_VDW_CORR:
            raise ValueError(f"vdw_corr must be one of {sorted(VALID_VDW_CORR)}")
        if cfg["vdw_corr"] == "rvv10" and cfg["functional"].lower() not in {"rvv10", "pbe"}:
            raise ValueError(
                "vdw_corr='rvv10' uses QE's rVV10 nonlocal functional; "
                "set functional='rvv10' or 'PBE'"
            )
    if "assume_isolated" in cfg:
        if cfg["assume_isolated"] not in VALID_ASSUME_ISOLATED:
            raise ValueError(f"assume_isolated must be one of {sorted(VALID_ASSUME_ISOLATED)}")
        if (
            cfg["assume_isolated"] == "2D"
            and mode != "scf-only"
            and cfg["relax_mode"] == "vc-relax"
            and cfg["cell_dofree"] in {"all", "z", "xz", "yz"}
        ):
            raise ValueError(
                "assume_isolated='2D' with vc-relax requires an in-plane cell_dofree "
                "(e.g. '2Dxy' or '2Dshape') or relax_mode='relax'/'none'"
            )
    if "disk_io" in cfg and cfg["disk_io"] not in VALID_DISK_IO:
        raise ValueError(f"disk_io must be one of {sorted(VALID_DISK_IO)}")
    if "hubbard" in cfg:
        _validate_hubbard(cfg["hubbard"], set(labels))


def validate_case(cfg, mode=None):
    supported = set(CASE_DEFAULTS) | {
        "schema_version",
        "description",
        "functional",
        "species",
        "atoms",
        "cell_angstrom",
        "nbnd",
        "profiles",
        "path",
        "plot_energy_ev",
        "structure_source",
        "spin",
        "nspin",
        "noncolin",
        "lspinorb",
        "tot_magnetization",
        "tot_charge",
        "scf_nbnd",
        "smearing",
        "degauss_ry",
        "dos_occupations",
        "band_occupations",
        "dos_smearing",
        "dos_degauss_ry",
        "starting_magnetization",
        "energy_zero_ev",
        "launcher_limits",
        "steps",
        "k_shift",
        "gamma_only",
        "nstep",
        "cell_factor",
        "diagonalization",
        "mixing_mode",
        "vdw_corr",
        "hubbard",
        "assume_isolated",
        "disk_io",
    }
    unknown = {key for key in cfg if not key.startswith("_")} - supported
    if unknown:
        raise ValueError(f"Unsupported case parameters: {sorted(unknown)}")
    if cfg.get("schema_version") != "1":
        raise ValueError("Unsupported case schema")
    electronic_settings(cfg)
    if not isinstance(cfg.get("pdos", True), bool):
        raise ValueError("pdos must be a boolean")
    if cfg.get("cell_dofree") not in VALID_CELL_DOFREE:
        raise ValueError(
            "Explicit ibrav=0 cells support cell_dofree in "
            f"{sorted(VALID_CELL_DOFREE)} in this driver"
        )
    cell = np.asarray(cfg["cell_angstrom"], dtype=float)
    if cell.shape != (3, 3) or not np.all(np.isfinite(cell)) or np.linalg.det(cell) <= 0:
        raise ValueError("cell_angstrom must be a finite right-handed 3x3 lattice")
    species = cfg["species"]
    labels = [s["label"] for s in species]
    if len(set(labels)) != len(labels) or not labels:
        raise ValueError("Species labels must be unique and nonempty")
    for s in species:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", s["label"]):
            raise ValueError("Invalid species label")
        if Path(s["pseudo"]).name != s["pseudo"] or "'" in s["pseudo"]:
            raise ValueError("Pseudopotential must be a simple filename")
        if not re.fullmatch(r"[0-9a-f]{64}", s["sha256"]):
            raise ValueError("Each PP requires a SHA256")
        if not math.isfinite(s["mass"]) or s["mass"] <= 0:
            raise ValueError("Invalid species mass")
        if "urls" in s and (
            not isinstance(s["urls"], list) or any(not isinstance(u, str) for u in s["urls"])
        ):
            raise ValueError("Species urls must be a list of URL strings")
    if not cfg["atoms"]:
        raise ValueError("Empty structure")
    for atom in cfg["atoms"]:
        if atom["species"] not in labels:
            raise ValueError("Atom species has no pseudopotential mapping")
        pos = np.asarray(atom["fractional"], dtype=float)
        if pos.shape != (3,) or not np.all(np.isfinite(pos)):
            raise ValueError("Invalid atom coordinates")
    if not re.fullmatch(r"[A-Za-z0-9_+-]+", cfg["functional"]):
        raise ValueError("Invalid functional identifier")
    check_libxc_functional(cfg["functional"])
    for field in (
        "ecutwfc_ry",
        "ecutrho_ry",
        "conv_thr_ry",
        "forc_conv_thr_ry_bohr",
        "etot_conv_thr_ry",
        "press_conv_thr_kbar",
        "dos_delta_ev",
    ):
        if not math.isfinite(cfg[field]) or cfg[field] <= 0:
            raise ValueError(f"Invalid {field}")
    if cfg["ecutrho_ry"] < 4 * cfg["ecutwfc_ry"]:
        raise ValueError(
            f"ecutrho_ry ({cfg['ecutrho_ry']}) must be at least 4 * ecutwfc_ry "
            f"({4 * cfg['ecutwfc_ry']}); use 4x for norm-conserving and 8x-12x for USPP/PAW"
        )
    if not math.isfinite(cfg.get("mixing_beta", 0.5)) or not 0 < cfg.get("mixing_beta", 0.5) <= 1:
        raise ValueError("mixing_beta must be in (0, 1]")
    if (
        not isinstance(cfg.get("electron_maxstep", 150), int)
        or cfg.get("electron_maxstep", 150) < 1
    ):
        raise ValueError("electron_maxstep must be positive")
    if (
        isinstance(cfg["command_timeout_seconds"], bool)
        or not isinstance(cfg["command_timeout_seconds"], (int, float))
        or not math.isfinite(cfg["command_timeout_seconds"])
        or cfg["command_timeout_seconds"] <= 0
    ):
        raise ValueError("command_timeout_seconds must be positive and finite")
    mpi_ranks = cfg["mpi_ranks"]
    omp_threads = cfg["omp_threads"]
    if (
        isinstance(mpi_ranks, bool)
        or not isinstance(mpi_ranks, int)
        or not 1 <= mpi_ranks <= MAX_MPI_RANKS
    ):
        raise ValueError(f"mpi_ranks must be an integer in [1, {MAX_MPI_RANKS}]")
    if (
        isinstance(omp_threads, bool)
        or not isinstance(omp_threads, int)
        or not 1 <= omp_threads <= MAX_OMP_THREADS
    ):
        raise ValueError(f"omp_threads must be an integer in [1, {MAX_OMP_THREADS}]")
    if mpi_ranks * omp_threads > MAX_TOTAL_CPUS:
        raise ValueError(
            f"mpi_ranks * omp_threads ({mpi_ranks * omp_threads}) exceeds maximum {MAX_TOTAL_CPUS}"
        )
    if not isinstance(cfg["nbnd"], int) or cfg["nbnd"] < 1:
        raise ValueError("nbnd must be positive")
    _validate_physics_controls(cfg, labels, mode)
    for name in ("relax_k", "scf_k", "dos_k"):
        if len(cfg[name]) != 3 or any(not isinstance(v, int) or v < 1 for v in cfg[name]):
            raise ValueError(f"Invalid {name}")
    if mode == "scf-only":
        return cfg
    states = cfg.get("projection_states", [1])
    if (
        not isinstance(states, list)
        or not states
        or any(isinstance(x, bool) or not isinstance(x, int) or x < 1 for x in states)
    ):
        raise ValueError("projection_states must be positive one-based integer indices")
    window = cfg.get("plot_energy_ev", [-8, 8])
    if (
        not isinstance(window, list)
        or len(window) != 2
        or any(
            isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
            for x in window
        )
        or window[0] >= window[1]
    ):
        raise ValueError("plot_energy_ev must be finite ordered [lower, upper] bounds")
    if len(cfg["path"]) < 2:
        raise ValueError("A band path requires at least two vertices")
    for idx, point in enumerate(cfg["path"]):
        if len(point["k"]) != 3 or not np.all(np.isfinite(point["k"])):
            raise ValueError("Invalid path coordinate")
        min_points = 0 if idx == len(cfg["path"]) - 1 else 1
        if (
            isinstance(point["points"], bool)
            or not isinstance(point["points"], int)
            or point["points"] < min_points
        ):
            raise ValueError("Invalid path sampling")
    return cfg


def canonical_hash(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def write_new(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(value, indent=2, allow_nan=False) + "\n")


def validate_ranges(ranges, allowed):
    if not isinstance(ranges, dict) or set(ranges) - allowed:
        raise ValueError("Unsupported acceptance observable for selected steps")
    for limits in ranges.values():
        if (
            not isinstance(limits, list)
            or len(limits) != 2
            or any(
                isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
                for x in limits
            )
            or limits[0] > limits[1]
        ):
            raise ValueError("Acceptance must use finite ordered [lower, upper] bounds")


def build_plan(cfg, protocol, mode="full", convergence=False, backend="simjecture"):
    if backend not in {"simjecture", "standalone"}:
        raise ValueError("Unsupported execution backend")
    if mode not in {"full", "scf-only"}:
        raise ValueError("Only full or scf-only workflow modes are supported")
    if not isinstance(convergence, bool):
        raise ValueError("convergence selection must be boolean")
    cfg = validate_case(resolve_case(cfg), mode)
    sources = cfg.pop("_parameter_sources")
    cfg.pop("profiles", None)
    protocol = protocol.replace("\r\n", "\n").replace("\r", "\n")
    if not protocol.strip():
        raise ValueError("A nonempty research protocol is required")
    relax_mode = cfg["relax_mode"]
    if mode == "full" and cfg.get("disk_io") == "none":
        raise ValueError(
            "disk_io='none' prevents saving SCF charge density needed by full-mode DOS/bands; "
            "use disk_io='low' for full mode or --mode scf-only"
        )
    if mode == "scf-only":
        steps = ["scf"]
    else:
        steps = (
            (["relax"] if relax_mode != "none" else [])
            + ["scf", "nscf", "dos"]
            + (["pdos"] if cfg["pdos"] else [])
            + ["bands", "projections"]
        )
    if convergence:
        steps.append("controls")
        if not cfg["convergence"]:
            raise ValueError("Controls requested but convergence list is empty")
    if "steps" in cfg and cfg["steps"] != steps:
        raise ValueError("Unsupported or conflicting step combination; no silent mode substitution")
    allowed = OBSERVABLES - ({"path_gap_ev"} if mode == "scf-only" else set())
    if cfg["nspin"] == 1:
        allowed -= {"mean_total_magnetization_muB_per_atom", "total_magnetization_muB_per_cell"}
    if cfg["occupations"] != "fixed":
        allowed -= {"path_gap_ev"}
    validate_ranges(cfg["acceptance"], allowed)
    allowed_control_fields = {
        "ecutwfc_ry",
        "ecutrho_ry",
        "scf_k",
        "degauss_ry",
        "smearing",
        "starting_magnetization",
        "conv_thr_ry",
        "electron_maxstep",
        "mixing_beta",
        "scf_nbnd",
        "k_shift",
        "diagonalization",
        "mixing_mode",
        "disk_io",
    }
    for control in cfg["convergence"]:
        if not isinstance(control, dict) or not control or set(control) - allowed_control_fields:
            raise ValueError("Unsupported SCF control parameters")
        if cfg["occupations"] != "smearing" and set(control) & {"degauss_ry", "smearing"}:
            raise ValueError("Smearing control is inactive for selected SCF occupations")
        if cfg["nspin"] == 1 and "starting_magnetization" in control:
            raise ValueError("Magnetic control requires collinear spin")
        validate_case(resolve_case(_merge_control(cfg, control)), "scf-only")
    targets = cfg["convergence_acceptance"]
    if targets and not convergence:
        raise ValueError("Convergence acceptance requires controls in the plan")
    if not isinstance(targets, dict):
        raise ValueError("convergence_acceptance must map control indices to bounds")
    for index, ranges in targets.items():
        if not ranges:
            raise ValueError("Empty control acceptance is not a precision target")
        if not index.isdigit() or int(index) >= len(cfg["convergence"]):
            raise ValueError("Unknown convergence control index")
        allowed_controls = {"delta_mev_per_atom"}
        if cfg["nspin"] == 2:
            allowed_controls.add("delta_abs_mean_total_moment_muB_per_atom")
        validate_ranges(ranges, allowed_controls)
    products = [
        "summary.json",
        "effective_case.json",
        "approved_plan.json",
        "scf/pw.in",
        "scf/pw.out",
        "scf/out/sample.save/data-file-schema.xml",
    ]
    if mode == "full":
        products += ["final_structure.json"]
        if relax_mode != "none":
            products.append("relax/pw.out")
        products += [
            "dos/dos.dat",
            "bands/out/sample.save/atomic_proj.xml",
            "bands_dos_pdos.png",
            "bands.csv",
            "verified_projections.npz",
        ]
        products += (
            ["bands/bands.dat"]
            if cfg["nspin"] == 1
            else ["bands/bands_up.dat", "bands/bands_down.dat"]
        )
        if cfg["pdos"]:
            products += ["dos/pdos.pdos_tot", "dos/projwfc.out"]
    if convergence:
        products.append("convergence.json")
    if mode == "scf-only":
        inactive = [
            "path",
            "relax_k",
            "dos_k",
            "pdos",
            "dos_delta_ev",
            "projection_states",
            "press_conv_thr_kbar",
            "relax_mode",
        ]
    elif relax_mode == "relax":
        inactive = ["cell_dofree", "press_conv_thr_kbar"]
    elif relax_mode == "none":
        inactive = ["relax_k", "cell_dofree", "press_conv_thr_kbar"]
    else:
        inactive = []
    if mode == "scf-only" or relax_mode == "vc-relax":
        ion_cell_desc = "BFGS for full; not requested for SCF-only"
    elif relax_mode == "relax":
        ion_cell_desc = "BFGS fixed-cell ion relaxation (relax)"
    else:
        ion_cell_desc = "None (fixed input geometry)"
    physics_provenance = {
        "relax_mode": relax_mode,
        "k_shift": cfg.get("k_shift", [0, 0, 0]),
        "gamma_only": cfg.get("gamma_only", False),
        "nstep": cfg.get("nstep", "QE default"),
        "cell_factor": cfg.get("cell_factor", "QE default"),
        "diagonalization": cfg.get("diagonalization", "QE default (david)"),
        "mixing_mode": cfg.get("mixing_mode", "QE default (plain)"),
        "vdw_corr": cfg.get("vdw_corr", "none"),
        "hubbard": cfg.get("hubbard", "none"),
        "assume_isolated": cfg.get("assume_isolated", "none"),
        "disk_io": cfg.get("disk_io", "QE default (medium)"),
    }
    body = {
        "schema_version": "qe-plan-1",
        "execution_backend": backend,
        "mode": mode,
        "convergence": convergence,
        "steps": steps,
        "expected_products": products,
        "inactive_parameters": inactive,
        "effective_case": cfg,
        "parameter_sources": sources,
        "protocol": protocol,
        "protocol_sha256": hashlib.sha256(protocol.encode()).hexdigest(),
        "driver_sha256": digest(__file__),
        "acceptance_semantics": {
            "physical_targets": "requested" if cfg["acceptance"] else "not_requested",
            "numerical_accuracy": "targets_requested" if targets else "not_assessed",
            "algorithmic_completion": "mandatory regardless of physical targets",
        },
        "qe_defaults": {
            "scf_nbnd": cfg.get(
                "scf_nbnd", "QE automatic (fixed)" if cfg["occupations"] == "fixed" else cfg["nbnd"]
            ),
            "total_charge": cfg.get("tot_charge", "QE neutral default"),
            "unexposed_controls": (
                "Other unexposed controls use QE 7.4 defaults; "
                "advanced-method controls are not qualified"
            ),
            "ion_cell_dynamics": ion_cell_desc,
            "symmetry": "uniform mesh symmetry; path nosym/noinv; ibrav=0",
            "physics_controls": physics_provenance,
        },
        "execution_limits": {
            "launcher": cfg["launcher_limits"],
            "parallelism": {
                "mpi_ranks": cfg["mpi_ranks"],
                "omp_threads": cfg["omp_threads"],
                "cpus": cfg["mpi_ranks"] * cfg["omp_threads"],
            },
            "standalone": "per-command timeout only; host resource supervision is external",
        },
    }
    if backend == "standalone":
        body["inactive_parameters"].append("launcher_limits")
    body["plan_sha256"] = canonical_hash(body)
    return body


def read_plan(path):
    plan = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    body = {key: value for key, value in plan.items() if key != "plan_sha256"}
    if plan.get("schema_version") != "qe-plan-1" or canonical_hash(body) != plan.get("plan_sha256"):
        raise ValueError("Invalid or modified research plan")
    return plan


def confirm_plan(plan_path, output, expected_hash, confirmed_by):
    from datetime import datetime

    plan = read_plan(plan_path)
    if expected_hash != plan["plan_sha256"] or not confirmed_by.strip():
        raise ValueError("Explicit displayed plan hash and user identity are required")
    if plan["driver_sha256"] != digest(__file__):
        raise ValueError("Driver changed; preview and confirm a new plan")
    receipt = {
        "schema_version": "qe-confirmation-1",
        "plan_sha256": expected_hash,
        "confirmed_by": confirmed_by.strip(),
        "confirmed_at_utc": datetime.now(UTC).isoformat(),
        "statement": "User confirmed the displayed effective plan and disclosed defaults",
    }
    write_new(output, receipt)
    return receipt


def require_confirmation(
    cfg,
    protocol_path,
    plan_path,
    confirmation_path,
    mode=None,
    convergence=None,
    *,
    execution_context,
):
    if not protocol_path or not plan_path or not confirmation_path:
        raise ValueError("Research plan and user confirmation are required before computation")
    plan = read_plan(plan_path)
    mode = mode if mode is not None else plan["mode"]
    convergence = convergence if convergence is not None else plan["convergence"]
    protocol = read_protocol(protocol_path)
    expected = build_plan(cfg, protocol, mode, convergence, backend=execution_context)
    receipt = json.loads(Path(confirmation_path).read_text(encoding="utf-8-sig"))
    if (
        expected != plan
        or receipt.get("schema_version") != "qe-confirmation-1"
        or receipt.get("plan_sha256") != plan["plan_sha256"]
        or not receipt.get("confirmed_by", "").strip()
        or not receipt.get("confirmed_at_utc")
    ):
        raise ValueError(
            "Plan/parameters/protocol/source changed or not confirmed; preview and reconfirm"
        )
    return plan, receipt


def current_execution_context():
    mount = Path("/opt/acs-capabilities/quantum-espresso-7.4/bin")
    qe_bin = os.environ.get("QE_BIN", "")
    if qe_bin == str(mount) and mount.is_dir():
        return "simjecture"
    if (
        os.environ.get("SIMJECTURE_EXECUTION_BACKEND") == "process-cooperative"
        and qe_bin
        and os.access(Path(qe_bin) / "pw.x", os.X_OK)
    ):
        return "simjecture"
    return "standalone"


def evaluate_acceptance(summary, cfg):
    observed = {
        "path_gap_ev": summary.get("path_gap_ev"),
        "max_force_ry_bohr": summary.get("max_force_ry_bohr"),
        "total_energy_ev": summary.get("total_energy_ev"),
        "mean_total_magnetization_muB_per_atom": summary["magnetization"][
            "mean_total_muB_per_atom"
        ],
        "total_magnetization_muB_per_cell": summary["magnetization"]["total_muB_per_cell"],
    }

    def check(ranges, values, prefix):
        for name, limits in ranges.items():
            value = values.get(name)
            if value is None or not math.isfinite(value):
                raise ValueError(f"Requested acceptance observable unavailable: {name}")
            summary["checks"][prefix + name] = limits[0] <= value <= limits[1]

    check(cfg["acceptance"], observed, "acceptance_")
    if cfg["acceptance"]:
        passed = all(summary["checks"][f"acceptance_{k}"] for k in cfg["acceptance"])
        summary["physical_acceptance"] = "passed" if passed else "failed"
    else:
        summary["physical_acceptance"] = "not_requested"
    for index, ranges in cfg["convergence_acceptance"].items():
        row = summary["convergence"][int(index)]
        values = {"delta_mev_per_atom": row["delta_mev_per_atom"]}
        if cfg["nspin"] == 2:
            values["delta_abs_mean_total_moment_muB_per_atom"] = abs(
                row["magnetization"]["mean_total_muB_per_atom"]
            ) - abs(observed["mean_total_magnetization_muB_per_atom"])
        check(ranges, values, "control_" + index + "_")
    summary["numerical_accuracy"] = (
        "targets_checked" if cfg["convergence_acceptance"] else "not_assessed"
    )


def parse_upf_metadata(path):
    """Parse z_valence and basic header attributes from UPF v2 XML or UPF v1 headers."""
    with Path(path).open("r", encoding="utf-8", errors="replace") as stream:
        head = stream.read(65536)
    meta = {"z_valence": None, "pseudo_type": None, "relativistic": None}
    header_match = re.search(r"<PP_HEADER\b([^>]*)>", head, re.I | re.S)
    if header_match:
        attrs = header_match.group(1)
        z_match = re.search(r'\bz_valence\s*=\s*["\']\s*([^"\']+)\s*["\']', attrs, re.I)
        if z_match:
            try:
                val = float(z_match.group(1).replace("D", "E").replace("d", "e"))
            except ValueError as error:
                raise ValueError(
                    f"Malformed z_valence in UPF {path}: {z_match.group(1)!r}"
                ) from error
            if not math.isfinite(val) or val <= 0:
                raise ValueError(f"Invalid non-positive z_valence in UPF {path}: {val}")
            meta["z_valence"] = val
        pt_match = re.search(r'\bpseudo_type\s*=\s*["\']\s*([^"\']+)\s*["\']', attrs, re.I)
        if pt_match:
            meta["pseudo_type"] = pt_match.group(1).strip().upper()
        rel_match = re.search(r'\brelativistic\s*=\s*["\']\s*([^"\']+)\s*["\']', attrs, re.I)
        if rel_match:
            meta["relativistic"] = rel_match.group(1).strip().lower()
    if meta["z_valence"] is None:
        v1_block = re.search(r"<PP_HEADER>(.*?)</PP_HEADER>", head, re.I | re.S)
        if v1_block:
            v1_z = re.search(
                r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[EeDd][+-]?\d+)?)\s+Z\s+valence\b",
                v1_block.group(1),
                re.I | re.M,
            )
            if v1_z:
                val = float(v1_z.group(1).replace("D", "E").replace("d", "e"))
                if not math.isfinite(val) or val <= 0:
                    raise ValueError(f"Invalid non-positive z_valence in UPF {path}: {val}")
                meta["z_valence"] = val
    return meta


def verify_pseudos(cfg, directory):
    metadata = {}
    for s in cfg["species"]:
        path = Path(directory) / s["pseudo"]
        if not path.is_file() or digest(path) != s["sha256"]:
            raise ValueError(f"Pseudopotential missing or hash mismatch: {path}")
        metadata[s["label"]] = parse_upf_metadata(path)
    used_species = {atom["species"] for atom in cfg.get("atoms", [])}
    if used_species and all(
        metadata.get(label, {}).get("z_valence") is not None for label in used_species
    ):
        tot_charge = float(cfg.get("tot_charge", 0.0))
        n_elec = sum(metadata[atom["species"]]["z_valence"] for atom in cfg["atoms"]) - tot_charge
        if not math.isfinite(n_elec) or n_elec <= 0:
            raise ValueError(
                f"Non-positive total valence electron count ({n_elec:g}) from UPF z_valence "
                f"and tot_charge={tot_charge:g}"
            )
        min_occ = math.ceil(n_elec / 2.0 - 1e-9)
        settings = electronic_settings(cfg)
        recommended = min_occ + max(4, math.ceil(0.2 * min_occ))
        for field in ("nbnd", "scf_nbnd"):
            if field not in cfg:
                continue
            nb = cfg[field]
            if nb < min_occ:
                raise ValueError(
                    f"Insufficient {field}={nb} for {n_elec:g} total valence electrons parsed "
                    f"from UPF headers (need at least {min_occ} occupied bands; recommend "
                    f">= {recommended} for conduction/empty states)"
                )
            if settings["occupations"] == "smearing" and nb <= n_elec / 2.0 + 1e-9:
                raise ValueError(
                    f"Insufficient {field}={nb} for smeared occupations with {n_elec:g} valence "
                    f"electrons (smearing requires empty states above n_elec/2 = {n_elec / 2.0:g}; "
                    f"recommend >= {recommended})"
                )
            if (
                settings["nspin"] == 2
                and any(v != 0 for v in settings["starting_magnetization"].values())
                and nb <= n_elec / 2.0 + 1e-9
            ):
                raise ValueError(
                    f"Insufficient {field}={nb} for collinear spin-polarized state with "
                    f"{n_elec:g} valence electrons (need > n_elec/2 = {n_elec / 2.0:g} bands "
                    f"per spin channel; recommend >= {recommended})"
                )
    return metadata


def _pseudo_cache_dirs():
    dirs = []
    for var in ("SIMJECTURE_PSEUDO_CACHE", "ESPRESSO_PSEUDO"):
        raw = os.environ.get(var, "").strip()
        if not raw:
            continue
        for entry in raw.split(os.pathsep):
            entry = entry.strip()
            if entry:
                dirs.append(Path(entry).expanduser())
    return dirs


def fetch(cfg, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    cache_dirs = _pseudo_cache_dirs()
    for s in cfg["species"]:
        path = directory / s["pseudo"]
        expected = s["sha256"]
        if path.exists():
            actual = digest(path)
            if actual != expected:
                raise ValueError(
                    f"Refusing to replace mismatched pseudopotential {path} "
                    f"(expected sha256={expected}, actual={actual})"
                )
            continue
        cached = next(
            (
                cand
                for root_dir in cache_dirs
                if (cand := root_dir / s["pseudo"]).is_file() and digest(cand) == expected
            ),
            None,
        )
        if cached is not None:
            shutil.copy2(cached, path)
            continue
        candidates = []
        if s.get("url"):
            candidates.append(s["url"])
        for extra in s.get("urls", []):
            if extra not in candidates:
                candidates.append(extra)
        if not candidates:
            raise ValueError(
                f"No download URL configured for pseudopotential {s['pseudo']!r}; "
                f"place the verified UPF (sha256={expected}) in {directory} or set "
                "SIMJECTURE_PSEUDO_CACHE / ESPRESSO_PSEUDO."
            )
        for url in candidates:
            if not url.startswith("https://"):
                raise ValueError("Use an HTTPS pseudopotential source")
        diagnostics = []
        content = None
        for url in candidates:
            for attempt in range(1, _FETCH_RETRIES + 1):
                try:
                    req = urllib.request.Request(
                        url, headers={"User-Agent": "simjecture-qe-workflow/1.0"}
                    )
                    with urllib.request.urlopen(req, timeout=60) as response:
                        blob = response.read(16 * 1024**2 + 1)
                    if len(blob) > 16 * 1024**2:
                        diagnostics.append(
                            f"{url}: download size mismatch ({len(blob)} bytes > 16 MiB)"
                        )
                        break
                    actual = hashlib.sha256(blob).hexdigest()
                    if actual != expected:
                        diagnostics.append(
                            f"{url}: sha256 hash mismatch "
                            f"(bytes={len(blob)}, expected={expected}, actual={actual})"
                        )
                        break
                    content = blob
                    break
                except urllib.error.HTTPError as error:
                    diagnostics.append(f"{url}: HTTP {error.code} {error.reason}")
                except (urllib.error.URLError, TimeoutError, OSError) as error:
                    diagnostics.append(f"{url}: {error}")
                if attempt < _FETCH_RETRIES:
                    time.sleep(_FETCH_BACKOFF_SECONDS * (2 ** (attempt - 1)))
            if content is not None:
                break
        if content is None:
            raise ValueError(
                f"Pseudopotential download failed for {s['pseudo']!r} (sha256={expected}): "
                + "; ".join(diagnostics)
            )
        path.write_bytes(content)
    verify_pseudos(cfg, directory)


def pw_input(cfg, calculation, cell, atoms, kmesh=None):
    settings = electronic_settings(cfg)
    occupation = (
        settings["dos_occupations"]
        if calculation == "nscf"
        else (settings["band_occupations"] if calculation == "bands" else settings["occupations"])
    )
    control = [
        "&CONTROL",
        f" calculation='{calculation}',",
        " prefix='sample', outdir='./out',",
        " pseudo_dir='../pseudo',",
        " tstress=.true., tprnfor=.true.,",
        f" etot_conv_thr={cfg['etot_conv_thr_ry']:.12g},",
        f" forc_conv_thr={cfg['forc_conv_thr_ry_bohr']:.12g},",
    ]
    if "nstep" in cfg:
        control += [f" nstep={cfg['nstep']},"]
    if "disk_io" in cfg:
        control += [f" disk_io='{cfg['disk_io']}',"]
    control += ["/"]
    effective_dft = "rvv10" if cfg.get("vdw_corr") == "rvv10" else cfg["functional"]
    system = [
        "&SYSTEM",
        f" ibrav=0, nat={len(atoms)}, ntyp={len(cfg['species'])},",
        f" ecutwfc={cfg['ecutwfc_ry']}, ecutrho={cfg['ecutrho_ry']},",
        f" input_dft='{effective_dft}', nspin={settings['nspin']},",
        f" occupations='{occupation}',",
    ]
    if occupation == "smearing":
        system += [f" smearing='{settings['smearing']}', degauss={settings['degauss_ry']},"]
    if "tot_charge" in cfg:
        system += [f" tot_charge={cfg['tot_charge']},"]
    if "vdw_corr" in cfg and cfg["vdw_corr"] != "rvv10":
        system += [f" vdw_corr='{cfg['vdw_corr']}',"]
    if "assume_isolated" in cfg:
        system += [f" assume_isolated='{cfg['assume_isolated']}',"]
    if settings["nspin"] == 2:
        for i, species in enumerate(cfg["species"], 1):
            if species["label"] in settings["starting_magnetization"]:
                value = settings["starting_magnetization"][species["label"]]
                system += [f" starting_magnetization({i})={value},"]
    if calculation in ("nscf", "bands"):
        system += [f" nbnd={cfg['nbnd']},"]
    elif "scf_nbnd" in cfg or settings["occupations"] != "fixed":
        system += [f" nbnd={cfg.get('scf_nbnd', cfg['nbnd'])},"]
    if calculation == "bands":
        system += [" nosym=.true., noinv=.true.,"]
    electrons = [
        "&ELECTRONS",
        f" conv_thr={cfg['conv_thr_ry']:.12g},",
        f" electron_maxstep={cfg.get('electron_maxstep', 150)}, "
        f"mixing_beta={cfg.get('mixing_beta', 0.5)},",
    ]
    if "diagonalization" in cfg:
        electrons += [f" diagonalization='{cfg['diagonalization']}',"]
    if "mixing_mode" in cfg:
        electrons += [f" mixing_mode='{cfg['mixing_mode']}',"]
    electrons += ["/"]
    system += ["/"] + electrons
    if calculation in ("relax", "vc-relax"):
        system += ["&IONS", " ion_dynamics='bfgs',", "/"]
    if calculation == "vc-relax":
        cell_card = [
            "&CELL",
            f" cell_dynamics='bfgs', cell_dofree='{cfg['cell_dofree']}',",
            f" press_conv_thr={cfg['press_conv_thr_kbar']},",
        ]
        if "cell_factor" in cfg:
            cell_card += [f" cell_factor={cfg['cell_factor']:.12g},"]
        cell_card += ["/"]
        system += cell_card
    lines = control + system + ["ATOMIC_SPECIES"]
    lines += [f"{s['label']} {s['mass']} {s['pseudo']}" for s in cfg["species"]]
    lines += ["CELL_PARAMETERS angstrom"]
    lines += [" ".join(f"{v:.12f}" for v in row) for row in cell]
    lines += ["ATOMIC_POSITIONS crystal"]
    lines += [a["species"] + " " + " ".join(f"{v:.12f}" for v in a["fractional"]) for a in atoms]
    if calculation == "bands":
        lines += ["K_POINTS crystal_b", str(len(cfg["path"]))]
        lines += [" ".join(str(v) for v in p["k"]) + f" {p['points']}" for p in cfg["path"]]
    elif cfg.get("gamma_only"):
        lines += ["K_POINTS gamma"]
    else:
        shift = cfg.get("k_shift", [0, 0, 0])
        lines += [
            "K_POINTS automatic",
            " ".join(str(v) for v in kmesh) + " " + " ".join(str(v) for v in shift),
        ]
    if "hubbard" in cfg:
        hub = cfg["hubbard"]
        lines += [f"HUBBARD ({hub.get('projection', 'ortho-atomic')})"]
        for term in hub["terms"]:
            kind = term.get("kind", "U")
            if kind == "V":
                lines += [
                    f"V {term['species']}-{term['manifold']} "
                    f"{term['species2']}-{term['manifold2']} "
                    f"{term['site1']} {term['site2']} {term['value_ev']:.12g}"
                ]
            else:
                lines += [f"{kind} {term['species']}-{term['manifold']} {term['value_ev']:.12g}"]
    return "\n".join(lines) + "\n"


def read_pw_xml(path, calculation=None):
    root = ET.parse(path).getroot()
    if root.findtext("exit_status", "missing").strip() != "0":
        raise ValueError("PW XML exit_status is missing or nonzero")
    recorded_calculation = root.findtext("input/control_variables/calculation")
    if calculation is not None and recorded_calculation != calculation:
        raise ValueError("PW XML calculation does not match the requested stage")
    calculation = recorded_calculation
    conv = root.find("output/convergence_info")
    if conv is None:
        raise ValueError("Missing PW convergence_info")
    if calculation not in {"scf", "relax", "vc-relax", "nscf", "bands"}:
        raise ValueError("Missing or unsupported PW calculation type")
    # NSCF/path diagonalization does not perform an SCF loop; its flag can be false.
    required = [] if calculation in {"nscf", "bands"} else ["scf_conv"]
    if calculation in {"relax", "vc-relax"}:
        required.append("opt_conv")
    for kind in required:
        if conv.findtext(f"{kind}/convergence_achieved", "missing").strip().lower() not in {
            "true",
            "t",
            ".true.",
        }:
            raise ValueError(f"PW {kind} convergence is missing or not achieved")
    output = root.find("output")
    if output is None:
        raise ValueError("Missing QE output XML")

    def finite_number(text, scale=1):
        value = float(text) * scale
        if not math.isfinite(value):
            raise ValueError("Nonfinite PW observable")
        return value

    structure = output.find("atomic_structure")
    if structure is None or structure.find("cell") is None:
        raise ValueError("Missing PW atomic structure")
    cell_bohr = np.array(
        [[float(v) for v in structure.find(f"cell/a{i}").text.split()] for i in (1, 2, 3)]
    )
    if (
        cell_bohr.shape != (3, 3)
        or not np.isfinite(cell_bohr).all()
        or not math.isfinite(float(np.linalg.det(cell_bohr)))
        or np.linalg.det(cell_bohr) <= 0
    ):
        raise ValueError("Invalid PW cell")
    atoms = []
    for atom in structure.findall("atomic_positions/atom"):
        cart = np.fromstring(atom.text, sep=" ")
        if cart.shape != (3,) or not np.isfinite(cart).all():
            raise ValueError("Invalid PW atom coordinates")
        atoms.append(
            {
                "species": atom.attrib["name"],
                "fractional": (cart @ np.linalg.inv(cell_bohr)).tolist(),
            }
        )
    if not atoms:
        raise ValueError("Missing PW atoms")
    bs = output.find("band_structure")
    if bs is None:
        raise ValueError("Missing PW band structure")

    def truth(name):
        return bs.findtext(name, "false").strip().lower() in {"true", "t", ".true."}

    if truth("noncolin") or truth("spinorbit"):
        raise ValueError("Noncollinear/SOC XML spinors are not implemented")
    nspin = 2 if truth("lsda") else 1
    electrons = finite_number(bs.findtext("nelec"))
    nodes = bs.findall("ks_energies")
    energies = (
        np.array([np.fromstring(x.findtext("eigenvalues"), sep=" ") for x in nodes]) * HARTREE_EV
    )
    k = np.array([np.fromstring(x.findtext("k_point"), sep=" ") for x in nodes])
    weights = np.array([float(x.find("k_point").attrib["weight"]) for x in nodes])
    if (
        energies.ndim != 2
        or not energies.size
        or not np.isfinite(energies).all()
        or k.shape != (len(energies), 3)
        or not np.isfinite(k).all()
        or not np.isfinite(weights).all()
    ):
        raise ValueError("Invalid PW eigenvalue dimensions")
    if nspin == 2:
        up = bs.findtext("nbnd_up")
        down = bs.findtext("nbnd_dw")
        up = (
            int(up)
            if up is not None
            else (energies.shape[1] - int(down) if down else energies.shape[1] // 2)
        )
        counts = [up, int(down) if down is not None else energies.shape[1] - up]
    else:
        counts = [energies.shape[1]]
    if min(counts) < 1 or sum(counts) != energies.shape[1]:
        raise ValueError("Invalid PW spin-band dimensions")
    occupations = None
    if all(x.find("occupations") is not None for x in nodes):
        occupations = np.array([np.fromstring(x.findtext("occupations"), sep=" ") for x in nodes])
        if occupations.shape != energies.shape or not np.isfinite(occupations).all():
            raise ValueError("Invalid PW occupation dimensions")
    channels = []
    offset = 0
    for label, count in zip(["scalar"] if nspin == 1 else ["up", "down"], counts, strict=True):
        occ = None if occupations is None else occupations[:, offset : offset + count]
        nocc = None
        if occ is not None and np.all(
            np.isclose(occ, 0, atol=1e-6) | np.isclose(occ, 1, atol=1e-6)
        ):
            occupied = np.sum(occ > 0.5, axis=1)
            if np.all(occupied == occupied[0]) and np.all(occ[:, : int(occupied[0])] > 0.5):
                nocc = int(occupied[0])
        channels.append(
            dict(
                label=label,
                band_slice=[offset, offset + count],
                energies_ev=energies[:, offset : offset + count],
                occupations=occ,
                nocc=nocc,
            )
        )
        offset += count
    fermi = bs.findtext("fermi_energy")
    fermi = None if fermi is None else finite_number(fermi, HARTREE_EV)
    two = bs.findtext("two_fermi_energies")
    two = None if two is None else [finite_number(value, HARTREE_EV) for value in two.split()]
    total = finite_number(output.findtext("total_energy/etot"), HARTREE_EV)
    forces_text, stress_text = output.findtext("forces"), output.findtext("stress")
    forces = np.fromstring(forces_text, sep=" ").reshape(-1, 3) if forces_text else None
    stress = np.fromstring(stress_text, sep=" ").reshape(3, 3) if stress_text else None
    if forces is not None and (
        forces.shape != (len(atoms), 3) or not np.isfinite(forces).all()
    ):
        raise ValueError("Invalid PW forces")
    if stress is not None and not np.isfinite(stress).all():
        raise ValueError("Nonfinite PW stress")

    def moment(name):
        text = output.findtext("magnetization/" + name)
        return None if text is None else finite_number(text)

    total_moment, absolute_moment = moment("total"), moment("absolute")
    magnetization = {
        "total_muB_per_cell": total_moment,
        "absolute_muB_per_cell": absolute_moment,
        "mean_total_muB_per_atom": None if total_moment is None else total_moment / len(atoms),
        "mean_absolute_muB_per_atom": None
        if absolute_moment is None
        else absolute_moment / len(atoms),
        "number_of_atoms": len(atoms),
        "scope": "Integrated spin density; the per-atom mean is not a site-resolved moment",
    }
    smearing_term = output.findtext("total_energy/demet")
    return dict(
        magnetization=magnetization,
        smearing_term_ev=None
        if smearing_term is None
        else finite_number(smearing_term, HARTREE_EV),
        pressure_kbar=None if stress is None else float(np.trace(stress) / 3 * HARTREE_BOHR3_KBAR),
        cell_angstrom=cell_bohr * BOHR_ANGSTROM,
        atoms=atoms,
        energies_ev=energies,
        occupations=occupations,
        k=k,
        weights=weights,
        nspin=nspin,
        channels=channels,
        nocc=channels[0]["nocc"] if nspin == 1 else None,
        nelec=electrons,
        fermi_energy_ev=fermi,
        fermi_energies_ev=two,
        occupations_kind=bs.findtext("occupations_kind"),
        total_energy_ev=total,
        max_force_ry_bohr=None
        if forces is None
        else float(np.max(np.linalg.norm(forces, axis=1))) * 2,
    )


def spin_channels(data):
    return data.get(
        "channels",
        [
            dict(
                label="scalar",
                band_slice=[0, data["energies_ev"].shape[1]],
                energies_ev=data["energies_ev"],
                nocc=data.get("nocc"),
            )
        ],
    )


def spectral_reference(bands, scf, cfg):
    """A gap is optional; fractional occupations never become a rounded band index."""
    channels = spin_channels(bands)
    edges = dict(path_gap_ev=None, path_vbm_ev=None, path_cbm_ev=None)
    if cfg["occupations"] == "fixed" and all(
        x["nocc"] is not None and 0 < x["nocc"] < x["energies_ev"].shape[1] for x in channels
    ):
        vbm = max(float(x["energies_ev"][:, x["nocc"] - 1].max()) for x in channels)
        cbm = min(float(x["energies_ev"][:, x["nocc"]].min()) for x in channels)
        edges.update(path_gap_ev=cbm - vbm, path_vbm_ev=vbm, path_cbm_ev=cbm)
    mode = cfg.get("energy_reference", "auto")
    if "energy_zero_ev" in cfg:
        zero, origin = cfg["energy_zero_ev"], "configured"
    else:
        if mode == "auto":
            mode = "vbm" if edges["path_vbm_ev"] is not None else "fermi"
        zero = {"vbm": edges["path_vbm_ev"], "fermi": scf.get("fermi_energy_ev"), "absolute": 0.0}[
            mode
        ]
        origin = "final_scf_fermi" if mode == "fermi" else mode
        if zero is None or not math.isfinite(zero):
            raise ValueError(
                f"Requested {mode} energy reference unavailable; supply energy_zero_ev explicitly"
            )
    return edges, dict(value_ev=float(zero), origin=origin)


def postprocess_options(cfg):
    settings = electronic_settings(cfg)
    options = f" bz_sum='{settings['dos_bz_sum']}', DeltaE={cfg['dos_delta_ev']},"
    projection = f" DeltaE={cfg['dos_delta_ev']},"
    if settings["dos_bz_sum"] == "smearing":
        code = SMEARING_CODES[settings["dos_smearing"]]
        broadening = f" degauss={settings['dos_degauss_ry']}, ngauss={code},"
        options += broadening
        projection += broadening
    return options, projection


def verify_band_files(directory, bands):
    largest = 0.0
    channels = spin_channels(bands)
    for channel in channels:
        name = "bands.dat" if len(channels) == 1 else f"bands_{channel['label']}.dat"
        k, energy = read_filband(Path(directory) / name)
        expected = channel["energies_ev"]
        if k.shape != bands["k"].shape or not np.allclose(k, bands["k"], atol=1e-6, rtol=0):
            raise ValueError("bands.x k-point indexing differs from PW XML")
        if energy.shape != expected.shape:
            raise ValueError("bands.x spin-band dimensions differ from PW XML")
        delta = float(np.max(np.abs(energy - expected)))
        if not math.isfinite(delta) or delta > 0.00051:
            raise ValueError("bands.x energy indexing differs from PW XML")
        largest = max(largest, delta)
    return largest


def read_filband(path):
    lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    if not lines:
        raise ValueError("Invalid bands.x header")
    header = re.search(r"nbnd=\s*(\d+),\s*nks=\s*(\d+)", lines[0])
    if not header:
        raise ValueError("Invalid bands.x header")
    nbnd, nk = map(int, header.groups())
    body = "\n".join(lines[1:])
    if _FILBAND_TOKEN_RE.sub("", body).strip():
        raise ValueError("Invalid non-numeric token in bands.x table")
    tokens = _FILBAND_TOKEN_RE.findall(body)
    if len(tokens) != nk * (nbnd + 3):
        raise ValueError("Truncated bands.x table")
    values = np.array([float(t.replace("D", "E").replace("d", "e")) for t in tokens], dtype=float)
    table = values.reshape(nk, nbnd + 3)
    if not np.isfinite(table).all():
        raise ValueError("Nonfinite bands.x k points or energies")
    return table[:, :3], table[:, 3:]


def read_projections(path, reference):
    root = ET.parse(path).getroot()
    header = root.find("HEADER").attrib
    nk, nb = int(header["NUMBER_OF_K-POINTS"]), int(header["NUMBER_OF_BANDS"])
    ns = int(header.get("NUMBER_OF_SPIN_COMPONENTS", "1"))
    nw = int(header["NUMBER_OF_ATOMIC_WFC"])
    channels = spin_channels(reference)
    if (
        ns != len(channels)
        or nk != len(reference["k"])
        or any(x["energies_ev"].shape != (nk, nb) for x in channels)
    ):
        raise ValueError("Projection spin-band dimensions do not match PW bands")
    kpoints = root.findall("EIGENSTATES/K-POINT")
    energy_nodes = root.findall("EIGENSTATES/E")
    proj_nodes = root.findall("EIGENSTATES/PROJS")
    if len(kpoints) != ns * nk or len(energy_nodes) != ns * nk or len(proj_nodes) != ns * nk:
        raise ValueError("Incomplete projection spin/k-point sequence")
    weights = np.empty((nk, nw, reference["energies_ev"].shape[1]))
    for spin, channel in enumerate(channels):
        start, stop = channel["band_slice"]
        for ik in range(nk):
            index = spin * nk + ik
            k = np.fromstring(kpoints[index].text, sep=" ")
            energy = np.fromstring(energy_nodes[index].text, sep=" ") * HARTREE_EV / 2
            if k.shape != (3,) or not np.allclose(k, reference["k"][ik], atol=1e-7, rtol=0):
                raise ValueError("Projection k-point ordering mismatch")
            if energy.shape != (nb,) or not np.allclose(
                energy, channel["energies_ev"][ik], atol=1e-6, rtol=0
            ):
                raise ValueError("Projection band energies/order/units mismatch")
            wfc = proj_nodes[index].findall("ATOMIC_WFC")
            if len(wfc) != nw:
                raise ValueError("Incomplete projection state table")
            for iw, orbital in enumerate(wfc):
                if (
                    int(orbital.attrib["index"]) != iw + 1
                    or int(orbital.attrib.get("spin", "1")) != spin + 1
                ):
                    raise ValueError("Projection state/spin index mismatch")
                values = np.fromstring(orbital.text, sep=" ")
                if values.size != nb * 2:
                    raise ValueError("Incomplete complex projection amplitudes")
                weights[ik, iw, start:stop] = np.sum(values.reshape(nb, 2) ** 2, axis=1)
    if not np.all(np.isfinite(weights)) or np.min(weights) < 0:
        raise ValueError("Invalid projection weights")
    return weights


def _format_qe_failure(binary, out_path, directory, returncode, out_text):
    snippets = []
    lines = out_text.splitlines()
    for idx, line in enumerate(lines):
        if "Error in routine" in line or re.search(r"from\s+\S+\s*:\s*error\s*#", line):
            snippets.append("\n".join(lines[idx : idx + 4]).strip())
            break
    crash = directory / "CRASH"
    if crash.is_file():
        crash_text = crash.read_text(encoding="utf-8", errors="replace").strip()
        if crash_text:
            snippets.append("CRASH:\n" + "\n".join(crash_text.splitlines()[:15]))
    if not snippets:
        tail = [ln for ln in lines if ln.strip()][-12:]
        if tail:
            snippets.append("tail:\n" + "\n".join(tail))
    hints = []
    if returncode in (-9, 137):
        hints.append("process killed (likely OOM/memory limit; raise launcher_limits.memory_mib)")
    if returncode in (-25, 153) or "davcio" in out_text:
        hints.append("I/O or file-size limit hit (raise launcher_limits.workspace_mib)")
    if "S matrix not positive definite" in out_text:
        hints.append("check atomic overlaps, pseudopotentials, or raise ecutrho_ry")
    if "not enough space" in out_text or "cell_factor" in out_text:
        hints.append("large cell change during relaxation; start closer to equilibrium")
    detail = " | ".join(snippets)
    hint_text = (" Hints: " + "; ".join(hints)) if hints else ""
    suffix = f": {detail}" if detail else ""
    return f"{binary} failed (rc={returncode}); inspect {out_path}{suffix}{hint_text}"


def _build_solver_command(executable, input_name, bindir, *, mpi_ranks=1, omp_threads=1):
    if (
        isinstance(mpi_ranks, bool)
        or not isinstance(mpi_ranks, int)
        or not 1 <= mpi_ranks <= MAX_MPI_RANKS
    ):
        raise ValueError(f"mpi_ranks must be an integer in [1, {MAX_MPI_RANKS}]")
    if (
        isinstance(omp_threads, bool)
        or not isinstance(omp_threads, int)
        or not 1 <= omp_threads <= MAX_OMP_THREADS
    ):
        raise ValueError(f"omp_threads must be an integer in [1, {MAX_OMP_THREADS}]")
    needed = mpi_ranks * omp_threads
    if needed > MAX_TOTAL_CPUS:
        raise ValueError(f"mpi_ranks * omp_threads ({needed}) exceeds maximum {MAX_TOTAL_CPUS}")
    reserved = os.environ.get("SIMJECTURE_CPU_SLOTS")
    if reserved is not None and needed > 1:
        try:
            allocated = int(reserved)
        except ValueError as error:
            raise ValueError("SIMJECTURE_CPU_SLOTS must be a positive integer") from error
        if allocated < 1 or needed > allocated:
            raise ValueError(
                f"Requested {mpi_ranks} MPI ranks x {omp_threads} OpenMP threads "
                f"({needed} CPUs) exceeds SIMJECTURE_CPU_SLOTS={allocated}. "
                f"Reserve resources={{'cpus': {needed}}} before launch."
            )
    if mpi_ranks == 1:
        return [str(executable), "-in", input_name]
    mpi_helper = os.environ.get("SIMJECTURE_MPI_HELPER", "").strip()
    if current_execution_context() == "simjecture" and not mpi_helper:
        raise RuntimeError(
            "SIMJECTURE_MPI_HELPER is required for multi-rank execution inside Simjecture"
        )
    if mpi_helper:
        orterun = bindir / "orterun"
        launcher = str(orterun) if orterun.is_file() else (shutil.which("orterun") or str(orterun))
        return [
            sys.executable,
            mpi_helper,
            "--ranks",
            str(mpi_ranks),
            "--launcher",
            launcher,
            "--",
            str(executable),
            "-in",
            input_name,
        ]
    launcher = None
    for candidate in (bindir / "orterun", bindir / "mpirun"):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            launcher = str(candidate)
            break
    if launcher is None:
        launcher = shutil.which("orterun") or shutil.which("mpirun")
    if launcher is None:
        raise RuntimeError(
            "Multi-rank standalone execution requires orterun or mpirun in QE_BIN or PATH"
        )
    return [launcher, "-np", str(mpi_ranks), str(executable), "-in", input_name]


def run_command(
    binary, text, directory, timeout, receipts, label=None, *, mpi_ranks=1, omp_threads=1
):
    directory.mkdir(parents=True, exist_ok=True)
    print(f"QE stage {directory.name}: {binary}", flush=True)
    filename = label or binary.replace(".x", "")
    inp = directory / (filename + ".in")
    inp.write_text(text, encoding="utf-8")
    bindir = Path(os.environ.get("QE_BIN", Path(sys.executable).parent))
    executable = bindir / binary
    command = _build_solver_command(
        executable, inp.name, bindir, mpi_ranks=mpi_ranks, omp_threads=omp_threads
    )
    run_env = os.environ.copy() | {
        "OMP_NUM_THREADS": str(omp_threads),
        "OPENBLAS_NUM_THREADS": str(omp_threads),
    }
    start = time.time()
    receipt = {
        "command": command,
        "cwd": str(directory),
        "input_sha256": digest(inp),
        "start_unix": start,
        "mpi_ranks": mpi_ranks,
        "omp_threads": omp_threads,
    }
    receipts.append(receipt)
    out_path = directory / (filename + ".out")
    try:
        with out_path.open("w", encoding="utf-8", errors="replace") as output:
            result = subprocess.run(
                receipt["command"],
                cwd=directory,
                stdout=output,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                env=run_env,
                check=False,
            )
        receipt.update(
            returncode=result.returncode,
            wall_seconds=time.time() - start,
            output_sha256=digest(out_path),
        )
        out = out_path.read_text(encoding="utf-8", errors="replace")
        if (
            result.returncode
            or "JOB DONE." not in out
            or re.search(r"convergence\s+not\s+achieved", out, re.I)
        ):
            raise RuntimeError(
                _format_qe_failure(binary, out_path, directory, result.returncode, out)
            )
        if binary == "pw.x":
            calculation = re.search(r"calculation\s*=\s*['\"]([^'\"]+)", text)
            if calculation is None:
                raise ValueError("Missing PW calculation")
            read_pw_xml(xml_at(directory), calculation.group(1))
            if re.search(
                r"maximum number of steps|bfgs.*failed|stopped on user request",
                out,
                re.I,
            ):
                raise ValueError("PW reports an incomplete or failed calculation")
    except subprocess.TimeoutExpired:
        receipt.update(timed_out=True, wall_seconds=time.time() - start)
        raise


def xml_at(directory):
    return directory / "out/sample.save/data-file-schema.xml"


def reference_qualification(root, relax_xml=None):
    """Reassess completion from evidence, never promote a cached summary alone."""
    root = Path(root)
    summary = json.loads((root / "summary.json").read_text(encoding="utf-8"))
    evidence = {}
    checks = summary.get("checks", {})
    if (
        summary.get("status") != "passed"
        or not checks
        or not all(value is True for value in checks.values())
    ):
        return {
            "status": "failed",
            "reason": "Recorded workflow checks did not pass",
            "evidence": evidence,
        }
    structure_path = root / "final_structure.json"
    if not structure_path.is_file():
        return {
            "status": "unqualified",
            "reason": "Missing final_structure.json evidence",
            "evidence": evidence,
        }
    geometry = json.loads(structure_path.read_text(encoding="utf-8"))
    relax_mode = summary.get("configuration", {}).get("relax_mode", "vc-relax")
    stages = (
        (("scf", xml_at(root / "scf")),)
        if relax_mode == "none"
        else (
            (relax_mode, Path(relax_xml) if relax_xml else xml_at(root / "relax")),
            ("scf", xml_at(root / "scf")),
        )
    )
    for stage, path in stages:
        if not path.is_file():
            return {
                "status": "unqualified",
                "reason": f"Missing {stage} XML evidence",
                "evidence": evidence,
            }
        evidence[stage] = {"path": str(path), "sha256": digest(path)}
        try:
            data = read_pw_xml(path, stage)
            if not np.allclose(data["cell_angstrom"], geometry["cell_angstrom"], atol=1e-7, rtol=0):
                raise ValueError("Evidence cell does not match analyzed final structure")
            if [a["species"] for a in data["atoms"]] != [
                a["species"] for a in geometry["atoms"]
            ] or not np.allclose(
                [a["fractional"] for a in data["atoms"]],
                [a["fractional"] for a in geometry["atoms"]],
                atol=1e-7,
                rtol=0,
            ):
                raise ValueError("Evidence atoms do not match analyzed final structure")
        except (ValueError, KeyError, ET.ParseError) as error:
            return {"status": "failed", "reason": f"{stage}: {error}", "evidence": evidence}
    return {
        "status": "qualified",
        "reason": "Completion and geometry evidence verified",
        "evidence": evidence,
    }


def atomic_pdos_files(root):
    """Resolve the complete atom/radial-wavefunction inventory from projwfc states."""
    log = (root / "dos/projwfc.out").read_text(encoding="utf-8", errors="replace")
    rows = re.findall(
        r"state #\s*(\d+):\s*atom\s+(\d+)\s*\(\s*([^\s)]+)\s*\),?\s*wfc\s+(\d+)\s*"
        r"\(l=\s*(\d+)(?:\s+j=\s*([0-9]+(?:\.[0-9]+)?))?",
        log,
    )
    if not rows or len({x[0] for x in rows}) != len(rows):
        raise ValueError("Missing or duplicate projwfc atomic-state inventory")
    expected = set()
    for _, atom, species, wfc, angular, j_val in rows:
        angular_index = int(angular)
        if angular_index >= len("spdfghi"):
            raise ValueError("Unsupported PDOS angular channel")
        orbital = "spdfghi"[angular_index]
        suffix = f"{orbital}_j{j_val}" if j_val else orbital
        expected.add(f"pdos.pdos_atm#{int(atom)}({species})_wfc#{int(wfc)}({suffix})")
    actual = {p.name for p in (root / "dos").glob("pdos.pdos_atm*")}
    if actual != expected:
        raise ValueError(
            f"Atomic PDOS inventory mismatch: missing={expected - actual}, "
            f"unknown={actual - expected}"
        )
    return [root / "dos" / name for name in sorted(expected)]


def validate_tables(root, nspin=None, *, pdos_requested=True):
    dos = load_qe_table(root / "dos/dos.dat")
    pdos = load_qe_table(root / "dos/pdos.pdos_tot") if pdos_requested else None
    if nspin is None:
        nspin = 2 if dos.ndim == 2 and dos.shape[1] == 4 else 1
    if (
        dos.ndim != 2
        or dos.shape[1] != nspin + 2
        or (pdos_requested and (pdos.ndim != 2 or pdos.shape[1] != 1 + 2 * nspin))
    ):
        raise ValueError("DOS/PDOS columns do not match scalar/collinear spin layout")
    tables = [dos] + ([pdos] if pdos_requested else [])
    for file in atomic_pdos_files(root) if pdos_requested else []:
        table = load_qe_table(file)
        # QE columns: E, LDOS per spin, then every m (or m_j) component per spin.
        match = re.search(r"\(([spdfghi])(?:_j([0-9]+(?:\.[0-9]+)?))?\)$", file.name)
        if not match:
            raise ValueError(f"Unrecognized atomic PDOS filename: {file.name}")
        angular, j_val = match.groups()
        degeneracy = (
            int(round(2 * float(j_val) + 1))
            if j_val is not None
            else 2 * "spdfghi".index(angular) + 1
        )
        expected_columns = 1 + nspin * (1 + degeneracy)
        if table.ndim != 2 or table.shape[1] != expected_columns:
            raise ValueError("Invalid atomic PDOS spin columns")
        if table.shape[0] != pdos.shape[0] or not np.allclose(
            table[:, 0], pdos[:, 0], rtol=0, atol=1e-8
        ):
            raise ValueError("Atomic PDOS energy grid differs from total PDOS")
        tables.append(table)
    if any(not np.isfinite(x).all() for x in tables):
        raise ValueError("Nonfinite DOS/PDOS")
    if any(not np.all(np.diff(x[:, 0]) > 0) for x in tables):
        raise ValueError("Unordered DOS energies")
    # Higher-order smearing kernels can have negative lobes; positivity is not universal.
    return dos, pdos


def plot_results(root, bands, proj, dos, pdos, cfg, energy_reference):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    k = bands["k"]
    indices = [0]
    jump_after = set()
    for vertex in cfg["path"][:-1]:
        if len(cfg["path"]) > 2 and vertex["points"] == 1:
            jump_after.add(indices[-1])
        indices.append(indices[-1] + vertex["points"])
    if indices[-1] != len(k) - 1:
        raise ValueError("Path point count does not match configured vertices")
    steps = np.linalg.norm(np.diff(k, axis=0), axis=1)
    for jump_idx in jump_after:
        steps[jump_idx] = 0.0
    distance = np.r_[0, np.cumsum(steps)]
    zero = energy_reference["value_ev"]
    eigen = bands["energies_ev"] - zero
    channels = spin_channels(bands)
    states = cfg.get("projection_states", [1])
    if not states or any(not isinstance(x, int) or x < 1 or x > proj.shape[1] for x in states):
        raise ValueError("projection_states must be valid one-based atomic projector indices")
    fig, axes = plt.subplots(1, 3, figsize=(13, 5), gridspec_kw={"width_ratios": [1.4, 1, 1]})
    labels = []
    # Split line segments on discontinuous k-path jumps (e.g., K|U) without changing CSV rows.
    segments = []
    seg_start = 0
    for jump_idx in sorted(jump_after):
        segments.append(slice(seg_start, jump_idx + 1))
        seg_start = jump_idx + 1
    segments.append(slice(seg_start, len(k)))
    for spin, channel in enumerate(channels):
        start, stop = channel["band_slice"]
        color = ["#127c92", "#b54538"][spin]
        style = "-" if spin == 0 else "--"
        axes[0].plot([], [], color=color, linestyle=style, label=channel["label"])
        for ib in range(start, stop):
            for seg in segments:
                axes[0].plot(
                    distance[seg], eigen[seg, ib], color=color, linestyle=style, linewidth=0.7
                )
            size = 10 * proj[:, np.array(states) - 1, ib].sum(axis=1)
            axes[0].scatter(distance, eigen[:, ib], s=size, color=color, alpha=0.7)
            labels.append(f"{channel['label']}_band_{ib - start + 1}_ev_minus_reference")
        axes[1].plot(
            dos[:, 1 + spin],
            dos[:, 0] - zero,
            color=color,
            linestyle=style,
            label=f"DOS {channel['label']}",
        )
        if pdos is not None:
            axes[1].plot(
                pdos[:, 1 + len(channels) + spin],
                pdos[:, 0] - zero,
                linestyle=style,
                label=f"atomic PDOS {channel['label']}",
            )
    tick_pos = []
    tick_labels = []
    for idx, pos in enumerate(indices):
        label = cfg["path"][idx]["label"]
        if tick_pos and idx - 1 >= 0 and indices[idx - 1] in jump_after:
            tick_labels[-1] = f"{tick_labels[-1]}|{label}"
        else:
            tick_pos.append(distance[pos])
            tick_labels.append(label)
    axes[0].set_xticks(tick_pos, tick_labels)
    for x in tick_pos:
        axes[0].axvline(x, color="0.8", linewidth=0.4)
    reference_label = energy_reference["origin"]
    axes[0].set_ylabel(f"Energy relative to {reference_label} (eV)")
    axes[0].set_title("Bands + atomic states " + ",".join(map(str, states)))
    axes[0].legend()
    axes[1].legend(fontsize=6)
    axes[1].set_xlabel("states/eV/cell")
    axes[1].set_title("Uniform k branch")
    if pdos is None:
        axes[2].text(0.5, 0.5, "PDOS not requested", ha="center")
    for file in atomic_pdos_files(root) if pdos is not None else []:
        table = load_qe_table(file)
        for spin, channel in enumerate(channels):
            axes[2].plot(
                table[:, 1 + spin],
                table[:, 0] - zero,
                linewidth=0.7,
                linestyle="-" if spin == 0 else "--",
                label=file.name.replace("pdos.pdos_", "") + " " + channel["label"],
            )
    axes[2].set_title("Atomic-orbital LDOS")
    axes[2].set_xlabel("states/eV/cell")
    if pdos is not None:
        axes[2].legend(fontsize=5)
    for ax in axes:
        ax.axhline(0, color="0.6", linewidth=0.5)
        ax.set_ylim(cfg["plot_energy_ev"])
    fig.tight_layout()
    fig.savefig(root / "bands_dos_pdos.png", dpi=180)
    plt.close(fig)
    np.savetxt(
        root / "bands.csv",
        np.column_stack((distance, eigen)),
        delimiter=",",
        header="distance_2pi_alat," + ",".join(labels),
    )
    np.savez_compressed(
        root / "verified_projections.npz",
        k=k,
        energies_ev=bands["energies_ev"],
        weights=proj,
        spin_labels=np.array([x["label"] for x in channels]),
        band_slices=np.array([x["band_slice"] for x in channels]),
        energy_reference_ev=zero,
    )


def run(
    cfg,
    pseudo_dir,
    output,
    smoke=None,
    convergence=None,
    *,
    protocol=None,
    plan=None,
    confirmation=None,
    require_plan_confirmation=False,
):
    needs_confirmation = bool(
        require_plan_confirmation or plan is not None or confirmation is not None
    )
    if needs_confirmation:
        approved, receipt = require_confirmation(
            cfg,
            protocol,
            plan,
            confirmation,
            None if smoke is None else ("scf-only" if smoke else "full"),
            convergence,
            execution_context=current_execution_context(),
        )
    else:
        resolved_mode = "scf-only" if smoke else "full"
        resolved_convergence = bool(convergence)
        proto_text = (
            read_protocol(protocol)
            if protocol
            else "Direct execution (no formal plan confirmation requested)"
        )
        approved = build_plan(
            cfg,
            proto_text,
            resolved_mode,
            resolved_convergence,
            backend=current_execution_context(),
        )
        receipt = {
            "schema_version": "qe-confirmation-1",
            "mode": "direct_unconfirmed",
            "plan_sha256": approved["plan_sha256"],
            "confirmed": False,
        }
    cfg = approved["effective_case"]
    smoke, convergence = approved["mode"] == "scf-only", approved["convergence"]
    root = Path(output).resolve()
    if root.exists():
        raise ValueError(f"Refusing to overwrite existing output {root}")
    verify_pseudos(cfg, pseudo_dir)
    root.mkdir(parents=True)
    receipts = []
    mpi_ranks = cfg.get("mpi_ranks", 1)
    omp_threads = cfg.get("omp_threads", 1)
    summary = {
        "schema_version": "1",
        "status": "running",
        "scope": "exploratory commissioning",
        "configuration": cfg,
        "source_sha256": digest(__file__),
        "commands": receipts,
        "parallelism": {
            "mpi_ranks": mpi_ranks,
            "omp_threads": omp_threads,
            "cpus": mpi_ranks * omp_threads,
        },
        "pdos_status": "not_requested" if smoke or not cfg["pdos"] else "requested",
        "approved_plan_sha256": approved["plan_sha256"],
        "confirmation": receipt,
    }
    dump(root / "effective_case.json", cfg)
    dump(root / "approved_plan.json", approved)
    dump(root / "summary.json", summary)
    (root / "pseudo").mkdir()
    for s in cfg["species"]:
        shutil.copy2(Path(pseudo_dir) / s["pseudo"], root / "pseudo" / s["pseudo"])
    started = time.time()

    def invoke(binary, text, directory, label=None):
        if mpi_ranks == 1 and omp_threads == 1:
            return run_command(binary, text, directory, timeout, receipts, label=label)
        return run_command(
            binary,
            text,
            directory,
            timeout,
            receipts,
            label=label,
            mpi_ranks=mpi_ranks,
            omp_threads=omp_threads,
        )

    try:
        cell, atoms = cfg["cell_angstrom"], cfg["atoms"]
        timeout = cfg["command_timeout_seconds"]
        if smoke:
            invoke(
                "pw.x",
                pw_input(cfg, "scf", cell, atoms, cfg["scf_k"]),
                root / "scf",
            )
            scf = read_pw_xml(xml_at(root / "scf"))
            summary.update(
                max_force_ry_bohr=scf["max_force_ry_bohr"],
                pressure_kbar=scf["pressure_kbar"],
                total_energy_ev=scf["total_energy_ev"],
                nelec=scf["nelec"],
                spin_components=scf["nspin"],
                magnetization=scf["magnetization"],
                fermi_energy_ev=scf["fermi_energy_ev"],
                checks={
                    "completed": True,
                    "finite_energy": math.isfinite(scf["total_energy_ev"]),
                    "spin_layout_matches_configuration": scf["nspin"]
                    == electronic_settings(cfg)["nspin"],
                },
            )
        else:
            relax_mode = cfg.get("relax_mode", "vc-relax")
            if relax_mode != "none":
                relax = root / "relax"
                invoke(
                    "pw.x",
                    pw_input(cfg, relax_mode, cell, atoms, cfg["relax_k"]),
                    relax,
                )
                if "End of BFGS Geometry Optimization" not in (relax / "pw.out").read_text(
                    encoding="utf-8", errors="replace"
                ):
                    raise ValueError("Relaxation did not reach BFGS completion")
                geometry = read_pw_xml(xml_at(relax), relax_mode)
                cell, atoms = geometry["cell_angstrom"], geometry["atoms"]
            else:
                cell = np.asarray(cell, dtype=float)
            dump(root / "final_structure.json", {"cell_angstrom": cell.tolist(), "atoms": atoms})
            dump(root / "summary.json", summary)
            invoke(
                "pw.x",
                pw_input(cfg, "scf", cell, atoms, cfg["scf_k"]),
                root / "scf",
            )
            scf = read_pw_xml(xml_at(root / "scf"))
            dump(root / "summary.json", summary)
            checkpoint_hash = digest(xml_at(root / "scf"))
            for name in ("dos", "bands"):
                branch = root / name
                branch.mkdir()
                shutil.copytree(
                    root / "scf/out",
                    branch / "out",
                    ignore=shutil.ignore_patterns("wfc*.dat", "*.wfc*"),
                )
                invoke(
                    "pw.x",
                    pw_input(cfg, "nscf" if name == "dos" else "bands", cell, atoms, cfg["dos_k"]),
                    branch,
                )
            pp = "&{namelist}\n prefix='sample', outdir='./out',\n{options}\n/\n"
            invoke(
                "dos.x",
                pp.format(
                    namelist="DOS",
                    options=" fildos='dos.dat'," + postprocess_options(cfg)[0],
                ),
                root / "dos",
            )
            if cfg.get("pdos", True):
                invoke(
                    "projwfc.x",
                    pp.format(
                        namelist="PROJWFC",
                        options=" filpdos='pdos'," + postprocess_options(cfg)[1] + " lsym=.true.,",
                    ),
                    root / "dos",
                )
            channels = spin_channels(read_pw_xml(xml_at(root / "bands")))
            for spin, channel in enumerate(channels, 1):
                filename = "bands.dat" if len(channels) == 1 else f"bands_{channel['label']}.dat"
                options = f" filband='{filename}', lsym=.false., no_overlap=.true.,"
                if len(channels) > 1:
                    options += f" spin_component={spin},"
                invoke(
                    "bands.x",
                    pp.format(namelist="BANDS", options=options),
                    root / "bands",
                    label=None if len(channels) == 1 else f"bands_{channel['label']}",
                )
            invoke(
                "projwfc.x",
                pp.format(
                    namelist="PROJWFC",
                    options=" filproj='projections', lsym=.false., kresolveddos=.true.,",
                ),
                root / "bands",
            )
            bands = read_pw_xml(xml_at(root / "bands"))
            max_delta = verify_band_files(root / "bands", bands)
            proj = read_projections(root / "bands/out/sample.save/atomic_proj.xml", bands)
            dos, pdos = validate_tables(root, bands["nspin"], pdos_requested=cfg.get("pdos", True))
            edges, alignment = spectral_reference(bands, scf, cfg)
            plot_results(root, bands, proj, dos, pdos, cfg, alignment)
            volume = float(np.linalg.det(cell))
            summary.update(
                total_energy_ev=scf["total_energy_ev"],
                nelec=scf["nelec"],
                occupied_bands=scf["nocc"],
                magnetization=scf["magnetization"],
                smearing_term_ev=scf["smearing_term_ev"],
                scf_fermi_energy_ev=scf["fermi_energy_ev"],
                dos_fermi_energy_ev=read_pw_xml(xml_at(root / "dos"))["fermi_energy_ev"],
                lattice_volume_angstrom3=volume,
                **edges,
                spin_components=bands["nspin"],
                occupied_bands_by_spin={x["label"]: x["nocc"] for x in spin_channels(bands)},
                energy_reference=alignment,
                max_bands_xml_difference_ev=max_delta,
                projection_sum_range=[float(proj.sum(axis=1).min()), float(proj.sum(axis=1).max())],
                max_force_ry_bohr=scf["max_force_ry_bohr"],
                pressure_kbar=scf["pressure_kbar"],
                pdos_status="validated" if cfg.get("pdos", True) else "not_requested",
                relax_mode=relax_mode,
                checks={
                    "completed": True,
                    "spin_layout_matches_configuration": bands["nspin"]
                    == scf["nspin"]
                    == electronic_settings(cfg)["nspin"],
                    (
                        "relaxation_skipped_by_plan"
                        if relax_mode == "none"
                        else "relaxation_completed"
                    ): True,
                    "checkpoint_preserved": digest(xml_at(root / "scf")) == checkpoint_hash,
                    "branches_independent": not any(
                        (root / left / "out/sample.save/data-file-schema.xml").samefile(
                            root / right / "out/sample.save/data-file-schema.xml"
                        )
                        for left, right in (("scf", "dos"), ("scf", "bands"), ("dos", "bands"))
                    ),
                    "bands_indices_verified": True,
                    "projection_indices_verified": True,
                    ("dos_pdos_finite" if cfg.get("pdos", True) else "dos_finite"): True,
                },
            )
        if convergence:
            dump(root / "summary.json", summary)
            rows = []
            for i, control in enumerate(cfg["convergence"]):
                alternative = _merge_control(cfg, control)
                directory = root / f"control_{i:02d}"
                invoke(
                    "pw.x",
                    pw_input(alternative, "scf", cell, atoms, alternative["scf_k"]),
                    directory,
                )
                data = read_pw_xml(xml_at(directory))
                rows.append(
                    {
                        "settings": control,
                        "energy_ev": data["total_energy_ev"],
                        "magnetization": data["magnetization"],
                        "smearing_term_ev": data["smearing_term_ev"],
                        "fermi_energy_ev": data["fermi_energy_ev"],
                        "delta_mev_per_atom": (data["total_energy_ev"] - scf["total_energy_ev"])
                        * 1000
                        / len(atoms),
                        "max_force_ry_bohr": data["max_force_ry_bohr"],
                        "pressure_kbar": data["pressure_kbar"],
                    }
                )
            summary["convergence"] = rows
            dump(root / "convergence.json", rows)
        evaluate_acceptance(summary, cfg)
        summary["checks"]["requested_products_present"] = all(
            (root / name).is_file()
            for name in approved["expected_products"]
            if name != "summary.json"
        )
        if not all(summary["checks"].values()):
            raise ValueError("One or more declared checks failed")
        summary["status"] = "passed"
    except Exception as error:
        summary["physical_acceptance"] = "failed_or_unassessed"
        summary["numerical_accuracy"] = "failed_or_unassessed"
        summary.update(status="failed", error=f"{type(error).__name__}: {error}")
        raise
    finally:
        summary["wall_seconds"] = time.time() - started
        summary["output_bytes"] = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
        dump(root / "summary.json", summary)
    return summary


ATOMIC_MASSES = {
    "H": 1.008, "He": 4.0026, "Li": 6.94, "Be": 9.0122, "B": 10.81, "C": 12.011,
    "N": 14.007, "O": 15.999, "F": 18.9984, "Ne": 20.1797, "Na": 22.9898, "Mg": 24.305,
    "Al": 26.9815, "Si": 28.0855, "P": 30.9738, "S": 32.06, "Cl": 35.45, "Ar": 39.948,
    "K": 39.0983, "Ca": 40.078, "Sc": 44.9559, "Ti": 47.867, "V": 50.9415, "Cr": 51.9961,
    "Mn": 54.938, "Fe": 55.845, "Co": 58.9332, "Ni": 58.6934, "Cu": 63.546, "Zn": 65.38,
    "Ga": 69.723, "Ge": 72.63, "As": 74.9216, "Se": 78.971, "Br": 79.904, "Kr": 83.798,
    "Rb": 85.4678, "Sr": 87.62, "Y": 88.9058, "Zr": 91.224, "Nb": 92.9064, "Mo": 95.95,
    "Tc": 98.0, "Ru": 101.07, "Rh": 102.9055, "Pd": 106.42, "Ag": 107.8682, "Cd": 112.414,
    "In": 114.818, "Sn": 118.71, "Sb": 121.76, "Te": 127.6, "I": 126.9045, "Xe": 131.293,
    "Cs": 132.9055, "Ba": 137.327, "La": 138.9055, "Ce": 140.116, "Pr": 140.9077,
    "Nd": 144.242, "Pm": 145.0, "Sm": 150.36, "Eu": 151.964, "Gd": 157.25, "Tb": 158.9254,
    "Dy": 162.5, "Ho": 164.9303, "Er": 167.259, "Tm": 168.9342, "Yb": 173.045, "Lu": 174.9668,
    "Hf": 178.49, "Ta": 180.9479, "W": 183.84, "Re": 186.207, "Os": 190.23, "Ir": 192.217,
    "Pt": 195.084, "Au": 196.9666, "Hg": 200.592, "Tl": 204.38, "Pb": 207.2, "Bi": 208.9804,
    "Po": 209.0, "At": 210.0, "Rn": 222.0, "Fr": 223.0, "Ra": 226.0, "Ac": 227.0,
    "Th": 232.0377, "Pa": 231.0359, "U": 238.0289, "Np": 237.0, "Pu": 244.0, "Am": 243.0,
    "Cm": 247.0, "Bk": 247.0, "Cf": 251.0, "Es": 252.0, "Fm": 257.0, "Md": 258.0,
    "No": 259.0, "Lr": 266.0, "Rf": 267.0, "Db": 268.0, "Sg": 269.0, "Bh": 270.0,
    "Hs": 277.0, "Mt": 278.0, "Ds": 281.0, "Rg": 282.0, "Cn": 285.0, "Nh": 286.0,
    "Fl": 289.0, "Mc": 290.0, "Lv": 293.0, "Ts": 294.0, "Og": 294.0,
}

# Curated SSSP Efficiency 1.3 / GBRV v1.5 starter metadata (PBE).
# Exact SHA-256 hashes are populated where verified against shipped reference UPFs;
# other elements emit a placeholder hash requiring local UPF verification before fetch/run.
def _sssp(pseudo, ecutwfc_ry, ecutrho_ry, z_valence, *, family="SSSP-1.3-Efficiency/GBRV"):
    return {
        "family": family,
        "pseudo": pseudo,
        "ecutwfc_ry": ecutwfc_ry,
        "ecutrho_ry": ecutrho_ry,
        "z_valence": float(z_valence),
        "pp_type": "USPP",
    }


PSEUDO_LIBRARY = {
    "H": _sssp("h_pbe_v1.4.uspp.F.UPF", 60, 480, 1.0),
    "Li": _sssp("li_pbe_v1.4.uspp.F.UPF", 40, 320, 3.0),
    "B": _sssp("b_pbe_v1.4.uspp.F.UPF", 40, 320, 3.0),
    "C": _sssp("c_pbe_v1.2.uspp.F.UPF", 45, 360, 4.0),
    "N": _sssp("n_pbe_v1.2.uspp.F.UPF", 60, 480, 5.0),
    "O": _sssp("o_pbe_v1.2.uspp.F.UPF", 75, 600, 6.0),
    "F": _sssp("f_pbe_v1.4.uspp.F.UPF", 50, 400, 7.0),
    "Na": _sssp("na_pbe_v1.5.uspp.F.UPF", 40, 320, 9.0),
    "Mg": _sssp("mg_pbe_v1.4.uspp.F.UPF", 40, 320, 10.0),
    "Al": _sssp("al_pbe_v1.uspp.F.UPF", 40, 320, 3.0),
    "Si": {
        **_sssp("si_pbe_v1.uspp.F.UPF", 50, 250, 4.0, family="GBRV-1.0"),
        "url": "https://www.physics.rutgers.edu/gbrv/si_pbe_v1.uspp.F.UPF",
        "sha256": "2c4b1bce6f4e3fa41dd4381f20760fe142399a42784b697712339d0b6b31c316",
    },
    "P": _sssp("p_pbe_v1.5.uspp.F.UPF", 40, 320, 5.0),
    "S": _sssp("s_pbe_v1.4.uspp.F.UPF", 40, 320, 6.0),
    "Cl": _sssp("cl_pbe_v1.4.uspp.F.UPF", 40, 320, 7.0),
    "K": _sssp("k_pbe_v1.4.uspp.F.UPF", 60, 480, 9.0),
    "Ca": _sssp("ca_pbe_v1.uspp.F.UPF", 40, 320, 10.0),
    "Ti": _sssp("ti_pbe_v1.4.uspp.F.UPF", 45, 360, 12.0),
    "V": _sssp("v_pbe_v1.4.uspp.F.UPF", 45, 360, 13.0),
    "Cr": _sssp("cr_pbe_v1.5.uspp.F.UPF", 50, 400, 14.0),
    "Mn": _sssp("mn_pbe_v1.5.uspp.F.UPF", 65, 780, 15.0),
    "Fe": {
        **_sssp("fe_pbe_v1.5.uspp.F.UPF", 60, 480, 16.0, family="GBRV-1.5"),
        "url": "https://www.physics.rutgers.edu/gbrv/fe_pbe_v1.5.uspp.F.UPF",
        "sha256": "6c132e6e7ac1c42df5cb6a13d0c99bb7af5bf3d6e2349f5658f0c22abfe3911a",
    },
    "Co": _sssp("co_pbe_v1.2.uspp.F.UPF", 50, 400, 17.0),
    "Ni": _sssp("ni_pbe_v1.4.uspp.F.UPF", 50, 400, 18.0),
    "Cu": _sssp("cu_pbe_v1.2.uspp.F.UPF", 55, 440, 19.0),
    "Zn": _sssp("zn_pbe_v1.uspp.F.UPF", 50, 400, 20.0),
    "Ga": _sssp("ga_pbe_v1.4.uspp.F.UPF", 70, 560, 19.0),
    "Ge": _sssp("ge_pbe_v1.4.uspp.F.UPF", 45, 360, 14.0),
    "As": _sssp("as_pbe_v1.uspp.F.UPF", 40, 320, 5.0),
    "Se": _sssp("se_pbe_v1.uspp.F.UPF", 40, 320, 6.0),
    "Mo": _sssp("mo_pbe_v1.uspp.F.UPF", 40, 320, 14.0),
    "Pd": _sssp("pd_pbe_v1.4.uspp.F.UPF", 50, 400, 16.0),
    "Ag": _sssp("ag_pbe_v1.4.uspp.F.UPF", 50, 400, 19.0),
    "Sn": _sssp("sn_pbe_v1.4.uspp.F.UPF", 60, 480, 14.0),
    "W": _sssp("w_pbe_v1.2.uspp.F.UPF", 40, 320, 14.0),
    "Pt": _sssp("pt_pbe_v1.4.uspp.F.UPF", 45, 360, 16.0),
    "Au": _sssp("au_pbe_v1.uspp.F.UPF", 45, 360, 11.0),
    "Pb": _sssp("pb_pbe_v1.uspp.F.UPF", 45, 360, 14.0),
    "Bi": _sssp("bi_pbe_v1.uspp.F.UPF", 45, 360, 15.0),
}


def _clean_symbol(raw):
    text = re.sub(r"[^A-Za-z].*$", "", str(raw).strip())
    if not text:
        raise ValueError(f"Cannot extract chemical element from {raw!r}")
    if len(text) >= 2:
        two = text[0].upper() + text[1].lower()
        if two in ATOMIC_MASSES:
            return two
    one = text[0].upper()
    if one in ATOMIC_MASSES:
        return one
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", text):
        return text[:3]
    raise ValueError(f"Unrecognized species symbol: {raw!r}")


def ensure_right_handed(cell, atoms):
    arr = np.asarray(cell, dtype=float)
    if arr.shape != (3, 3) or not np.all(np.isfinite(arr)):
        raise ValueError("Structure cell must be a finite 3x3 matrix")
    det = float(np.linalg.det(arr))
    if not math.isfinite(det) or abs(det) <= 1e-9:
        raise ValueError("Degenerate or zero-volume crystal cell")
    flipped = False
    fixed_atoms = [
        {"species": a["species"], "fractional": [float(v) for v in a["fractional"]]}
        for a in atoms
    ]
    if det < 0:
        arr = arr[[1, 0, 2], :].copy()
        for atom in fixed_atoms:
            f = atom["fractional"]
            atom["fractional"] = [f[1], f[0], f[2]]
        flipped = True
    arr = np.where(np.abs(arr) < 1e-14, 0.0, arr)
    for atom in fixed_atoms:
        atom["fractional"] = [0.0 if abs(v) < 1e-14 else v for v in atom["fractional"]]
    return arr.tolist(), fixed_atoms, flipped


def cell_from_parameters(a, b, c, alpha, beta, gamma):
    vals = (a, b, c, alpha, beta, gamma)
    if any(not math.isfinite(v) for v in vals) or min(a, b, c) <= 0:
        raise ValueError("Cell lengths a, b, c must be finite and positive")
    if any(not 0 < ang < 180 for ang in (alpha, beta, gamma)) or alpha + beta + gamma >= 360:
        raise ValueError("Invalid cell angles alpha, beta, gamma")
    ar, br, gr = map(math.radians, (alpha, beta, gamma))
    ca, cb, cg = math.cos(ar), math.cos(br), math.cos(gr)
    sg = math.sin(gr)
    if sg <= 1e-12:
        raise ValueError("Degenerate cell angle gamma")
    cx = c * cb
    cy = c * (ca - cb * cg) / sg
    cz_sq = c * c - cx * cx - cy * cy
    if cz_sq <= 1e-12:
        raise ValueError("Cell parameters violate positive volume geometry")
    mat = np.array([[a, 0.0, 0.0], [b * cg, b * sg, 0.0], [cx, cy, math.sqrt(cz_sq)]], dtype=float)
    return np.where(np.abs(mat) < 1e-14, 0.0, mat)


def _cif_float(token):
    cleaned = re.sub(r"\([^)]*\)$", "", str(token).strip())
    val = float(cleaned)
    if not math.isfinite(val):
        raise ValueError(f"Non-finite CIF numeric value: {token!r}")
    return val


def _cif_tokenize(text):
    tokens = []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith(";"):
            i += 1
            block = []
            while i < len(lines) and not lines[i].startswith(";"):
                block.append(lines[i])
                i += 1
            tokens.append(("\n".join(block), True))
            i += 1
            continue
        pos = 0
        n = len(line)
        while pos < n:
            while pos < n and line[pos].isspace():
                pos += 1
            if pos >= n or line[pos] == "#":
                break
            if line[pos] in ("'", '"'):
                quote = line[pos]
                pos += 1
                start = pos
                while pos < n and not (
                    line[pos] == quote and (pos + 1 == n or line[pos + 1].isspace())
                ):
                    pos += 1
                tokens.append((line[start:pos], True))
                if pos < n:
                    pos += 1
            else:
                start = pos
                while pos < n and not line[pos].isspace():
                    pos += 1
                tokens.append((line[start:pos], False))
        i += 1
    return tokens


def _parse_symop_expr(expr):
    parts = [p.strip() for p in expr.split(",")]
    if len(parts) != 3:
        raise ValueError(f"Invalid CIF symmetry operation: {expr!r}")
    rot = np.zeros((3, 3), dtype=float)
    trans = np.zeros(3, dtype=float)
    axes = {"x": 0, "y": 1, "z": 2}
    for row, raw in enumerate(parts):
        compact = re.sub(r"\s+", "", raw.lower())
        terms = re.findall(r"[+-]?[^+-]+", compact)
        if not terms or "".join(terms) != compact:
            raise ValueError(f"Invalid CIF symmetry expression: {raw!r}")
        for term in terms:
            m = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)?)\*?([xyz])", term)
            if m:
                coeff_s, var = m.groups()
                coeff = (
                    1.0
                    if coeff_s in ("", "+")
                    else (-1.0 if coeff_s == "-" else float(coeff_s))
                )
                rot[row, axes[var]] += coeff
            elif "/" in term:
                num_s, den_s = term.split("/", 1)
                num, den = float(num_s), float(den_s)
                if not (math.isfinite(num) and math.isfinite(den)) or den == 0.0:
                    raise ValueError(
                        f"Invalid rational translation in CIF symmetry operation: {term!r}"
                    )
                trans[row] += num / den
            else:
                val = float(term)
                if not math.isfinite(val):
                    raise ValueError(f"Non-finite CIF symmetry translation: {term!r}")
                trans[row] += val
    return rot, trans


def parse_cif(text):
    tokens = _cif_tokenize(text)
    blocks = []
    current = {"name": "default", "tags": {}, "loops": []}
    i = 0
    while i < len(tokens):
        tok, quoted = tokens[i]
        low = tok.lower()
        if not quoted and low.startswith("data_"):
            if current["tags"] or current["loops"]:
                blocks.append(current)
            current = {"name": tok, "tags": {}, "loops": []}
            i += 1
        elif not quoted and low == "loop_":
            i += 1
            headers = []
            while i < len(tokens) and not tokens[i][1] and tokens[i][0].startswith("_"):
                headers.append(tokens[i][0].lower())
                i += 1
            rows = []
            if headers:
                ncols = len(headers)
                while i < len(tokens):
                    cur_tok, cur_quoted = tokens[i]
                    t_low = cur_tok.lower()
                    if not cur_quoted and (
                        t_low == "loop_" or t_low.startswith("data_") or cur_tok.startswith("_")
                    ):
                        break
                    if i + ncols > len(tokens):
                        raise ValueError("Truncated CIF loop_ row")
                    rows.append([tokens[j][0] for j in range(i, i + ncols)])
                    i += ncols
                current["loops"].append((headers, rows))
        elif not quoted and tok.startswith("_"):
            if i + 1 >= len(tokens):
                raise ValueError(f"Missing value for CIF tag {tok}")
            current["tags"][low] = tokens[i + 1][0]
            i += 2
        else:
            i += 1
    if current["tags"] or current["loops"] or not blocks:
        blocks.append(current)
    req = (
        "_cell_length_a", "_cell_length_b", "_cell_length_c",
        "_cell_angle_alpha", "_cell_angle_beta", "_cell_angle_gamma",
    )

    def _has_structure(blk):
        if any(k in blk["tags"] for k in req):
            return True
        return any(
            {"_atom_site_fract_x", "_atom_site_fract_y", "_atom_site_fract_z"} <= set(h)
            for h, _ in blk["loops"]
        )

    struct_blocks = [blk for blk in blocks if _has_structure(blk)]
    if len(struct_blocks) > 1:
        names = ", ".join(blk["name"] for blk in struct_blocks)
        raise ValueError(
            f"CIF contains multiple structure data_ blocks ({names}); "
            "split into a single-structure CIF before importing"
        )
    chosen = struct_blocks[0] if struct_blocks else blocks[0]
    tags, loops = chosen["tags"], chosen["loops"]
    missing = [k for k in req if k not in tags]
    if missing:
        raise ValueError(f"CIF missing required cell parameter(s): {', '.join(missing)}")
    cell = cell_from_parameters(*(_cif_float(tags[k]) for k in req))
    raw_atoms = []
    symops = []
    for headers, rows in loops:
        hmap = {h: idx for idx, h in enumerate(headers)}
        if {"_atom_site_fract_x", "_atom_site_fract_y", "_atom_site_fract_z"} <= hmap.keys():
            sym_col = hmap.get("_atom_site_type_symbol", hmap.get("_atom_site_label"))
            if sym_col is None:
                raise ValueError("CIF atom_site loop missing type_symbol or label")
            occ_col = hmap.get("_atom_site_occupancy")
            for row in rows:
                if occ_col is not None and row[occ_col] not in (".", "?"):
                    occ = _cif_float(row[occ_col])
                    if occ < 0.99:
                        raise ValueError(
                            f"Partial occupancy ({occ}) in CIF site {row[sym_col]!r} is not "
                            "supported; build an ordered supercell first"
                        )
                raw_atoms.append(
                    {
                        "species": _clean_symbol(row[sym_col]),
                        "fractional": [
                            _cif_float(row[hmap["_atom_site_fract_x"]]),
                            _cif_float(row[hmap["_atom_site_fract_y"]]),
                            _cif_float(row[hmap["_atom_site_fract_z"]]),
                        ],
                    }
                )
        for op_key in ("_space_group_symop_operation_xyz", "_symmetry_equiv_pos_as_xyz"):
            if op_key in hmap:
                idx = hmap[op_key]
                symops.extend(_parse_symop_expr(row[idx]) for row in rows)
    if not raw_atoms:
        raise ValueError("CIF contains no _atom_site_fract_{x,y,z} entries")
    atoms = raw_atoms
    if symops:
        expanded = []
        for atom in raw_atoms:
            frac = np.asarray(atom["fractional"], dtype=float)
            for rot, trans in symops:
                cand = (rot @ frac + trans) % 1.0
                cand = np.where(np.isclose(cand, 1.0, atol=1e-9), 0.0, cand)
                dup = False
                for prev in expanded:
                    if prev["species"] != atom["species"]:
                        continue
                    diff = cand - np.asarray(prev["fractional"])
                    diff -= np.round(diff)
                    if float(np.linalg.norm(diff @ cell)) < 1e-3:
                        dup = True
                        break
                if not dup:
                    expanded.append({"species": atom["species"], "fractional": cand.tolist()})
        atoms = expanded
    cell_list, atoms_list, flipped = ensure_right_handed(cell, atoms)
    return {"cell_angstrom": cell_list, "atoms": atoms_list, "right_handed_flipped": flipped}


def parse_poscar(text, *, species_override=None):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    if len(lines) < 8:
        raise ValueError("Truncated POSCAR/CONTCAR file")
    scale = float(lines[1].split()[0])
    if not math.isfinite(scale) or scale == 0:
        raise ValueError("Invalid POSCAR scaling factor")
    lattice_rows = []
    for i in (2, 3, 4):
        parts = lines[i].split()
        if len(parts) < 3:
            raise ValueError(f"Invalid POSCAR lattice vector on line {i + 1}: need 3 components")
        lattice_rows.append([float(x) for x in parts[:3]])
    raw_cell = np.array(lattice_rows, dtype=float)
    if raw_cell.shape != (3, 3) or not np.all(np.isfinite(raw_cell)):
        raise ValueError("Invalid POSCAR lattice vectors")
    raw_det = abs(float(np.linalg.det(raw_cell)))
    if raw_det <= 1e-12:
        raise ValueError("Degenerate POSCAR lattice vectors")
    factor = scale if scale > 0 else ((-scale) / raw_det) ** (1.0 / 3.0)
    cell = raw_cell * factor
    idx = 5
    tokens = lines[idx].split()
    if not tokens:
        raise ValueError("Missing species/count line in POSCAR")
    if all(re.fullmatch(r"\d+", t) for t in tokens):
        if not species_override:
            raise ValueError(
                "VASP 4 POSCAR omits element symbols; add a VASP 5 species line or pass --species"
            )
        species_names = [_clean_symbol(s) for s in species_override]
        counts = [int(t) for t in tokens]
        idx += 1
    else:
        species_names = [_clean_symbol(t) for t in tokens]
        idx += 1
        if idx >= len(lines):
            raise ValueError("Missing atom counts in POSCAR")
        counts = [int(t) for t in lines[idx].split()]
        idx += 1
    if len(species_names) != len(counts) or not counts or any(c <= 0 for c in counts):
        raise ValueError("POSCAR species and positive atom counts must match")
    if idx < len(lines) and lines[idx].strip().lower().startswith("s"):
        idx += 1
    if idx >= len(lines):
        raise ValueError("Missing coordinate mode (Direct/Cartesian) in POSCAR")
    mode_char = lines[idx].strip()[:1].lower()
    if mode_char not in ("d", "c", "k"):
        raise ValueError(f"Unsupported POSCAR coordinate mode: {lines[idx]!r}")
    is_direct = mode_char == "d"
    idx += 1
    total_atoms = sum(counts)
    coord_lines = [ln.strip() for ln in lines[idx:] if ln.strip()]
    if len(coord_lines) < total_atoms:
        raise ValueError(f"POSCAR has {len(coord_lines)} atom lines, expected {total_atoms}")
    inv_cell = np.linalg.inv(cell)
    expanded_species = [s for s, c in zip(species_names, counts, strict=True) for _ in range(c)]
    atoms = []
    for sp, line in zip(expanded_species, coord_lines[:total_atoms], strict=True):
        parts = line.split()
        if len(parts) < 3:
            raise ValueError(f"Malformed POSCAR atom coordinate line (need 3 values): {line!r}")
        vec = np.array([float(x) for x in parts[:3]], dtype=float)
        if not np.all(np.isfinite(vec)):
            raise ValueError("Non-finite POSCAR atomic coordinate")
        frac = vec if is_direct else (vec * factor) @ inv_cell
        atoms.append({"species": sp, "fractional": frac.tolist()})
    cell_list, atoms_list, flipped = ensure_right_handed(cell, atoms)
    return {"cell_angstrom": cell_list, "atoms": atoms_list, "right_handed_flipped": flipped}


def parse_xyz(text, *, cell_override=None):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    if len(lines) < 3:
        raise ValueError("Truncated XYZ structure file")
    try:
        nat = int(lines[0].strip())
    except ValueError as error:
        raise ValueError("First line of XYZ file must be the atom count") from error
    if nat < 1:
        raise ValueError("XYZ atom count must be positive")
    comment = lines[1]
    cell = None
    if cell_override is not None:
        cell = np.asarray(cell_override, dtype=float)
    else:
        lat_match = re.search(r'Lattice\s*=\s*["\']([^"\']+)["\']', comment, re.I)
        if lat_match:
            vals = [float(x) for x in lat_match.group(1).split()]
            if len(vals) != 9:
                raise ValueError("Extended XYZ Lattice must contain 9 numbers")
            cell = np.array(vals, dtype=float).reshape(3, 3)
    if cell is None:
        raise ValueError(
            "XYZ structure lacks an Extended XYZ Lattice=\"...\" header; "
            "use Extended XYZ or supply --cell a,b,c"
        )
    if (
        cell.shape != (3, 3)
        or not np.all(np.isfinite(cell))
        or abs(float(np.linalg.det(cell))) <= 1e-9
    ):
        raise ValueError("Invalid XYZ crystal cell")
    inv_cell = np.linalg.inv(cell)
    atom_lines = [ln.strip() for ln in lines[2 : 2 + nat]]
    if len(atom_lines) < nat or any(not ln for ln in atom_lines):
        raise ValueError(f"XYZ file truncated: expected {nat} atom lines")
    atoms = []
    for ln in atom_lines:
        parts = ln.split()
        if len(parts) < 4:
            raise ValueError(f"Malformed XYZ atom line: {ln!r}")
        cart = np.array([float(parts[1]), float(parts[2]), float(parts[3])], dtype=float)
        if not np.all(np.isfinite(cart)):
            raise ValueError("Non-finite XYZ atomic coordinate")
        atoms.append({"species": _clean_symbol(parts[0]), "fractional": (cart @ inv_cell).tolist()})
    cell_list, atoms_list, flipped = ensure_right_handed(cell, atoms)
    return {"cell_angstrom": cell_list, "atoms": atoms_list, "right_handed_flipped": flipped}


def _parse_cell_arg(spec):
    if spec is None:
        return None
    parts = [float(x) for x in re.split(r"[\s,]+", str(spec).strip()) if x]
    if len(parts) == 3:
        return np.diag(parts).tolist()
    if len(parts) == 9:
        return np.array(parts, dtype=float).reshape(3, 3).tolist()
    raise ValueError("--cell must supply 3 orthorhombic lengths (a,b,c) or 9 matrix values")


def load_structure(path, *, fmt="auto", species_override=None, cell_override=None):
    src = Path(path)
    text = src.read_text(encoding="utf-8-sig")
    chosen = fmt.lower()
    if chosen == "auto":
        name_low = src.name.lower()
        suffix = src.suffix.lower()
        if suffix == ".cif":
            chosen = "cif"
        elif suffix in (".xyz", ".extxyz"):
            chosen = "xyz"
        elif name_low.startswith(("poscar", "contcar")) or suffix in (".vasp", ".poscar"):
            chosen = "poscar"
        else:
            raise ValueError(
                f"Cannot infer structure format from {src.name!r}; pass --format cif|poscar|xyz"
            )
    if chosen == "cif":
        parsed = parse_cif(text)
    elif chosen == "poscar":
        parsed = parse_poscar(text, species_override=species_override)
    elif chosen == "xyz":
        parsed = parse_xyz(text, cell_override=cell_override)
    else:
        raise ValueError(f"Unsupported structure format: {fmt!r}")
    parsed["format"] = chosen
    parsed["source_path"] = str(src)
    return parsed


def init_case_from_structure(
    structure_path,
    case_output,
    protocol_output=None,
    *,
    fmt="auto",
    functional="PBE",
    spin="nonmagnetic",
    occupations=None,
    relax_mode="vc-relax",
    pseudo_dir=None,
    species_override=None,
    cell_override=None,
    force=False,
):
    parsed = load_structure(
        structure_path, fmt=fmt, species_override=species_override, cell_override=cell_override
    )
    cell = np.asarray(parsed["cell_angstrom"], dtype=float)
    atoms = parsed["atoms"]
    unique_species = list(dict.fromkeys(a["species"] for a in atoms))
    species_entries = []
    ecutwfc, ecutrho = 50, 200
    z_by_species = {}
    placeholders = []
    for sym in unique_species:
        rec = PSEUDO_LIBRARY.get(sym, {})
        pseudo_name = rec.get("pseudo", f"{sym.lower()}_{functional.lower()}.UPF")
        ecutwfc = max(ecutwfc, int(rec.get("ecutwfc_ry", 60)))
        ecutrho = max(ecutrho, int(rec.get("ecutrho_ry", 480)))
        z_val = float(rec.get("z_valence", 4.0))
        entry = {
            "label": sym,
            "mass": float(ATOMIC_MASSES.get(sym, 1.0)),
            "pseudo": pseudo_name,
            "source": rec.get("family", "user-supplied UPF (verify family and cutoffs)"),
        }
        if "url" in rec:
            entry["url"] = rec["url"]
        local_upf = Path(pseudo_dir) / pseudo_name if pseudo_dir else None
        if local_upf is not None and local_upf.is_file():
            entry["sha256"] = digest(local_upf)
            upf_meta = parse_upf_metadata(local_upf)
            if upf_meta["z_valence"] is not None:
                z_val = upf_meta["z_valence"]
        elif "sha256" in rec:
            entry["sha256"] = rec["sha256"]
        else:
            entry["sha256"] = "0" * 64
            entry["sha256_placeholder"] = True
            placeholders.append(f"{sym} ({pseudo_name})")
        z_by_species[sym] = z_val
        species_entries.append(entry)
    ecutrho = max(ecutrho, 4 * ecutwfc)
    lengths = np.linalg.norm(cell, axis=1)
    scf_k = [
        1 if length >= 15.0 else max(1, min(12, math.ceil(25.0 / max(length, 1e-6))))
        for length in lengths
    ]
    dos_k = [1 if k == 1 else k + 2 for k in scf_k]
    n_elec = sum(z_by_species[a["species"]] for a in atoms)
    min_occ = max(1, math.ceil(n_elec / 2.0))
    nbnd = max(min_occ + max(4, math.ceil(0.25 * min_occ)), 8)
    occ = occupations or ("smearing" if spin == "collinear" else "fixed")
    formula = "".join(
        f"{sym}{'' if count == 1 else count}"
        for sym in unique_species
        for count in [sum(1 for a in atoms if a["species"] == sym)]
    )
    case_data = {
        "schema_version": "1",
        "description": (
            f"{formula} {functional} starter case imported from {Path(structure_path).name}"
        ),
        "structure_source": (
            f"{Path(structure_path).name} ({parsed['format']}"
            + (", canonicalized right-handed" if parsed["right_handed_flipped"] else "")
            + ")"
        ),
        "functional": functional,
        "spin": spin,
        "occupations": occ,
        **({"smearing": "mv", "degauss_ry": 0.02} if occ == "smearing" else {}),
        **(
            {"starting_magnetization": {s: 0.2 for s in unique_species}}
            if spin == "collinear"
            else {}
        ),
        "relax_mode": relax_mode,
        "cell_angstrom": parsed["cell_angstrom"],
        "species": species_entries,
        "atoms": atoms,
        "ecutwfc_ry": ecutwfc,
        "ecutrho_ry": ecutrho,
        "conv_thr_ry": 1e-8,
        "forc_conv_thr_ry_bohr": 1e-4,
        "etot_conv_thr_ry": 1e-6,
        "press_conv_thr_kbar": 0.5,
        "cell_dofree": "all",
        "relax_k": scf_k,
        "scf_k": scf_k,
        "dos_k": dos_k,
        "nbnd": nbnd,
        "path": [
            {"label": "\u0393", "k": [0.0, 0.0, 0.0], "points": 20},
            {"label": "X", "k": [0.5, 0.0, 0.0], "points": 0},
        ],
        "dos_delta_ev": 0.05,
        "plot_energy_ev": [-10, 8],
        "command_timeout_seconds": 900,
        "acceptance": {},
        "convergence": [
            {"ecutwfc_ry": ecutwfc + 10, "ecutrho_ry": max(ecutrho + 80, 4 * (ecutwfc + 10))},
            {"scf_k": [1 if k == 1 else k + 2 for k in scf_k]},
        ],
        "convergence_acceptance": {},
        "launcher_limits": {"memory_mib": 2048, "workspace_mib": 1024, "wall_seconds": 3600},
    }
    validate_case(resolve_case(case_data), "full")
    case_path = Path(case_output)
    if case_path.exists() and not force:
        raise FileExistsError(
            f"Refusing to overwrite existing case file {case_path}; pass --force"
        )
    case_path.parent.mkdir(parents=True, exist_ok=True)
    dump(case_path, case_data)
    if protocol_output is not None:
        proto_path = Path(protocol_output)
        if proto_path.exists() and not force:
            raise FileExistsError(
                f"Refusing to overwrite existing protocol file {proto_path}; pass --force"
            )
        proto_path.parent.mkdir(parents=True, exist_ok=True)
        volume = float(np.linalg.det(cell))
        todo_lines = (
            [
                "- Replace placeholder SHA-256 hashes before `fetch`/`run`: "
                f"{', '.join(placeholders)}."
            ]
            if placeholders
            else ["- Pseudopotential SHA-256 hashes are populated; verify provenance."]
        )
        proto_text = "\n".join(
            [
                f"# Research Protocol: {formula} ({functional})",
                "",
                f"- **Structure source:** `{Path(structure_path).name}` ({parsed['format']})",
                f"- **Cell volume:** {volume:.4f} A^3 ({len(atoms)} atom(s))",
                f"- **Cutoffs:** `ecutwfc_ry={ecutwfc}`, `ecutrho_ry={ecutrho}` (SSSP/GBRV)",
                f"- **Sampling:** `scf_k={scf_k}`, `dos_k={dos_k}`, `nbnd={nbnd}`",
                f"- **Mode:** relax=`{relax_mode}`, spin=`{spin}`, occupations=`{occ}`",
                "",
                "## Pre-flight checklist before `plan` and `confirm`",
                *todo_lines,
                "- Review the high-symmetry k-path (`path`) for your Bravais lattice.",
                "- Add explicit physical `acceptance` and `convergence_acceptance` bounds.",
                "",
            ]
        )
        proto_path.write_text(proto_text, encoding="utf-8")
    return case_data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "fetch", "plan", "confirm", "run"))
    parser.add_argument("--structure")
    parser.add_argument("--format", choices=("auto", "cif", "poscar", "xyz"), default="auto")
    parser.add_argument("--functional", default="PBE")
    parser.add_argument("--spin", choices=("nonmagnetic", "collinear"), default="nonmagnetic")
    parser.add_argument("--occupations", choices=sorted(OCCUPATIONS))
    parser.add_argument("--relax-mode", choices=("vc-relax", "relax", "none"), default="vc-relax")
    parser.add_argument("--species", help="Comma-separated species for VASP 4 POSCAR")
    parser.add_argument("--cell", help="3 lengths (a,b,c) or 9 values for XYZ structures")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--case")
    parser.add_argument("--protocol")
    parser.add_argument("--plan")
    parser.add_argument("--confirmation")
    parser.add_argument("--expect-sha256")
    parser.add_argument("--confirmed-by")
    parser.add_argument("--pseudo-dir")
    parser.add_argument("--output")
    parser.add_argument("--profile")
    parser.add_argument("--mode", choices=("full", "scf-only"))
    parser.add_argument("--backend", choices=("simjecture", "standalone"))
    parser.add_argument("--mpi-ranks", type=int)
    parser.add_argument("--omp-threads", type=int)
    parser.add_argument("--smoke", action="store_true", default=None)
    parser.add_argument("--convergence", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument(
        "--require-confirmation",
        action="store_true",
        default=False,
        help="Require explicit SHA-256 plan and confirmation receipts before executing",
    )
    args = parser.parse_args()
    if args.action == "init":
        if not args.structure:
            parser.error("init requires --structure pointing to a CIF, POSCAR/CONTCAR, or XYZ file")
        case_out = args.case or (
            str(Path(args.output) / "case.json") if args.output else "case.json"
        )
        proto_out = args.protocol or (
            str(Path(args.output) / "PROTOCOL.md")
            if args.output
            else str(Path(case_out).with_name("PROTOCOL.md"))
        )
        species_list = (
            [s.strip() for s in args.species.split(",") if s.strip()] if args.species else None
        )
        generated = init_case_from_structure(
            args.structure,
            case_out,
            proto_out,
            fmt=args.format,
            functional=args.functional,
            spin=args.spin,
            occupations=args.occupations,
            relax_mode=args.relax_mode,
            pseudo_dir=args.pseudo_dir,
            species_override=species_list,
            cell_override=_parse_cell_arg(args.cell),
            force=args.force,
        )
        print(
            json.dumps(
                {
                    "case": str(Path(case_out)),
                    "protocol": str(Path(proto_out)),
                    "species": [s["label"] for s in generated["species"]],
                    "atoms": len(generated["atoms"]),
                    "ecutwfc_ry": generated["ecutwfc_ry"],
                    "ecutrho_ry": generated["ecutrho_ry"],
                    "nbnd": generated["nbnd"],
                },
                indent=2,
            )
        )
        return
    if args.backend is not None and args.action != "plan":
        parser.error("Execution backend is chosen during plan preview, never overridden at run")
    if args.action == "confirm":
        if not all((args.plan, args.confirmation, args.expect_sha256, args.confirmed_by)):
            parser.error("confirm requires plan, confirmation, displayed hash and user identity")
        confirm_plan(args.plan, args.confirmation, args.expect_sha256, args.confirmed_by)
        return
    if not args.case:
        parser.error("case is required")
    if args.smoke and args.mode not in (None, "scf-only"):
        parser.error("Conflicting workflow modes")
    mode = "scf-only" if args.smoke else args.mode
    planned = read_plan(args.plan) if args.action == "run" and args.plan else None
    if planned is not None and mode is None:
        mode = planned["mode"]
    cfg = load_case(args.case, args.profile, mode)
    for field in ("mpi_ranks", "omp_threads"):
        cli_value = getattr(args, field)
        if args.action == "plan":
            if cli_value is not None:
                cfg[field] = cli_value
                cfg.setdefault("_parameter_sources", {})[field] = "CLI flag"
        elif planned is not None:
            planned_val = planned["effective_case"].get(field, 1)
            if cli_value is not None and cli_value != planned_val:
                parser.error(f"{field} differs from confirmed plan; preview and reconfirm")
            if planned["parameter_sources"].get(field) == "CLI flag":
                cfg[field] = planned_val
                cfg.setdefault("_parameter_sources", {})[field] = "CLI flag"
        elif cli_value is not None:
            cfg[field] = cli_value
            cfg.setdefault("_parameter_sources", {})[field] = "CLI flag"
    if args.action == "fetch":
        if not args.pseudo_dir:
            parser.error("fetch requires pseudo-dir")
        fetch(cfg, args.pseudo_dir)
    elif args.action == "plan":
        if not args.plan or not args.protocol:
            parser.error("plan requires plan output and research protocol")
        proposed = build_plan(
            cfg,
            read_protocol(args.protocol),
            mode or "full",
            bool(args.convergence),
            backend=args.backend or "simjecture",
        )
        write_new(args.plan, proposed)
        print(json.dumps(proposed, indent=2, allow_nan=False))
    elif not args.output or not args.pseudo_dir:
        parser.error("run requires output and pseudo-dir")
    else:
        run(
            cfg,
            args.pseudo_dir,
            args.output,
            None if mode is None else mode == "scf-only",
            args.convergence,
            protocol=args.protocol,
            plan=args.plan,
            confirmation=args.confirmation,
            require_plan_confirmation=args.require_confirmation,
        )


if __name__ == "__main__":
    main()
