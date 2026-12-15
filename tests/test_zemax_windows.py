"""Comprehensive tests for Zemax OpticStudio adapter, optical physics oracles, and UI."""

from __future__ import annotations

import ast
import json
import math
import struct
import subprocess
import sys
import threading
import time
import zipfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from conjecture_solver import windows_runtime as runtime
from conjecture_solver import zemax_oracles as oracles
from conjecture_solver import zemax_windows as zemax
from conjecture_solver.agent_skills import research_skills
from conjecture_solver.web.workspace import CATALOGUE

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_png(width: int, height: int, *, extra_bytes: int = 0) -> bytes:
    """Create a minimal valid PNG header/bytes payload for stdlib bounds checks."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    header = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(ihdr))
        + b"IHDR"
        + ihdr
        + b"\x00\x00\x00\x00"
    )
    return header + (b"\x00" * extra_bytes)


def _sample_zmx_text() -> str:
    return (
        "VERS 241001 123 45678\r\n"
        "MODE SEQ\r\n"
        "NAME Fraunhofer Achromatic Doublet\r\n"
        "UNIT MM X W X CM MR CPMM\r\n"
        "ENPD 25.0\r\n"
        "GCAT SCHOTT OHARA\r\n"
        "FTYP 0 0 2 3 0 0 0\r\n"
        "XFLN 0.0 0.0\r\n"
        "YFLN 0.0 5.0\r\n"
        "FWGN 1.0 1.0\r\n"
        "PWAV 2\r\n"
        "WAVM 1 0.486133 1.0\r\n"
        "WAVM 2 0.587562 1.0\r\n"
        "WAVM 3 0.656273 1.0\r\n"
        "SURF 0\r\n"
        "  TYPE STANDARD\r\n"
        "  CURV 0.0\r\n"
        "  DISZ INFINITY\r\n"
        "SURF 1\r\n"
        "  TYPE STANDARD\r\n"
        "  STOP\r\n"
        "  CURV 0.016268098\r\n"
        "  DISZ 6.0\r\n"
        "  GLAS N-BK7 0 0 1.5168 64.17\r\n"
        "  DIAM 12.5\r\n"
        "  COAT MGF2\r\n"
        "  COMM Crown front\r\n"
        "SURF 2\r\n"
        "  TYPE STANDARD\r\n"
        "  CURV -0.022401434\r\n"
        "  DISZ 2.5\r\n"
        "  GLAS N-SF2 0 0 1.6477 33.85\r\n"
        "SURF 3\r\n"
        "  TYPE STANDARD\r\n"
        "  CURV -0.00769586\r\n"
        "  DISZ 92.5938\r\n"
        "SURF 4\r\n"
        "  TYPE STANDARD\r\n"
        "  CURV 0.0\r\n"
        "  DISZ 0.0\r\n"
    )


# ---------------------------------------------------------------------------
# 1. Optical Physics Oracles (Pass + Planted-Bug Failure Cases)
# ---------------------------------------------------------------------------


def test_oracle_1_parameter_readback_passes_and_catches_planted_drift():
    ok = oracles.check_parameter_readback(
        {"R1": 61.47, "d1": 6.0, "glass": "N-BK7"},
        {"R1": 61.47 * (1.0 + 1e-13), "d1": 6.0, "glass": "n-bk7"},
    )
    assert ok["passed"] is True
    assert ok["checked_count"] == 3

    drifted = oracles.check_parameter_readback({"R1": 61.47}, {"R1": 61.47 * (1.0 + 1e-9)})
    assert drifted["passed"] is False
    assert drifted["mismatches"][0]["parameter"] == "R1"

    bad_glass = oracles.check_parameter_readback({"glass": "N-BK7"}, {"glass": "F2"})
    assert bad_glass["passed"] is False

    bad_nan = oracles.check_parameter_readback({"R1": 10.0}, {"R1": float("nan")})
    assert bad_nan["passed"] is False

    bad_bool = oracles.check_parameter_readback({"R1": 1.0}, {"R1": True})
    assert bad_bool["passed"] is False


def test_oracle_2_paraxial_abcd_doublet_triplet_finite_and_planted_bugs():
    doublet = [
        {"radius": 61.47, "thickness": 6.0, "n": 1.5168, "is_stop": True, "semidiameter": 12.5},
        {"radius": -44.64, "thickness": 2.5, "n": 1.647689},
        {"radius": -129.94, "thickness": 0.0, "n": 1.0},
    ]
    ref = oracles.compute_paraxial_abcd(doublet, enpd=25.0)
    assert ref["symplectic_det_error"] < 1e-12
    assert 95.0 < ref["EFFL"] < 98.0
    assert 90.0 < ref["BFL"] < 95.0
    assert oracles.check_paraxial_abcd(doublet, ref)["passed"] is True

    # Finite conjugate thin biconvex lens: R1=100, R2=-100, n=1.5 -> f=100; d0=300 -> MAGN=-0.5.
    thin = [
        {"radius": 100.0, "thickness": 0.0, "n": 1.5, "is_stop": True, "semidiameter": 10.0},
        {"radius": -100.0, "thickness": 0.0, "n": 1.0},
    ]
    fin = oracles.compute_paraxial_abcd(thin, enpd=20.0, object_distance=300.0)
    assert fin["EFFL"] == pytest.approx(100.0, rel=1e-12)
    assert fin["MAGN"] == pytest.approx(-0.5, rel=1e-12)
    assert fin["petzval_radius"] == pytest.approx(-150.0, rel=1e-12)

    # Planted bug: glass fallback to wrong index or sign flip causes mismatch.
    wrong_reported = dict(ref, EFFL=ref["EFFL"] * 1.05)
    failed = oracles.check_paraxial_abcd(doublet, wrong_reported)
    assert failed["passed"] is False
    assert "EFFL" in failed["mismatches"]

    flipped = dict(ref, petzval_radius=-ref["petzval_radius"])
    assert oracles.check_paraxial_abcd(doublet, flipped)["passed"] is False


def test_oracle_3_spot_rms_consistency_passes_and_catches_errors_and_chief_mismatch():
    angles = np.linspace(0.0, 2.0 * math.pi, 16, endpoint=False)
    x = 0.25 + 0.01 * np.cos(angles)
    y = -0.10 + 0.01 * np.sin(angles)
    # Add 2 vignetted rays far away (must be excluded when vignette_codes != 0).
    x_all = np.concatenate([x, [99.0, -99.0]])
    y_all = np.concatenate([y, [99.0, -99.0]])
    vig = np.array([0] * 16 + [1, 1])

    ok = oracles.check_spot_rms_consistency(
        x_all,
        y_all,
        reported_rms_spot_radius=0.01,
        vignette_codes=vig,
        reported_geo_spot_radius=0.01,
        reported_vignetted_fraction=2 / 18,
    )
    assert ok["passed"] is True

    # Chief-ray reference mode works when chief matches centroid, fails when displaced.
    chief_ok = oracles.check_spot_rms_consistency(
        x, y, reported_rms_spot_radius=0.01, reference_mode="chief", chief_xy=(0.25, -0.10)
    )
    assert chief_ok["passed"] is True
    chief_bug = oracles.check_spot_rms_consistency(
        x, y, reported_rms_spot_radius=0.01, reference_mode="chief", chief_xy=(0.0, 0.0)
    )
    assert chief_bug["passed"] is False
    assert chief_bug["checks"]["rms_consistent"] is False

    # Planted bug: ray-trace ErrorCode != 0 on an unvignetted ray must fail.
    err_codes = np.zeros(16, dtype=int)
    err_codes[3] = 2
    err_fail = oracles.check_spot_rms_consistency(x, y, 0.01, error_codes=err_codes)
    assert err_fail["passed"] is False
    assert err_fail["checks"]["error_code_zero"] is False


def test_oracle_4_wavefront_zernike_and_marechal_strehl_pass_and_planted_bugs():
    axis = np.linspace(-1.0, 1.0, 41)
    px, py = np.meshgrid(axis, axis)
    rho = np.hypot(px, py)
    theta = np.arctan2(py, px)
    smooth = np.where(
        rho <= 1.0,
        0.03 * (2.0 * rho**2 - 1.0) + 0.025 * (6.0 * rho**4 - 6.0 * rho**2 + 1.0)
        + 0.015 * rho**2 * np.cos(2.0 * theta),
        np.nan,
    )
    valid = ~np.isnan(smooth)
    rms = float(np.std(smooth[valid]))
    pv = float(np.max(smooth[valid]) - np.min(smooth[valid]))
    strehl_m = math.exp(-((2.0 * math.pi * rms) ** 2))

    ok = oracles.check_wavefront_zernike_strehl(
        smooth, reported_rms_waves=rms, reported_pv_waves=pv, reported_strehl=strehl_m
    )
    assert ok["passed"] is True
    assert ok["fit_rel_residual"] < 1e-3

    # Planted bug 1: high-frequency phase-unwrapping discontinuity spike fails Zernike fit.
    spiked = smooth.copy()
    spiked[20, 20] += 0.5
    spike_res = oracles.check_wavefront_zernike_strehl(spiked)
    assert spike_res["passed"] is False
    assert spike_res["checks"]["zernike_fit_ok"] is False

    # Planted bug 2: inconsistent Strehl ratio vs Marechal approximation fails.
    bad_strehl = oracles.check_wavefront_zernike_strehl(smooth, reported_strehl=0.40)
    assert bad_strehl["passed"] is False
    assert bad_strehl["checks"]["strehl_consistent"] is False


def test_oracle_5_mtf_diffraction_ceiling_passes_and_catches_aliasing_and_dc_bugs():
    freqs = np.linspace(0.0, 600.0, 61)
    mtf_diff, cutoff = oracles.diffraction_mtf_circular(freqs, f_number=4.0, wavelength_um=0.55)
    assert cutoff == pytest.approx(1.0 / (0.00055 * 4.0), rel=1e-12)
    mtf_t = np.where(freqs == 0.0, 1.0, 0.90 * mtf_diff)
    mtf_s = np.where(freqs == 0.0, 1.0, 0.95 * mtf_diff)

    ok = oracles.check_mtf_diffraction_bounds(
        freqs,
        mtf_t,
        mtf_s,
        f_number=4.0,
        wavelength_um=0.55,
        huygens_tangential=mtf_t * 0.995,
        huygens_sagittal=mtf_s * 0.995,
    )
    assert ok["passed"] is True

    # Planted bug 1: aliased FFT MTF exceeds circular-aperture diffraction limit.
    aliased = mtf_diff + 0.05
    aliased[0] = 1.0
    alias_res = oracles.check_mtf_diffraction_bounds(
        freqs, aliased, mtf_s, f_number=4.0, wavelength_um=0.55
    )
    assert alias_res["passed"] is False
    assert alias_res["checks"]["below_diffraction_ceiling"] is False

    # Planted bug 2: MTF(0) != 1.0.
    bad_dc = mtf_t.copy()
    bad_dc[0] = 0.92
    assert oracles.check_mtf_diffraction_bounds(
        freqs, bad_dc, mtf_s, f_number=4.0, wavelength_um=0.55
    )["checks"]["dc_unity"] is False

    # Planted bug 3: FFT vs Huygens discrepancy exceeds tolerance.
    bad_huy = oracles.check_mtf_diffraction_bounds(
        freqs,
        mtf_t,
        mtf_s,
        f_number=4.0,
        wavelength_um=0.55,
        huygens_tangential=mtf_t * 0.5,
        huygens_sagittal=mtf_s,
    )
    assert bad_huy["passed"] is False
    assert bad_huy["checks"]["huygens_consistent"] is False


def test_oracle_6_energy_polarization_and_optics_prt_crosscheck_pass_and_fail(tmp_path):
    ar = oracles.abeles_thin_film_rt([(1.38, 106.4)], 1.0, 1.5168, 587.56, polarization="p")
    assert ar["R"] + ar["T"] == pytest.approx(1.0, abs=1e-12)
    # 0-layer Abeles TMM must match exact Fresnel (rs, rp, ts, tp) for both dielectrics and metals.
    for n_sub in (1.5168 + 0.0j, 2.87 + 6.62j):
        for deg in (0.0, 30.0, 45.0, 65.0):
            rad = math.radians(deg)
            rs_f, rp_f, ts_f, tp_f = oracles.fresnel_coefficients(1.0 + 0.0j, n_sub, rad)
            ab_s = oracles.abeles_thin_film_rt(
                [], 1.0, n_sub, 587.56, theta_i_rad=rad, polarization="s"
            )
            ab_p = oracles.abeles_thin_film_rt(
                [], 1.0, n_sub, 587.56, theta_i_rad=rad, polarization="p"
            )
            assert ab_s["r"] == pytest.approx(rs_f, abs=1e-12)
            assert ab_p["r"] == pytest.approx(rp_f, abs=1e-12)
            assert ab_s["t"] == pytest.approx(ts_f, abs=1e-12)
            assert ab_p["t"] == pytest.approx(tp_f, abs=1e-12)
            m_fresnel = oracles.jones_to_mueller(np.diag([rs_f, rp_f]))
            m_abeles = oracles.jones_to_mueller(np.diag([ab_s["r"], ab_p["r"]]))
            assert np.allclose(m_fresnel, m_abeles, atol=1e-12)
    rs, rp, _, _ = oracles.fresnel_coefficients(1.0 + 0.0j, 2.87 + 6.62j, math.radians(45.0))
    m_metal = oracles.jones_to_mueller(np.diag([rs, rp]))

    ok = oracles.check_energy_and_polarization(
        sequential_rt=[{"R": ar["R"], "T": ar["T"]}],
        nsc_flux={
            "source_flux": 50.0,
            "detector_flux": 48.0,
            "samples": [{"n_rays": 10000, "std": 0.04}, {"n_rays": 40000, "std": 0.02}],
        },
        mueller_matrices=[m_metal],
        stokes_vectors=[[1.0, 0.5, -0.5, 0.5]],
    )
    assert ok["passed"] is True

    # Planted bug 1: non-passive gain coating (R + T > 1).
    gain = oracles.check_energy_and_polarization(sequential_rt=[{"R": 0.6, "T": 0.5}])
    assert gain["passed"] is False
    assert gain["checks"]["sequential_rt_passive"] is False

    # Planted bug 2: NSC detector exceeds source flux & wrong shot-noise scaling.
    bad_nsc = oracles.check_energy_and_polarization(
        nsc_flux={
            "source_flux": 10.0,
            "detector_flux": 10.5,
            "samples": [{"n_rays": 10000, "std": 0.04}, {"n_rays": 40000, "std": 0.04}],
        }
    )
    assert bad_nsc["checks"]["nsc_flux_passive"] is False
    assert bad_nsc["checks"]["nsc_shot_noise_scaling"] is False

    # Planted bug 3: non-PSD Mueller matrix (negative Cloude eigenvalue) & unphysical Stokes.
    bad_m = np.diag([1.0, 1.0, 1.0, -1.0])  # Cloude coherency has negative eigenvalue!
    bad_pol = oracles.check_energy_and_polarization(
        mueller_matrices=[bad_m], stokes_vectors=[[1.0, 0.9, 0.9, 0.0]]
    )
    assert bad_pol["checks"]["cloude_mueller_physical"] is False
    assert bad_pol["checks"]["stokes_physical"] is False

    # Cross-check with optics-prt-1.0 passes on match, fails on discrepancy.
    assert oracles.crosscheck_with_optics_prt(
        {"R": ar["R"], "mueller": m_metal}, {"R": ar["R"], "mueller": m_metal}
    )["passed"] is True
    assert oracles.crosscheck_with_optics_prt(
        {"R": ar["R"], "mueller": m_metal}, {"R": ar["R"] + 0.02, "mueller": m_metal}
    )["passed"] is False

    # Sealed job directory verification checks results.json SHA-256 before running oracles.
    job = tmp_path / "sealed_job"
    job.mkdir()
    results_payload = {
        "parameter_readback": [
            {"surface": 1, "field": "thickness", "requested": 6.0, "actual": 6.0}
        ],
        "energy_polarization_verification": {"stokes_vectors": [[1.0, 0.3, 0.4, 0.0]]},
    }
    runtime.write(job / "results.json", results_payload)
    runtime.write(
        job / "state.json",
        {"status": "succeeded", "results_sha256": runtime.sha(job / "results.json")},
    )
    verified = oracles.verify_zemax_job_results(job)
    assert verified["passed"] is True and verified["receipt_sha256_verified"] is True

    # Tampering with results.json after sealing is rejected before oracle evaluation.
    (job / "results.json").write_text('{"parameter_readback": []}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        oracles.verify_zemax_job_results(job)


# ---------------------------------------------------------------------------
# 2. Offline UTF-16LE / ANSI .zmx and .zar Inspection (Zero License Cost)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("encoding", "prefix"),
    [
        ("utf-16-le", b"\xff\xfe"),
        ("utf-16-le", b""),
        ("utf-8", b""),
        ("cp1252", b""),
    ],
)
def test_offline_zmx_inspect_parses_utf16le_and_ansi_without_license(tmp_path, encoding, prefix):
    zmx_path = tmp_path / "doublet.zmx"
    zmx_path.write_bytes(prefix + _sample_zmx_text().encode(encoding))

    inspected = zemax.inspect_project("C:/Unused/OpticStudio", str(zmx_path))
    assert inspected["mode"] == "offline"
    assert inspected["license_consumed"] is False
    assert inspected["application_started"] is False
    summary = inspected["summary"]
    assert summary["format"] == "zmx"
    assert summary["lens_units"] == "MM"
    assert summary["mode"] == "SEQ"
    assert summary["aperture"] == {"type": "ENPD", "value": 25.0}
    assert summary["glass_catalogs"] == ["SCHOTT", "OHARA"]
    assert summary["stop_surface"] == 1
    assert summary["surface_count"] == 5
    assert summary["materials"] == ["N-BK7", "N-SF2"]
    assert len(summary["wavelengths_um"]) == 3
    assert summary["surfaces"][1]["radius"] == pytest.approx(1.0 / 0.016268098, rel=1e-6)
    assert summary["surfaces"][1]["coating"] == "MGF2"


def test_offline_zar_zip_and_native_binary_inspect_consume_zero_license(tmp_path):
    # 1) ZIP-backed .zar archive containing UTF-16LE .zmx + .agf + COATING.DAT.
    zip_zar = tmp_path / "doublet_zip.zar"
    with zipfile.ZipFile(zip_zar, "w") as zf:
        zf.writestr("doublet.zmx", b"\xff\xfe" + _sample_zmx_text().encode("utf-16-le"))
        zf.writestr("CUSTOM.AGF", "NM MYGLASS 1 0 1.6 40.0\n")
        zf.writestr("COATING.DAT", "COAT MGF2\n")
    res_zip = zemax.inspect_project("C:/Unused", str(zip_zar))
    assert res_zip["license_consumed"] is False
    assert res_zip["summary"]["container"] == "zip-zar"
    assert "CUSTOM.AGF" in res_zip["summary"]["embedded_files"]
    assert res_zip["summary"]["prescription"]["materials"] == ["N-BK7", "N-SF2"]

    # 2) Native binary .zar header with embedded UTF-16LE .zmx payload and filename strings.
    native_zar = tmp_path / "doublet_native.zar"
    blob = (
        b"ZAR\x00\x01\x00doublet.zmx\x00CUSTOM.AGF\x00"
        + _sample_zmx_text().encode("utf-16-le")
        + b"\x00\x00\x00\x00"
    )
    native_zar.write_bytes(blob)
    res_native = zemax.inspect_project("C:/Unused", str(native_zar))
    assert res_native["summary"]["container"] == "binary-zar"
    assert "CUSTOM.AGF" in res_native["summary"]["embedded_files"]
    assert res_native["summary"]["prescription"]["surface_count"] == 5

    # 3) Binary .zos returns metadata without launching OpticStudio.
    zos_path = tmp_path / "lens.zos"
    zos_path.write_bytes(b"ZOSBINARYHEADER\x00\x01\x02")
    res_zos = zemax.inspect_project("C:/Unused", str(zos_path))
    assert res_zos["summary"]["format"] == "zos" and res_zos["license_consumed"] is False


def test_interactive_extension_inspect_connects_read_only(monkeypatch):
    events = []
    system = SimpleNamespace(
        SystemFile=r"C:\work\doublet.zos",
        SystemName="Doublet",
        Mode="Sequential",
        LDE=SimpleNamespace(NumberOfSurfaces=5),
    )
    app = SimpleNamespace(
        OpticStudioVersion="2024 R2.00",
        LicenseStatus="Valid",
        IsValidLicenseForAPI=True,
        PrimarySystem=system,
    )

    class FakeConn:
        def ConnectAsExtension(self, instance_id):
            events.append(("connect_ext", instance_id))
            return app

        def CloseApplication(self):
            events.append(("close_ext",))

    monkeypatch.setattr(zemax, "suppress_windows_error_dialogs", lambda: 0)
    monkeypatch.setattr(zemax, "init_com_sta", lambda: events.append(("sta_init",)) or 0)
    monkeypatch.setattr(zemax, "uninit_com_sta", lambda: events.append(("sta_uninit",)))
    monkeypatch.setattr(
        zemax, "load_zosapi", lambda _inst: SimpleNamespace(ZOSAPI_Connection=FakeConn)
    )

    out = zemax.inspect_project("C:/OpticStudio", extension=True)
    assert out["mode"] == "interactive_extension"
    assert out["session_owned"] is False and out["model_modified"] is False
    assert out["surface_count"] == 5
    assert events == [("sta_init",), ("connect_ext", 0), ("close_ext",), ("sta_uninit",)]


# ---------------------------------------------------------------------------
# 3. Mock COM STA, .NET 4.8, License Contention, and Graceful Close
# ---------------------------------------------------------------------------


def _make_fake_installation(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / zemax.EXECUTABLE_NAME).write_bytes(b"MZ")
    for dll in zemax.REQUIRED_DLLS:
        (root / dll).write_bytes(b"DLL")
    return root


def test_zemax_check_loads_netfx_without_consuming_license(tmp_path, monkeypatch):
    inst = _make_fake_installation(tmp_path / "OpticStudio2024")
    loaded = []
    fake_pythonnet = SimpleNamespace(__version__="3.0.4", load=lambda rt: loaded.append(rt))
    monkeypatch.setattr(zemax.sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "pythonnet", fake_pythonnet)

    info = zemax.check(str(inst))
    assert loaded == ["netfx"]
    assert info["interfaces_loaded"] is True
    assert info["pythonnet_runtime"] == "netfx"
    assert info["license_consumed"] is False
    assert info["application_started"] is False

    # Missing required DLL is rejected explicitly.
    (inst / "ZOSAPI_Interfaces.dll").unlink()
    with pytest.raises(ValueError, match="ZOSAPI_Interfaces.dll"):
        zemax.check(str(inst))


def test_com_sta_handles_s_ok_s_false_and_rejects_rpc_e_changed_mode(monkeypatch):
    results = iter([0x00000000, 0x00000001, -2147417850])  # S_OK, S_FALSE, RPC_E_CHANGED_MODE
    calls = []

    class FakeOle32:
        def __init__(self):
            def co_init(reserved, flags):
                calls.append((reserved, flags))
                return next(results)

            self.CoInitializeEx = co_init

    monkeypatch.setattr(zemax.sys, "platform", "win32")
    monkeypatch.setattr(zemax.ctypes, "WinDLL", lambda *_a, **_kw: FakeOle32(), raising=False)

    assert zemax.init_com_sta() == zemax.S_OK
    assert zemax.init_com_sta() == zemax.S_FALSE
    with pytest.raises(RuntimeError, match="RPC_E_CHANGED_MODE"):
        zemax.init_com_sta()
    assert all(flags == zemax.COINIT_APARTMENTTHREADED for _, flags in calls)


def test_load_zosapi_pins_installation_and_rejects_mismatched_registry_path(tmp_path, monkeypatch):
    inst = _make_fake_installation(tmp_path / "OpticStudio2024")
    other = _make_fake_installation(tmp_path / "OpticStudio2025")
    refs = []
    init_args = []
    bound = [str(inst)]

    fake_pythonnet = SimpleNamespace(load=lambda rt: refs.append(("load", rt)))
    fake_clr = SimpleNamespace(AddReference=lambda path: refs.append(("ref", Path(path).name)))
    fake_helper = SimpleNamespace(
        ZOSAPI_Initializer=SimpleNamespace(
            Initialize=lambda path: init_args.append(path) or True,
            GetZemaxDirectory=lambda: bound[0],
        )
    )
    fake_zosapi = SimpleNamespace(ZOSAPI_Connection=object)

    monkeypatch.setattr(zemax.sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "pythonnet", fake_pythonnet)
    monkeypatch.setitem(sys.modules, "clr", fake_clr)
    monkeypatch.setitem(sys.modules, "ZOSAPI_NetHelper", fake_helper)
    monkeypatch.setitem(sys.modules, "ZOSAPI", fake_zosapi)

    loaded = zemax.load_zosapi(str(inst))
    assert loaded is fake_zosapi
    assert init_args == [str(inst)]
    assert ("load", "netfx") in refs
    assert ("ref", "ZOSAPI_NetHelper.dll") in refs
    assert ("ref", "ZOSAPI.dll") in refs
    assert ("ref", "ZOSAPI_Interfaces.dll") in refs

    # Registry binding to a different OpticStudio version must be rejected.
    bound[0] = str(other)
    with pytest.raises(RuntimeError, match="different OpticStudio installation"):
        zemax.load_zosapi(str(inst))


def test_license_diagnostics_permanent_fail_fast_vs_flexnet_contention_retry(tmp_path, monkeypatch):
    job = tmp_path / "job"
    job.mkdir()
    inst = _make_fake_installation(tmp_path / "OpticStudio")
    claimed = []
    closed = []
    context = {
        "begin_external_activation": lambda exe: time.time(),
        "claim_process": lambda pid, start, exe: claimed.append(pid),
        "stop_requested": lambda: False,
    }
    monkeypatch.setattr(zemax.time, "sleep", lambda _: None)

    # 1) Permanent license failure (Standard tier) fails fast on attempt 1.
    perm_app = SimpleNamespace(
        ProcessID=501, IsValidLicenseForAPI=False, LicenseStatus="Standard_NotLicensedForAPI"
    )

    class PermConn:
        def CreateNewApplication(self):
            return perm_app

        def CloseApplication(self):
            closed.append("perm")

    with pytest.raises(zemax.ZemaxLicensePermanentError, match="Enterprise"):
        zemax.connect_standalone(
            SimpleNamespace(ZOSAPI_Connection=PermConn), str(inst), job, context
        )
    assert claimed == [501] and closed == ["perm"]

    # 2) Transient FlexNet seat contention retries with stage="license_wait" and succeeds.
    states = iter(
        [
            SimpleNamespace(
                ProcessID=601, IsValidLicenseForAPI=False, LicenseStatus="All_Seats_In_Use"
            ),
            SimpleNamespace(
                ProcessID=602, IsValidLicenseForAPI=False, LicenseStatus="FlexNet_Busy"
            ),
            SimpleNamespace(
                ProcessID=603,
                IsValidLicenseForAPI=True,
                LicenseStatus="Valid",
                OpticStudioVersion="2024 R2",
            ),
        ]
    )

    class RetryConn:
        def CreateNewApplication(self):
            return next(states)

        def CloseApplication(self):
            closed.append("retry")

    conn, app, proc = zemax.connect_standalone(
        SimpleNamespace(ZOSAPI_Connection=RetryConn),
        str(inst),
        job,
        context,
        license_wait_timeout=30.0,
    )
    assert app.ProcessID == 603 and proc["attempts"] == 3
    assert closed.count("retry") == 2
    assert runtime.read(job / "zemax-process.json")["pid"] == 603
    assert zemax.close_application_gracefully(conn, close_timeout=2.0)["closed_cleanly"] is True

    # 3) Hung CloseApplication() is bounded by daemon watchdog without blocking forever.
    blocker = threading.Event()
    hung = SimpleNamespace(CloseApplication=lambda: blocker.wait(timeout=10.0))
    status = zemax.close_application_gracefully(hung, close_timeout=0.1)
    blocker.set()
    assert status["closed_cleanly"] is False and status["timed_out"] is True


# ---------------------------------------------------------------------------
# 4. Execute Pipeline: Text Transcoding, PNG Bounds, .ZRD Isolation, Scripts
# ---------------------------------------------------------------------------


def test_zemax_execute_sequential_analyze_transcodes_validates_png_and_isolates_zrd(
    tmp_path, monkeypatch
):
    job = tmp_path / "job"
    (job / "work/extra").mkdir(parents=True)
    (job / "work/project.zmx").write_bytes(b"\xff\xfe" + _sample_zmx_text().encode("utf-16-le"))
    (job / "work/extra/custom.agf").write_text("NM TEST 1 0 1.5 50\n", encoding="utf-8")
    (job / "work/extra/preset.cfg").write_bytes(b"\x00CFGDATA")
    # Stray multi-GB-style .ZRD left in work/ must be isolated to scratch/.
    (job / "work/stray.ZRD").write_bytes(b"RAW_RAY_DATABASE")

    surfaces = {1: SimpleNamespace(Radius=61.47, Thickness=5.0, Conic=0.0, Material="N-BK7")}
    events = []

    class FakeResults:
        def GetTextFile(self, path):
            Path(path).write_bytes(b"\xff\xfe" + "RMS Spot: 0.0042 mm\r\n".encode("utf-16-le"))

        def ToDict(self):
            return {"rms_spot_mm": 0.0042, "rows": [{"field": 1, "rms_mm": 0.0042}]}

    class FakeWindow:
        def ApplyAndWaitForCompletion(self):
            events.append("apply")

        def GetResults(self):
            return FakeResults()

        def ExportImage(self, path):
            Path(path).write_bytes(_make_png(640, 480))

        def Close(self):
            events.append("close_window")

    system = SimpleNamespace(
        SystemData=SimpleNamespace(Units=SimpleNamespace(LensUnits="Millimeters")),
        LDE=SimpleNamespace(
            GetSurfaceAt=lambda idx: surfaces.get(idx),
            GetFirstOrderData=lambda: {"EFFL": 96.62, "BFL": 92.59, "WFNO": 3.86},
        ),
        Analyses=SimpleNamespace(New_StandardSpot=lambda: FakeWindow()),
        LoadFile=lambda path, save_if_needed: events.append(("load", Path(path).name)) or True,
    )
    app = SimpleNamespace(
        ProcessID=900,
        IsValidLicenseForAPI=True,
        LicenseStatus="Valid",
        OpticStudioVersion="2024 R2",
        PrimarySystem=system,
    )
    conn = SimpleNamespace(
        CreateNewApplication=lambda: app,
        CloseApplication=lambda: events.append("close_app"),
    )
    monkeypatch.setattr(zemax, "suppress_windows_error_dialogs", lambda: 0)
    monkeypatch.setattr(zemax, "init_com_sta", lambda: 0)
    monkeypatch.setattr(zemax, "uninit_com_sta", lambda: events.append("uninit_sta"))
    monkeypatch.setattr(
        zemax, "load_zosapi", lambda _: SimpleNamespace(ZOSAPI_Connection=lambda: conn)
    )

    request = {
        "application": "zemax",
        "installation": "C:/OpticStudio",
        "operation": "sequential.analyze",
        "inputs": {
            "inputs/project.zmx": "a" * 64,
            "inputs/extra/custom.agf": "b" * 64,
            "inputs/extra/preset.cfg": "c" * 64,
        },
        "arguments": {
            "lens_units": "MM",
            "parameters": [{"surface": 1, "field": "thickness", "value": 6.0}],
            "analyses": ["paraxial", "spot_diagram"],
            "exports": ["json", "csv", "png"],
        },
    }
    zemax.validate(request["operation"], request["arguments"], request["inputs"])
    context = {
        "begin_external_activation": lambda exe: time.time(),
        "claim_process": lambda pid, start, exe: events.append(("claim", pid)),
        "stop_requested": lambda: False,
    }
    result = zemax.execute(job, request, context)

    assert surfaces[1].Thickness == 6.0
    assert result["parameter_readback"][0]["actual"] == 6.0
    assert result["analyses"]["paraxial"]["EFFL"] == pytest.approx(96.62)
    assert (job / "work/spot_diagram.txt").read_text(encoding="utf-8") == "RMS Spot: 0.0042 mm\n"
    assert (job / "work/spot_diagram.csv").is_file()
    assert result["analyses"]["spot_diagram"]["png_meta"]["width"] == 640
    assert result["isolated_zrd_files"] == ["stray.ZRD"]
    assert not (job / "work/stray.ZRD").exists()
    assert (job / "scratch/stray.ZRD").is_file()
    assert (job / "work/project.CFG").is_file()
    assert runtime.read(job / "zemax-close.json")["closed_cleanly"] is True
    assert runtime.read(job / "stage.json")["stage"] == "closing"
    assert "close_app" in events and events[-1] == "uninit_sta"


def test_png_bounds_and_zrd_retain_and_input_validation(tmp_path):
    ok_png = tmp_path / "ok.png"
    ok_png.write_bytes(_make_png(2048, 2048))
    assert zemax.validate_png_artifact(ok_png)["width"] == 2048

    wide_png = tmp_path / "wide.png"
    wide_png.write_bytes(_make_png(2049, 100))
    with pytest.raises(ValueError, match="exceed limit"):
        zemax.validate_png_artifact(wide_png)

    big_png = tmp_path / "big.png"
    big_png.write_bytes(_make_png(100, 100, extra_bytes=zemax.MAX_PNG_BYTES))
    with pytest.raises(ValueError, match="byte limit"):
        zemax.validate_png_artifact(big_png)

    # retain_zrd=True keeps .ZRD inside work/.
    wdir, sdir = tmp_path / "w", tmp_path / "s"
    wdir.mkdir()
    (wdir / "trace.zrd").write_bytes(b"RAY")
    assert zemax.isolate_zrd_files(wdir, sdir, retain_zrd=True) == []
    assert (wdir / "trace.zrd").is_file()

    # input_sources rejects unsafe extra filenames & unsupported project suffixes.
    bad_proj = tmp_path / "model.sldprt"
    bad_proj.write_bytes(b"x")
    with pytest.raises(ValueError, match=r"\.zar, \.zos, or \.zmx"):
        zemax.input_sources(bad_proj)
    good_proj = tmp_path / "lens.zar"
    good_proj.write_bytes(b"ZAR")
    agf = tmp_path / "GLASS.AGF"
    agf.write_text("NM X\n", encoding="utf-8")
    staged = zemax.input_sources(good_proj, extra_inputs=[agf])
    assert set(staged) == {"inputs/project.zar", "inputs/extra/GLASS.AGF"}


def test_zemax_project_python_bom_script_and_seat_pool_locking(tmp_path, monkeypatch):
    # 1) project.python receives owned ZOS-API handles and scratch_directory.
    job = tmp_path / "py_job"
    (job / "work").mkdir(parents=True)
    (job / "inputs").mkdir()
    (job / "work/project.zar").write_bytes(b"ZAR")
    script = job / "inputs/automation.py"
    script.write_bytes(
        b"\xef\xbb\xbf"
        b"(scratch_directory / 'temp.zrd').write_bytes(b'big')\n"
        b"result = {'effl': parameters['target_f'], 'has_sys': TheSystem is not None}\n"
    )
    saved = []
    system = SimpleNamespace(
        LoadFile=lambda *a: True,
        Save=lambda: saved.append(True),
    )
    app = SimpleNamespace(
        ProcessID=905,
        IsValidLicenseForAPI=True,
        LicenseStatus="Valid",
        OpticStudioVersion="2025 R1",
        PrimarySystem=system,
    )
    conn = SimpleNamespace(CreateNewApplication=lambda: app, CloseApplication=lambda: None)
    monkeypatch.setattr(zemax, "suppress_windows_error_dialogs", lambda: 0)
    monkeypatch.setattr(zemax, "init_com_sta", lambda: 0)
    monkeypatch.setattr(zemax, "uninit_com_sta", lambda: None)
    monkeypatch.setattr(
        zemax, "load_zosapi", lambda _: SimpleNamespace(ZOSAPI_Connection=lambda: conn)
    )
    request = {
        "application": "zemax",
        "installation": "C:/OpticStudio",
        "operation": "project.python",
        "inputs": {"inputs/project.zar": "a" * 64, "inputs/automation.py": "b" * 64},
        "arguments": {"parameters": {"target_f": 100.0}, "script": "inputs/automation.py"},
    }
    zemax.validate(request["operation"], request["arguments"], request["inputs"])
    out = zemax.execute(
        job,
        request,
        {
            "begin_external_activation": lambda exe: time.time(),
            "claim_process": lambda *a: None,
            "stop_requested": lambda: False,
        },
    )
    assert out["script_result"] == {"effl": 100.0, "has_sys": True}
    assert saved == [True] and (job / "scratch/temp.zrd").is_file()

    # 2) Seat-pool locking respects SIMJECTURE_ZEMAX_MAX_SEATS and falls back past busy slots.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.delenv("SIMJECTURE_ZEMAX_MAX_SEATS", raising=False)
    assert runtime.adapter_lock_scope(zemax) == "seat-pool"
    assert runtime.adapter_max_seats(zemax, "zemax") == 1
    _, paths_1 = runtime.lock_candidates(
        "zemax", "C:/Zemax2024", lock_scope="seat-pool", max_seats=1
    )
    _, paths_other = runtime.lock_candidates(
        "zemax", "C:/Zemax2025", lock_scope="seat-pool", max_seats=1
    )
    assert paths_1 == paths_other and paths_1[0].name == "seat-0.lock"

    monkeypatch.setenv("SIMJECTURE_ZEMAX_MAX_SEATS", "3")
    assert runtime.adapter_max_seats(zemax, "zemax") == 3
    locks_dir, paths_3 = runtime.lock_candidates(
        "zemax", "C:/Zemax2024", lock_scope="seat-pool", max_seats=3
    )
    locks_dir.mkdir(parents=True, exist_ok=True)
    assert [p.name for p in paths_3] == ["seat-0.lock", "seat-1.lock", "seat-2.lock"]

    def seat0_busy(handle):
        if Path(handle.name).name == "seat-0.lock":
            raise OSError("seat-0 busy")

    with ExitStack() as stack:
        acquired = runtime.acquire_lock_slot(
            stack,
            paths_3,
            lambda *a, **kw: None,
            job,
            {},
            time.monotonic() + 5,
            try_lock=seat0_busy,
        )
        assert acquired is not None and acquired[0] == 1 and acquired[1].name == "seat-1.lock"

    monkeypatch.setenv("SIMJECTURE_ZEMAX_MAX_SEATS", "0")
    with pytest.raises(ValueError, match="SIMJECTURE_ZEMAX_MAX_SEATS"):
        runtime.adapter_max_seats(zemax, "zemax")


def test_doublet_preflight_skill_ui_gitattributes_and_python39_ast(tmp_path):
    # 1) Execute doublet_preflight.py end-to-end and verify all optical checks pass.
    out_json = tmp_path / "doublet_preflight.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "skills/zemax-opticstudio/examples/doublet_preflight.py"),
            str(out_json),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert proc.returncode == 0
    assert all(payload["preflight_checks"].values())
    assert payload["metrics"]["mgf2_ar_rt_conservation_err"] < 1e-12

    # 2) Skill discovery, Web UI Connected tools catalogue, and i18n alignment.
    skills = research_skills()
    assert "zemax-opticstudio" in skills
    skill_doc = skills.read("zemax-opticstudio", "SKILL.md", max_chars=32000)
    assert "references/zos-api-windows.md" in skill_doc["resources"]
    catalogue_ids = {row[0] for row in CATALOGUE}
    assert {"cst", "solidworks", "zemax"}.issubset(catalogue_ids)

    # 3) .gitattributes protects UTF-16LE .zmx and binary .zos/.zar/.cfg/.zrd under autocrlf=true.
    repo = tmp_path / "git_attr_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitattributes").write_bytes((REPO_ROOT / ".gitattributes").read_bytes())
    samples = {
        "lens.zmx": b"\xff\xfe" + "VERS 24\r\nMODE SEQ\r\n".encode("utf-16-le"),
        "lens.zos": b"ZOS\r\n\x00\x01\r\n",
        "lens.zar": b"ZAR\r\n\x00\x02\r\n",
        "lens.cfg": b"CFG\r\n\x00\x03\r\n",
        "trace.zrd": b"ZRD\r\n\x00\x04\r\n",
    }
    for fname, raw in samples.items():
        (repo / fname).write_bytes(raw)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "core.autocrlf=true", "add", ".gitattributes", *samples],
        check=True,
    )
    checkout = tmp_path / "git_attr_out"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "core.autocrlf=true",
            "checkout-index",
            "--all",
            f"--prefix={checkout}/",
        ],
        check=True,
    )
    for fname, raw in samples.items():
        assert (checkout / fname).read_bytes() == raw

    # 4) Python 3.9 syntax compatibility on all Windows runtime/adapter scripts.
    py39_files = (
        "src/conjecture_solver/windows_runtime.py",
        "src/conjecture_solver/cst_windows.py",
        "src/conjecture_solver/solidworks_windows.py",
        "src/conjecture_solver/zemax_windows.py",
        "scripts/check_cst_windows.py",
    )
    for rel in py39_files:
        source = (REPO_ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel, feature_version=(3, 9))
        # Also guard against Python 3.10+ runtime `isinstance(x, A | B)` expressions.
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("isinstance", "issubclass")
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.BinOp)
                and isinstance(node.args[1].op, ast.BitOr)
            ):
                raise AssertionError(
                    f"Python 3.10+ union in {node.func.id}() in {rel}:{node.lineno}"
                )


# ---------------------------------------------------------------------------
# 5. QA Adversarial Regression Tests (Units, License, 6-Tuple, Batch, SHA, Hygiene)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_unit", ["Millimeters", "Centimeters", "Inches", "0", "1", "2"])
def test_lens_units_exact_token_guard_rejects_millimeters_when_meters_expected(bad_unit):
    sys_bad = SimpleNamespace(
        SystemData=SimpleNamespace(Units=SimpleNamespace(LensUnits=bad_unit)),
        LDE=SimpleNamespace(GetSurfaceAt=lambda _: None),
    )
    with pytest.raises(ValueError, match="lens units mismatch"):
        zemax.apply_and_verify_parameters(sys_bad, [], expected_lens_units="M")


@pytest.mark.parametrize("good_unit", ["Meters", "ZemaxSystemUnits.Meters", "M", "3", 3])
def test_lens_units_exact_token_guard_accepts_valid_meter_spellings(good_unit):
    sys_ok = SimpleNamespace(
        SystemData=SimpleNamespace(Units=SimpleNamespace(LensUnits=good_unit)),
        LDE=SimpleNamespace(GetSurfaceAt=lambda _: None),
    )
    assert zemax.apply_and_verify_parameters(sys_ok, [], expected_lens_units="M") == []


def test_license_classification_permanent_disqualifiers_beat_floating_and_flexnet():
    for permanent_msg in (
        "Expired floating license",
        "Standard floating license - not licensed for API",
        "Invalid FlexNet license",
        "Professional FlexNet seat - API disabled",
    ):
        assert zemax.classify_license_status(False, permanent_msg) == "permanent", permanent_msg

    for transient_msg in (
        "All_Seats_In_Use",
        "FlexNet_Busy",
        "Floating_Busy",
        "No license available on server",
    ):
        assert zemax.classify_license_status(False, transient_msg) == "transient", transient_msg


def test_extract_paraxial_data_handles_real_zosapi_5arg_6tuple_signature():
    received_args = []

    def get_first_order(efl, para_wfno, real_wfno, img_h, mag):
        received_args.append((efl, para_wfno, real_wfno, img_h, mag))
        return (True, 96.62, 3.86, 3.88, 8.5, 0.0)

    system = SimpleNamespace(LDE=SimpleNamespace(GetFirstOrderData=get_first_order))
    data = zemax._extract_paraxial_data(system)
    assert received_args == [(0.0, 0.0, 0.0, 0.0, 0.0)]
    assert data == {
        "EFFL": 96.62,
        "paraxial_WFNO": 3.86,
        "WFNO": 3.88,
        "paraxial_image_height": 8.5,
        "MAGN": 0.0,
    }

    failing_sys = SimpleNamespace(
        LDE=SimpleNamespace(GetFirstOrderData=lambda *a: (False, 0.0, 0.0, 0.0, 0.0, 0.0))
    )
    with pytest.raises(RuntimeError, match="returned False"):
        zemax._extract_paraxial_data(failing_sys)


@pytest.mark.parametrize("bad_sha", [None, "", "deadbeef", "g" * 64])
def test_verify_zemax_job_results_requires_valid_results_sha256_in_state(tmp_path, bad_sha):
    job = tmp_path / "job"
    job.mkdir()
    runtime.write(
        job / "results.json",
        {"energy_polarization_verification": {"stokes_vectors": [[1.0, 0.0, 0.0, 0.0]]}},
    )
    state = {"status": "succeeded"}
    if bad_sha is not None:
        state["results_sha256"] = bad_sha
    runtime.write(job / "state.json", state)
    with pytest.raises(ValueError, match="Missing or invalid results_sha256"):
        oracles.verify_zemax_job_results(job)


def test_execute_batch_ray_trace_runs_zosapi_tool_and_feeds_spot_oracle(tmp_path, monkeypatch):
    job = tmp_path / "batch_job"
    (job / "work").mkdir(parents=True)
    (job / "work/project.zmx").write_bytes(b"\xff\xfe" + _sample_zmx_text().encode("utf-16-le"))
    tool_events = []

    class FakeNormUnpol:
        def __init__(self):
            self.rays = []
            self.idx = 0

        def AddRay(self, wave, hx, hy, px, py, opd_mode):
            self.rays.append((px, py))

        def StartReadingResults(self):
            self.idx = 0

        def ReadNextResult(self, *out_args):
            assert len(out_args) == 14
            if self.idx >= len(self.rays):
                return (False,) + (0,) * 14
            px, py = self.rays[self.idx]
            self.idx += 1
            return (True, self.idx, 0, 0, 0.005 * px, 0.005 * py, 0.0, 0, 0, 1, 0, 0, 1, 0.01, 1.0)

    class FakeBatchTool:
        def CreateNormUnpol(self, count, ray_type, to_surface):
            tool_events.append(("create", count, to_surface))
            self.reader = FakeNormUnpol()
            return self.reader

        def RunAndWaitForCompletion(self):
            tool_events.append(("run",))

        def Close(self):
            tool_events.append(("close",))

    system = SimpleNamespace(
        LDE=SimpleNamespace(NumberOfSurfaces=5, GetSurfaceAt=lambda _: None),
        Tools=SimpleNamespace(OpenBatchRayTrace=lambda: FakeBatchTool()),
        LoadFile=lambda *a: True,
    )
    app = SimpleNamespace(
        ProcessID=910,
        IsValidLicenseForAPI=True,
        LicenseStatus="Valid",
        OpticStudioVersion="2025 R1",
        PrimarySystem=system,
    )
    conn = SimpleNamespace(CreateNewApplication=lambda: app, CloseApplication=lambda: None)
    zosapi = SimpleNamespace(
        ZOSAPI_Connection=lambda: conn,
        Tools=SimpleNamespace(
            RayTrace=SimpleNamespace(
                RaysType=SimpleNamespace(Real=0), OPDMode=SimpleNamespace(None_=0)
            )
        ),
    )
    monkeypatch.setattr(zemax, "suppress_windows_error_dialogs", lambda: 0)
    monkeypatch.setattr(zemax, "init_com_sta", lambda: 0)
    monkeypatch.setattr(zemax, "uninit_com_sta", lambda: None)
    monkeypatch.setattr(zemax, "load_zosapi", lambda _: zosapi)

    request = {
        "application": "zemax",
        "installation": "C:/OpticStudio",
        "operation": "sequential.analyze",
        "inputs": {"inputs/project.zmx": "a" * 64},
        "arguments": {
            "analyses": ["batch_ray_trace"],
            "exports": ["json", "csv"],
            "sampling": {"pupil_sampling": 5, "wavelength_index": 2},
        },
    }
    out = zemax.execute(
        job,
        request,
        {
            "begin_external_activation": lambda exe: time.time(),
            "claim_process": lambda *a: None,
            "stop_requested": lambda: False,
        },
    )
    batch = out["analyses"]["batch_ray_trace"]
    assert batch["status"] == "completed"
    assert batch["data"]["ray_count"] > 10
    assert (job / "work/batch_ray_trace.json").is_file()
    assert (job / "work/batch_ray_trace.csv").is_file()
    assert ("close",) in tool_events
    xs = np.asarray(batch["data"]["x"])
    ys = np.asarray(batch["data"]["y"])
    rms_expected = float(np.sqrt(np.mean(xs**2 + ys**2)))
    assert oracles.check_spot_rms_consistency(
        xs,
        ys,
        rms_expected,
        error_codes=batch["data"]["error_codes"],
        vignette_codes=batch["data"]["vignette_codes"],
    )["passed"] is True


def test_hygiene_uppercase_png_zip_bomb_zar_and_lock_open_sharing_retry(tmp_path, monkeypatch):
    # 1) Uppercase .PNG exceeding 2048px in work/ is rejected by execute().
    job = tmp_path / "png_job"
    (job / "work").mkdir(parents=True)
    (job / "work/project.zmx").write_bytes(b"\xff\xfe" + _sample_zmx_text().encode("utf-16-le"))
    (job / "work/UPPER.PNG").write_bytes(_make_png(3000, 100))
    system = SimpleNamespace(
        LDE=SimpleNamespace(
            GetSurfaceAt=lambda _: None,
            GetFirstOrderData=lambda *a: (True, 100.0, 4.0, 4.0, 0.0, 0.0),
        ),
        LoadFile=lambda *a: True,
    )
    app = SimpleNamespace(
        ProcessID=911,
        IsValidLicenseForAPI=True,
        LicenseStatus="Valid",
        OpticStudioVersion="2025 R1",
        PrimarySystem=system,
    )
    conn = SimpleNamespace(CreateNewApplication=lambda: app, CloseApplication=lambda: None)
    monkeypatch.setattr(zemax, "suppress_windows_error_dialogs", lambda: 0)
    monkeypatch.setattr(zemax, "init_com_sta", lambda: 0)
    monkeypatch.setattr(zemax, "uninit_com_sta", lambda: None)
    monkeypatch.setattr(
        zemax, "load_zosapi", lambda _: SimpleNamespace(ZOSAPI_Connection=lambda: conn)
    )
    with pytest.raises(ValueError, match="exceed limit"):
        zemax.execute(
            job,
            {
                "application": "zemax",
                "installation": "C:/OpticStudio",
                "operation": "sequential.analyze",
                "inputs": {"inputs/project.zmx": "a" * 64},
                "arguments": {"analyses": ["paraxial"], "exports": ["json"]},
            },
            {
                "begin_external_activation": lambda exe: time.time(),
                "claim_process": lambda *a: None,
                "stop_requested": lambda: False,
            },
        )

    # 2) ZIP-backed .zar with oversized embedded .zmx is rejected before unbounded allocation.
    monkeypatch.setattr(zemax, "MAX_ZAR_ZMX_BYTES", 64)
    big_zar = tmp_path / "bomb.zar"
    with zipfile.ZipFile(big_zar, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("huge.zmx", "A" * 2048)
    with pytest.raises(ValueError, match="exceeds maximum safe size"):
        zemax.inspect_zar(big_zar)

    # 3) acquire_lock_slot retries cleanly when Path.open("a+b") raises transient OSError.
    lock_file = tmp_path / "seat-0.lock"
    real_open = Path.open
    open_attempts = [0]

    def flaky_open(self, *args, **kwargs):
        if self == lock_file:
            open_attempts[0] += 1
            if open_attempts[0] == 1:
                raise PermissionError("transient Windows sharing violation on open")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", flaky_open)
    monkeypatch.setattr(runtime.time, "sleep", lambda _: None)
    with ExitStack() as stack:
        acquired = runtime.acquire_lock_slot(
            stack,
            [lock_file],
            lambda *a, **kw: None,
            tmp_path,
            {},
            time.monotonic() + 5,
            try_lock=lambda _h: None,
            poll_seconds=0.01,
        )
        assert acquired is not None and acquired[0] == 0 and open_attempts[0] == 2
