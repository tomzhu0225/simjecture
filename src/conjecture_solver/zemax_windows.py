"""Ansys Zemax OpticStudio ZOS-API Standalone adapter (stdlib + Windows pythonnet).

Compatible with Python 3.9+. Trusted host automation running under Windows
Python; outside Linux Bubblewrap and recorded as stage="exploration" with
evidence_eligible=False.
"""

from __future__ import annotations

import csv
import ctypes
import hashlib
import json
import math
import os
import re
import shutil
import struct
import sys
import threading
import time
import zipfile
from contextlib import suppress
from pathlib import Path

if __package__:
    from . import windows_runtime as shared
else:
    import importlib.util

    _spec = importlib.util.spec_from_file_location(
        "simjecture_windows_runtime",
        Path(__file__).with_name("windows_runtime.py"),
    )
    if _spec is None or _spec.loader is None:
        raise RuntimeError("Unable to load sibling windows_runtime.py")
    shared = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(shared)


LOCK_SCOPE = "seat-pool"
MAX_SEATS_ENV = "SIMJECTURE_ZEMAX_MAX_SEATS"
DEFAULT_MAX_SEATS = 1
GRACE_SECONDS = 10.0
POST_KILL_COOLDOWN_SECONDS = 2.0

EXECUTABLE_NAME = "OpticStudio.exe"
REQUIRED_DLLS = ("ZOSAPI_NetHelper.dll", "ZOSAPI.dll", "ZOSAPI_Interfaces.dll")
PROJECT_SUFFIXES = (".zar", ".zos", ".zmx")
EXTRA_INPUT_SUFFIXES = (
    ".agf",
    ".cfg",
    ".dat",
    ".dll",
    ".igs",
    ".iges",
    ".mf",
    ".sat",
    ".step",
    ".stp",
    ".txt",
)
SUPPORTED_ANALYSES = (
    "paraxial",
    "spot_diagram",
    "fft_mtf",
    "huygens_mtf",
    "wavefront_map",
    "zernike_standard",
    "batch_ray_trace",
    "polarization_pupil",
)
SUPPORTED_EXPORTS = ("json", "csv", "png")
SUPPORTED_LENS_UNITS = ("MM", "CM", "IN", "M")
SUPPORTED_EDIT_FIELDS = ("radius", "thickness", "conic", "material", "semidiameter", "comment")

MAX_PNG_DIMENSION = 2048
MAX_PNG_BYTES = 4 * 1024 * 1024
MAX_ZAR_ZMX_BYTES = 16 * 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

COINIT_APARTMENTTHREADED = 0x2
S_OK = 0x00000000
S_FALSE = 0x00000001
RPC_E_CHANGED_MODE = 0x80010106
SEM_ERROR_MODE_FLAGS = 0x0001 | 0x0002 | 0x8000

_RESERVED_WINDOWS_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {"COM" + str(i) for i in range(1, 10)}
    | {"LPT" + str(i) for i in range(1, 10)}
)


class ZemaxLicenseError(RuntimeError):
    """Base error for OpticStudio ZOS-API license failures."""


class ZemaxLicensePermanentError(ZemaxLicenseError):
    """Non-retryable license failure (tier, expired, blacklisted, disabled)."""


class ZemaxLicenseContentionError(ZemaxLicenseError):
    """Retryable FlexNet / floating-seat contention failure."""


def describe():
    parameter_edit = {
        "type": "object",
        "additionalProperties": False,
        "required": ["surface", "field", "value"],
        "properties": {
            "surface": {"type": "integer", "minimum": 0, "maximum": 10000},
            "field": {"enum": list(SUPPORTED_EDIT_FIELDS)},
            "value": {"type": ["number", "string"]},
        },
    }
    return {
        "application": "zemax",
        "project_suffixes": list(PROJECT_SUFFIXES),
        "automation": "ZOS-API Standalone (.NET Framework 4.8 via pythonnet)",
        "session": "owned headless OpticStudio Standalone process",
        "lock_scope": LOCK_SCOPE,
        "max_seats_env": MAX_SEATS_ENV,
        "grace_seconds": GRACE_SECONDS,
        "operations": {
            "sequential.analyze": {
                "arguments_schema": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["analyses", "exports"],
                    "properties": {
                        "parameters": {
                            "type": "array",
                            "maxItems": 200,
                            "items": parameter_edit,
                        },
                        "lens_units": {"enum": list(SUPPORTED_LENS_UNITS)},
                        "analyses": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": len(SUPPORTED_ANALYSES),
                            "uniqueItems": True,
                            "items": {"enum": list(SUPPORTED_ANALYSES)},
                        },
                        "exports": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": len(SUPPORTED_EXPORTS),
                            "uniqueItems": True,
                            "items": {"enum": list(SUPPORTED_EXPORTS)},
                        },
                        "sampling": {"type": "object"},
                        "retain_zrd": {"type": "boolean"},
                        "timeouts": {"type": "object"},
                    },
                },
                "arguments": {
                    "parameters": "optional LDE surface edits verified by 1e-12 read-back",
                    "lens_units": "optional lens-unit guard (MM, CM, IN, M)",
                    "analyses": "one or more ZOS-API sequential analyses",
                    "exports": "json, csv, and/or png (<= 2048x2048, < 4 MiB)",
                    "retain_zrd": "keep .ZRD ray databases inside work/ (default false)",
                },
            },
            "project.python": {
                "arguments_schema": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["parameters", "script"],
                    "properties": {
                        "parameters": {"type": "object", "maxProperties": 100},
                        "script": {"const": "inputs/automation.py"},
                        "retain_zrd": {"type": "boolean"},
                        "timeouts": {"type": "object"},
                    },
                },
                "arguments": {
                    "parameters": "JSON-serializable parameters for inputs/automation.py",
                    "script": "inputs/automation.py",
                    "retain_zrd": "keep .ZRD files in work/ (default false)",
                },
                "trusted_host_code": True,
            },
        },
        "requirements": [
            "Ansys Zemax OpticStudio installation with ZOS-API license (Enterprise)",
            "Windows Python 3.9+ venv with pythonnet (.NET Framework 4.8 netfx)",
        ],
        "qualification": (
            "ZOS-API Standalone sequential analysis and trusted project.python automation; "
            "verify results post-run with zemax_oracles and optics-prt-1.0 cross-checks."
        ),
    }


def _windows_acp_encoding():
    if sys.platform == "win32":
        try:
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            codepage = int(kernel.GetACP())
            if codepage > 0:
                return "cp" + str(codepage)
        except Exception:
            pass
    return "cp1252"


def decode_zemax_text(raw_bytes):
    """Decode UTF-16LE/BE, UTF-8, or Windows ACP OpticStudio text safely."""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise TypeError("Expected bytes for Zemax text decoding")
    data = bytes(raw_bytes)
    if data.startswith(b"\xff\xfe"):
        return data.decode("utf-16"), "utf-16-le-bom"
    if data.startswith(b"\xfe\xff"):
        return data.decode("utf-16"), "utf-16-be-bom"
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8-bom"
    sample = data[:512]
    if len(sample) >= 4 and sample[1::2].count(0) > len(sample) // 4:
        return data.decode("utf-16-le", errors="replace"), "utf-16-le"
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        encoding = _windows_acp_encoding()
        return data.decode(encoding, errors="replace"), encoding


def transcode_text_export(source_path, dest_path):
    """Convert UTF-16LE/ACP Zemax text exports to canonical UTF-8 with LF endings."""
    raw = Path(source_path).read_bytes()
    text, encoding = decode_zemax_text(raw)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    Path(dest_path).write_text(normalized, encoding="utf-8", newline="\n")
    return encoding


def validate_png_artifact(path, *, max_dim=MAX_PNG_DIMENSION, max_bytes=MAX_PNG_BYTES):
    """Verify a PNG image fits within pixel and byte limits without external libraries."""
    target = Path(path)
    if not target.is_file():
        raise ValueError("PNG artifact not found: " + str(target))
    size_bytes = target.stat().st_size
    if size_bytes <= 0 or size_bytes >= max_bytes:
        raise ValueError(
            "PNG artifact exceeds byte limit (< " + str(max_bytes) + " bytes): " + str(size_bytes)
        )
    with target.open("rb") as stream:
        header = stream.read(24)
    if len(header) < 24 or header[:8] != PNG_SIGNATURE or header[12:16] != b"IHDR":
        raise ValueError("Invalid PNG header in artifact: " + str(target.name))
    width, height = struct.unpack(">II", header[16:24])
    if width < 1 or height < 1 or width > max_dim or height > max_dim:
        raise ValueError(
            "PNG dimensions "
            + str(width)
            + "x"
            + str(height)
            + " exceed limit "
            + str(max_dim)
            + "x"
            + str(max_dim)
        )
    return {"width": width, "height": height, "size_bytes": size_bytes}


def isolate_zrd_files(work_dir, scratch_dir, *, retain_zrd=False):
    """Keep bulky .ZRD ray databases out of job/work/ unless explicitly requested."""
    if retain_zrd:
        return []
    work_root = Path(work_dir)
    scratch_root = Path(scratch_dir)
    moved = []
    for root, _, files in os.walk(work_root, followlinks=False):
        for name in files:
            if Path(name).suffix.lower() != ".zrd":
                continue
            source = Path(root) / name
            scratch_root.mkdir(parents=True, exist_ok=True)
            rel = source.relative_to(work_root)
            dest = scratch_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(dest))
            moved.append(rel.as_posix())
    return sorted(moved)


def emit_stage(job, stage, detail=None):
    """Record an atomic stage heartbeat in job/stage.json and worker log."""
    record = {
        "stage": stage,
        "ts": time.time(),
        "monotonic": time.monotonic(),
    }
    if detail is not None:
        record["detail"] = str(detail)
    shared.write(Path(job) / "stage.json", record)
    suffix = " (" + str(detail) + ")" if detail is not None else ""
    print("[zemax:" + stage + "]" + suffix, flush=True)


def _parse_float_token(token):
    upper = token.strip().upper()
    if upper in ("INFINITY", "INF", "+INF", "-INF"):
        return None
    try:
        value = float(token)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def parse_zmx_bytes(raw_bytes):
    """Parse an OpticStudio .zmx text file offline without consuming a license seat."""
    text, encoding = decode_zemax_text(raw_bytes)
    result = {
        "format": "zmx",
        "encoding": encoding,
        "version": None,
        "mode": "SEQ",
        "name": "",
        "lens_units": None,
        "aperture": {"type": None, "value": None},
        "glass_catalogs": [],
        "primary_wavelength_index": 1,
        "wavelengths_um": [],
        "fields": {"type": None, "x": [], "y": [], "weights": []},
        "surface_count": 0,
        "stop_surface": None,
        "materials": [],
        "surfaces": [],
    }
    current_surface = None
    materials = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        tag = parts[0].upper()
        rest = parts[1:]
        if tag == "VERS" and rest:
            result["version"] = " ".join(rest)
        elif tag == "MODE" and rest:
            result["mode"] = rest[0].upper()
        elif tag == "NAME":
            result["name"] = line[4:].strip()
        elif tag == "UNIT" and rest:
            result["lens_units"] = rest[0].upper()
        elif tag in ("ENPD", "FNUM", "OBNA") and rest:
            result["aperture"] = {"type": tag, "value": _parse_float_token(rest[0])}
        elif tag == "FLOA":
            result["aperture"] = {"type": "FLOA", "value": None}
        elif tag == "GCAT" and rest:
            result["glass_catalogs"] = list(rest)
        elif tag == "PWAV" and rest:
            with suppress(ValueError):
                result["primary_wavelength_index"] = int(rest[0])
        elif tag == "WAVM" and len(rest) >= 3:
            idx = int(rest[0]) if rest[0].isdigit() else len(result["wavelengths_um"]) + 1
            wl = _parse_float_token(rest[1])
            wt = _parse_float_token(rest[2])
            if wl is not None:
                result["wavelengths_um"].append(
                    {"index": idx, "wavelength_um": wl, "weight": wt if wt is not None else 1.0}
                )
        elif tag == "FTYP" and rest:
            result["fields"]["type"] = rest[0]
        elif tag == "XFLN":
            result["fields"]["x"] = [
                v for v in (_parse_float_token(t) for t in rest) if v is not None
            ]
        elif tag == "YFLN":
            result["fields"]["y"] = [
                v for v in (_parse_float_token(t) for t in rest) if v is not None
            ]
        elif tag == "FWGN":
            result["fields"]["weights"] = [
                v for v in (_parse_float_token(t) for t in rest) if v is not None
            ]
        elif tag == "SURF" and rest:
            idx = int(rest[0]) if rest[0].isdigit() else len(result["surfaces"])
            current_surface = {
                "index": idx,
                "type": "STANDARD",
                "curvature": 0.0,
                "radius": None,
                "thickness": 0.0,
                "conic": 0.0,
                "material": "",
                "semidiameter": None,
                "coating": "",
                "comment": "",
                "is_stop": False,
            }
            result["surfaces"].append(current_surface)
        elif current_surface is not None:
            _apply_zmx_surface_line(current_surface, tag, line, rest, result, materials)
    result["surface_count"] = len(result["surfaces"])
    result["materials"] = sorted(materials)
    return result


def _apply_zmx_surface_line(surface, tag, line, rest, result, materials):
    if tag == "TYPE" and rest:
        surface["type"] = rest[0]
    elif tag == "CURV" and rest:
        curv = _parse_float_token(rest[0])
        if curv is not None:
            surface["curvature"] = curv
            surface["radius"] = (1.0 / curv) if abs(curv) > 1e-18 else None
    elif tag == "DISZ" and rest:
        surface["thickness"] = (
            "INFINITY" if rest[0].upper() == "INFINITY" else _parse_float_token(rest[0])
        )
    elif tag == "CONI" and rest:
        conic = _parse_float_token(rest[0])
        if conic is not None:
            surface["conic"] = conic
    elif tag == "GLAS" and rest:
        material = rest[0]
        surface["material"] = material
        if material and material != "___BLANK":
            materials.add(material)
    elif tag == "DIAM" and rest:
        surface["semidiameter"] = _parse_float_token(rest[0])
    elif tag == "COAT" and rest:
        surface["coating"] = rest[0]
    elif tag == "COMM":
        surface["comment"] = line[4:].strip()
    elif tag == "STOP":
        surface["is_stop"] = True
        result["stop_surface"] = surface["index"]


def inspect_zar(path):
    """Inspect a .zar archive offline (ZIP-backed or native ZAR) without a license."""
    target = Path(path)
    raw = target.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    info = {
        "format": "zar",
        "size_bytes": len(raw),
        "sha256": digest,
        "container": "binary-zar",
        "embedded_files": [],
        "prescription": None,
    }
    if zipfile.is_zipfile(target):
        info["container"] = "zip-zar"
        with zipfile.ZipFile(target, "r") as archive:
            names = sorted(archive.namelist())
            info["embedded_files"] = names
            zmx_members = [name for name in names if name.lower().endswith(".zmx")]
            if zmx_members:
                member_info = archive.getinfo(zmx_members[0])
                if member_info.file_size > MAX_ZAR_ZMX_BYTES:
                    raise ValueError(
                        "Embedded .zmx in .zar exceeds maximum safe size ("
                        + str(MAX_ZAR_ZMX_BYTES)
                        + " bytes)"
                    )
                with archive.open(member_info, "r") as stream:
                    member_bytes = stream.read(MAX_ZAR_ZMX_BYTES + 1)
                if len(member_bytes) > MAX_ZAR_ZMX_BYTES:
                    raise ValueError(
                        "Embedded .zmx in .zar exceeds maximum safe size ("
                        + str(MAX_ZAR_ZMX_BYTES)
                        + " bytes)"
                    )
                info["prescription"] = parse_zmx_bytes(member_bytes)
        return info
    # Native binary ZAR: scan safely for embedded filenames and UTF-16LE/ASCII ZMX blocks.
    ascii_hits = re.findall(
        rb"[A-Za-z0-9_.\-]{1,120}\.(?:zmx|ZMX|zos|ZOS|agf|AGF|cfg|CFG|dat|DAT|stp|STP|step|STEP)",
        raw,
    )
    utf16_hits = re.findall(
        rb"(?:[A-Za-z0-9_.\-]\x00){1,120}\.\x00(?:z\x00m\x00x\x00|Z\x00M\x00X\x00|a\x00g\x00f\x00|A\x00G\x00F\x00|c\x00f\x00g\x00|C\x00F\x00G\x00|d\x00a\x00t\x00|D\x00A\x00T\x00)",
        raw,
    )
    found = set()
    for hit in ascii_hits:
        found.add(hit.decode("ascii", errors="ignore"))
    for hit in utf16_hits:
        found.add(hit.decode("utf-16-le", errors="ignore"))
    info["embedded_files"] = sorted(found)
    marker_u16 = "VERS ".encode("utf-16-le")
    marker_ascii = b"VERS "
    if marker_u16 in raw:
        start = raw.index(marker_u16)
        # Extract up to first double-NUL record terminator or 2 MiB bound.
        chunk = raw[start : start + 2 * 1024 * 1024]
        end = chunk.find(b"\x00\x00\x00\x00")
        if end != -1:
            chunk = chunk[: end + (end % 2)]
        parsed = parse_zmx_bytes(b"\xff\xfe" + chunk)
        if parsed["surface_count"] > 0 or parsed["lens_units"] is not None:
            info["prescription"] = parsed
    elif marker_ascii in raw:
        start = raw.index(marker_ascii)
        chunk = raw[start : start + 2 * 1024 * 1024]
        end = chunk.find(b"\x00")
        if end != -1:
            chunk = chunk[:end]
        parsed = parse_zmx_bytes(chunk)
        if parsed["surface_count"] > 0 or parsed["lens_units"] is not None:
            info["prescription"] = parsed
    return info


def suppress_windows_error_dialogs():
    """Suppress OS critical-error and crash-reporter dialogs for headless runs."""
    if sys.platform != "win32":
        return 0
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.SetErrorMode.argtypes = [ctypes.c_uint]
    kernel.SetErrorMode.restype = ctypes.c_uint
    return int(kernel.SetErrorMode(SEM_ERROR_MODE_FLAGS))


def init_com_sta():
    """Initialize COM Single-Threaded Apartment on the current thread before CLR load."""
    if sys.platform != "win32":
        raise RuntimeError("OpticStudio ZOS-API COM STA requires Windows Python")
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole32.CoInitializeEx.restype = ctypes.c_long
    hr = int(ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)) & 0xFFFFFFFF
    if hr in (S_OK, S_FALSE):
        return hr
    if hr == RPC_E_CHANGED_MODE:
        raise RuntimeError(
            "COM thread is already initialized in MTA mode (RPC_E_CHANGED_MODE 0x80010106); "
            "OpticStudio ZOS-API requires a Single-Threaded Apartment (COINIT_APARTMENTTHREADED)"
        )
    raise RuntimeError("CoInitializeEx(STA) failed with HRESULT 0x" + format(hr, "08X"))


def uninit_com_sta():
    if sys.platform != "win32":
        return
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoUninitialize()


def load_pythonnet_netfx():
    """Load .NET Framework 4.8 (netfx) runtime explicitly via pythonnet."""
    if sys.platform != "win32":
        raise RuntimeError("The Zemax OpticStudio adapter requires Windows Python")
    try:
        import pythonnet  # pyright: ignore[reportMissingImports]
    except ImportError as error:
        raise RuntimeError(
            "Install pythonnet>=3.0.3 inside the selected Windows Python venv "
            "(Simjecture runs Windows Python with -I, which ignores %APPDATA%\\Python user-site)"
        ) from error
    pythonnet.load("netfx")
    return pythonnet


def verify_installation_files(installation):
    root = Path(installation)
    if not root.is_dir():
        raise ValueError("OpticStudio installation directory not found: " + str(installation))
    executable = root / EXECUTABLE_NAME
    if not executable.is_file():
        raise ValueError("Choose the OpticStudio directory containing " + EXECUTABLE_NAME)
    dlls = {}
    missing = []
    for name in REQUIRED_DLLS:
        candidate = root / name
        if not candidate.is_file():
            missing.append(name)
        else:
            dlls[name] = str(candidate)
    if missing:
        raise ValueError(
            "Missing required ZOS-API assemblies in installation: " + ", ".join(missing)
        )
    return executable, dlls


def load_zosapi(installation):
    """Load pinned ZOS-API .NET assemblies from the exact --installation directory."""
    _, dlls = verify_installation_files(installation)
    load_pythonnet_netfx()
    import clr  # pyright: ignore[reportMissingImports]

    clr.AddReference(dlls["ZOSAPI_NetHelper.dll"])
    import ZOSAPI_NetHelper  # pyright: ignore[reportMissingImports]

    initialized = ZOSAPI_NetHelper.ZOSAPI_Initializer.Initialize(str(installation))
    if not initialized:
        raise RuntimeError(
            "ZOSAPI_Initializer.Initialize failed for installation: " + str(installation)
        )
    bound_dir = str(ZOSAPI_NetHelper.ZOSAPI_Initializer.GetZemaxDirectory())
    expected_key = shared.canonical_installation_path(str(installation))
    actual_key = shared.canonical_installation_path(bound_dir)
    if actual_key != expected_key:
        raise RuntimeError(
            "ZOSAPI_Initializer bound to a different OpticStudio installation: "
            + bound_dir
            + " (expected "
            + str(installation)
            + ")"
        )
    clr.AddReference(str(Path(bound_dir) / "ZOSAPI.dll"))
    clr.AddReference(str(Path(bound_dir) / "ZOSAPI_Interfaces.dll"))
    import ZOSAPI  # pyright: ignore[reportMissingImports]

    return ZOSAPI


def check(installation):
    """Verify Windows Python, pythonnet netfx, DLLs and OpticStudio.exe (zero license cost)."""
    executable, dlls = verify_installation_files(installation)
    pythonnet = load_pythonnet_netfx()
    return {
        "interfaces_loaded": True,
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "installation": str(installation),
        "executable": str(executable),
        "dlls": dlls,
        "pythonnet_runtime": "netfx",
        "pythonnet_version": getattr(pythonnet, "__version__", "unknown"),
        "license_consumed": False,
        "application_started": False,
        "model_tested": False,
    }


def validate_inspect_args(project=None, results=(), allow_open=False, pid=None, extension=False):
    if pid is not None:
        raise ValueError("--pid is supported only for SOLIDWORKS inspection")
    if results or allow_open:
        raise ValueError(
            "Zemax inspection reads .zmx/.zar files offline or connects via --extension; "
            "omit --result and --allow-open"
        )
    if not extension and project is None:
        raise ValueError(
            "Zemax offline inspection requires --project (.zmx/.zar/.zos), "
            "or pass --extension to inspect an open Interactive Extension session"
        )


def _inspect_interactive_extension(installation):
    suppress_windows_error_dialogs()
    com_ready = False
    connection = None
    try:
        init_com_sta()
        com_ready = True
        zosapi = load_zosapi(installation)
        connection = zosapi.ZOSAPI_Connection()
        application = connection.ConnectAsExtension(0)
        if application is None:
            raise RuntimeError(
                "Could not connect to an Interactive Extension session; enable Programming -> "
                "Interactive Extension in OpticStudio first"
            )
        system = application.PrimarySystem
        return {
            "mode": "interactive_extension",
            "license_consumed": False,
            "application_started": False,
            "session_owned": False,
            "model_modified": False,
            "version": str(getattr(application, "OpticStudioVersion", "")),
            "license_status": str(getattr(application, "LicenseStatus", "")),
            "is_valid_license_for_api": bool(getattr(application, "IsValidLicenseForAPI", False)),
            "active_file": str(getattr(system, "SystemFile", "")),
            "system_name": str(getattr(system, "SystemName", "")),
            "mode_name": str(getattr(system, "Mode", "")),
            "surface_count": int(getattr(getattr(system, "LDE", None), "NumberOfSurfaces", 0)),
        }
    finally:
        if connection is not None and hasattr(connection, "CloseApplication"):
            # Interactive Extension disconnect never terminates the user's GUI session.
            with suppress(Exception):
                connection.CloseApplication()
        if com_ready:
            uninit_com_sta()


def inspect_project(installation, project=None, paths=(), allow_open=False, *, extension=False):
    """Inspect a .zmx/.zar file offline (zero license seat) or via Interactive Extension."""
    validate_inspect_args(
        project=project,
        results=paths,
        allow_open=allow_open,
        pid=None,
        extension=extension,
    )
    if extension:
        return _inspect_interactive_extension(installation)
    if project is None:
        raise ValueError("OpticStudio inspect requires a project path unless --extension is set")
    target = Path(project)
    if not target.is_file():
        raise ValueError("OpticStudio project file not found: " + str(project))
    suffix = target.suffix.lower()
    if suffix not in PROJECT_SUFFIXES:
        raise ValueError(
            "Unsupported OpticStudio file suffix for inspect (expected .zmx, .zar, or .zos): "
            + suffix
        )
    if suffix == ".zmx":
        parsed = parse_zmx_bytes(target.read_bytes())
    elif suffix == ".zar":
        parsed = inspect_zar(target)
    else:
        raw = target.read_bytes()
        parsed = {
            "format": "zos",
            "size_bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "note": (
                ".zos is a binary lens file; pass --extension to inspect an open session "
                "or submit a sequential.analyze job to export its prescription."
            ),
        }
    return {
        "mode": "offline",
        "project": str(target),
        "license_consumed": False,
        "application_started": False,
        "session_owned": False,
        "model_modified": False,
        "summary": parsed,
    }


_TRANSIENT_LICENSE_MARKERS = (
    "in use",
    "in_use",
    "no license available",
    "no_free_seat",
    "all seats",
    "all_seats",
    "floating_busy",
    "flexnet_busy",
    "seat_unavailable",
    "server busy",
    "server_busy",
    "temporarily unavailable",
    "license_server_busy",
    "timeout",
    "timed out",
    "network_busy",
)

_PERMANENT_LICENSE_MARKERS = (
    "invalid",
    "expired",
    "blacklisted",
    "standard",
    "professional",
    "not licensed for api",
    "api_disabled",
    "disabled",
    "wrong_tier",
    "unauthorized",
    "not_found",
    "missing",
    "keynotfound",
    "licenseerror",
)


def classify_license_status(is_valid, license_status):
    """Classify ZOS-API license outcome as valid, transient contention, or permanent."""
    if bool(is_valid):
        return "valid"
    text = str(license_status or "").strip().lower()
    if any(marker in text for marker in _PERMANENT_LICENSE_MARKERS):
        return "permanent"
    if any(marker in text for marker in _TRANSIENT_LICENSE_MARKERS):
        return "transient"
    return "permanent"


def close_application_gracefully(connection, *, close_timeout=15.0):
    """Run CloseApplication() inside a daemon thread so stalled IPC cannot hang exit."""
    if connection is None:
        return {"closed_cleanly": True, "elapsed_seconds": 0.0, "timed_out": False}
    started = time.monotonic()
    error_holder = []

    def _close():
        try:
            connection.CloseApplication()
        except Exception as error:
            error_holder.append(error)

    watcher = threading.Thread(target=_close, name="zemax-close-watchdog", daemon=True)
    watcher.start()
    watcher.join(timeout=max(0.1, float(close_timeout)))
    elapsed = round(time.monotonic() - started, 3)
    if watcher.is_alive():
        return {
            "closed_cleanly": False,
            "elapsed_seconds": elapsed,
            "timed_out": True,
            "error": "CloseApplication() exceeded close_timeout=" + str(close_timeout) + "s",
        }
    if error_holder:
        return {
            "closed_cleanly": False,
            "elapsed_seconds": elapsed,
            "timed_out": False,
            "error": str(error_holder[0]),
        }
    return {"closed_cleanly": True, "elapsed_seconds": elapsed, "timed_out": False}


def _list_opticstudio_pids():
    """Return running OpticStudio.exe PIDs via Toolhelp32 on Windows (stdlib only)."""
    if sys.platform != "win32":
        return set()
    from ctypes import wintypes as w

    class ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", w.DWORD),
            ("cntUsage", w.DWORD),
            ("th32ProcessID", w.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", w.DWORD),
            ("cntThreads", w.DWORD),
            ("th32ParentProcessID", w.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", w.DWORD),
            ("szExeFile", w.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = w.HANDLE
    kernel.Process32FirstW.argtypes = [w.HANDLE, ctypes.POINTER(ProcessEntry32W)]
    kernel.Process32FirstW.restype = w.BOOL
    kernel.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(ProcessEntry32W)]
    kernel.Process32NextW.restype = w.BOOL
    kernel.CloseHandle.argtypes = [w.HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == w.HANDLE(-1).value:
        return set()
    pids = set()
    try:
        entry = ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(ProcessEntry32W)
        ok = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.casefold() == EXECUTABLE_NAME.casefold():
                pids.add(int(entry.th32ProcessID))
            ok = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    return pids


def _stop_requested(job, context):
    checker = context.get("stop_requested") if isinstance(context, dict) else None
    if callable(checker) and checker():
        return True
    job_dir = Path(job)
    return (job_dir / "cancel").exists() or (job_dir / "soft-stop").exists()


def _detect_application_pid(application, before_pids):
    for attr in ("ProcessID", "ProcessId", "PID"):
        raw = getattr(application, attr, None)
        if callable(raw):
            with suppress(Exception):
                raw = raw()
        if isinstance(raw, int) and raw > 0:
            return raw
    after_pids = _list_opticstudio_pids()
    new_pids = sorted(after_pids - set(before_pids))
    return new_pids[0] if len(new_pids) == 1 else None


def connect_standalone(
    zosapi,
    installation,
    job,
    context,
    *,
    license_wait_timeout=120.0,
    close_timeout=15.0,
    retry_initial=1.0,
    retry_max=10.0,
):
    """Launch an owned Standalone OpticStudio session with FlexNet contention retry."""
    executable = Path(installation) / EXECUTABLE_NAME
    deadline = time.monotonic() + max(0.0, float(license_wait_timeout))
    backoff = max(0.05, float(retry_initial))
    attempts = 0
    while True:
        if _stop_requested(job, context):
            raise RuntimeError("Job stop requested before OpticStudio session started")
        attempts += 1
        before_pids = _list_opticstudio_pids()
        started = context["begin_external_activation"](executable)
        emit_stage(job, "starting", "attempt=" + str(attempts))
        connection = zosapi.ZOSAPI_Connection()
        application = connection.CreateNewApplication()
        if application is None:
            close_application_gracefully(connection, close_timeout=close_timeout)
            raise ZemaxLicensePermanentError(
                "ZOSAPI_Connection.CreateNewApplication() returned None"
            )
        pid = _detect_application_pid(application, before_pids)
        if pid is not None:
            context["claim_process"](pid, started, executable)
        is_valid = bool(getattr(application, "IsValidLicenseForAPI", False))
        license_status = str(getattr(application, "LicenseStatus", ""))
        verdict = classify_license_status(is_valid, license_status)
        if verdict == "valid":
            process_record = {
                "pid": pid,
                "version": str(getattr(application, "OpticStudioVersion", "")),
                "license_status": license_status,
                "installation": str(installation),
                "attempts": attempts,
            }
            shared.write(Path(job) / "zemax-process.json", process_record)
            return connection, application, process_record
        close_application_gracefully(connection, close_timeout=close_timeout)
        if verdict == "permanent":
            raise ZemaxLicensePermanentError(
                "OpticStudio license is not valid for ZOS-API (LicenseStatus="
                + license_status
                + "; ZOS-API requires OpticStudio Enterprise or API-enabled license)"
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                "Timed out waiting for OpticStudio floating license seat after "
                + str(attempts)
                + " attempts (LicenseStatus="
                + license_status
                + ")"
            )
        emit_stage(
            job,
            "license_wait",
            "Waiting for OpticStudio floating license seat (LicenseStatus="
            + license_status
            + ", attempt="
            + str(attempts)
            + ")",
        )
        time.sleep(min(backoff, remaining))
        backoff = min(float(retry_max), backoff * 2.0)


def _validate_extra_filename(name):
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 128
        or any(ch in name for ch in ("/", "\\", ":", "\x00"))
        or name in (".", "..")
        or name.endswith((".", " "))
    ):
        raise ValueError("Unsafe extra input filename: " + str(name))
    stem = Path(name).stem.upper()
    if stem in _RESERVED_WINDOWS_NAMES:
        raise ValueError("Reserved Windows filename in extra input: " + name)
    suffix = Path(name).suffix.lower()
    if suffix not in EXTRA_INPUT_SUFFIXES:
        raise ValueError("Unsupported Zemax extra input suffix: " + name)
    return name


def input_sources(project, script=None, extra_inputs=()):
    """Stage .zar/.zos/.zmx project, optional script, and explicit companion files."""
    project = Path(project)
    suffix = project.suffix.lower()
    if suffix not in PROJECT_SUFFIXES or not project.is_file():
        raise ValueError("Supply an existing OpticStudio .zar, .zos, or .zmx project")
    sources = {"inputs/project" + suffix: project}
    if script is not None:
        script_path = Path(script)
        if not script_path.is_file():
            raise ValueError("Automation script not found: " + str(script))
        sources["inputs/automation.py"] = script_path
    seen_extra = set()
    for extra in extra_inputs or ():
        extra_path = Path(extra)
        if not extra_path.is_file():
            raise ValueError("Extra Zemax input file not found: " + str(extra))
        safe_name = _validate_extra_filename(extra_path.name)
        key_ci = safe_name.casefold()
        if key_ci in seen_extra:
            raise ValueError("Duplicate Zemax extra input filename: " + safe_name)
        seen_extra.add(key_ci)
        sources["inputs/extra/" + safe_name] = extra_path
    return sources


def _validate_timeouts(timeouts):
    if timeouts is None:
        return
    if not isinstance(timeouts, dict):
        raise ValueError("timeouts must be a JSON object")
    allowed = {
        "startup_seconds",
        "load_seconds",
        "close_seconds",
        "license_wait_seconds",
        "stall_seconds",
    }
    if not set(timeouts).issubset(allowed):
        raise ValueError("Unknown Zemax timeout option")
    for key, value in timeouts.items():
        if (
            type(value) not in (int, float)
            or not math.isfinite(value)
            or value <= 0
            or value > 3600
        ):
            raise ValueError("Invalid Zemax timeout " + key + ": must be in (0, 3600]")


def _validate_project_inputs(operation, inputs):
    projects = [
        name
        for name in inputs
        if any(name == "inputs/project" + suffix for suffix in PROJECT_SUFFIXES)
    ]
    if len(projects) != 1:
        raise ValueError("Stage exactly one OpticStudio project (.zar, .zos, or .zmx)")
    for name in inputs:
        if name == projects[0]:
            continue
        if operation == "project.python" and name == "inputs/automation.py":
            continue
        if name.startswith("inputs/extra/"):
            rel = name[len("inputs/extra/") :]
            _validate_extra_filename(rel)
            continue
        raise ValueError("Unexpected Zemax input: " + name)
    return projects[0]


def _validate_parameter_edits(edits):
    if not isinstance(edits, list) or len(edits) > 200:
        raise ValueError("parameters must be a list of at most 200 surface edits")
    for item in edits:
        if not isinstance(item, dict) or set(item) != {"surface", "field", "value"}:
            raise ValueError("Each Zemax parameter edit requires surface, field, and value")
        surface = item["surface"]
        if type(surface) is not int or surface < 0 or surface > 10000:
            raise ValueError("surface index must be an integer between 0 and 10000")
        field = item["field"]
        if field not in SUPPORTED_EDIT_FIELDS:
            raise ValueError("Unsupported Zemax surface edit field: " + str(field))
        value = item["value"]
        if field in ("material", "comment"):
            if not isinstance(value, str) or len(value) > 128 or "\x00" in value:
                raise ValueError("Invalid string value for Zemax field " + field)
        else:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("Numeric Zemax edit values must be finite numbers")


def validate(operation, arguments, inputs):
    if operation not in describe()["operations"] or not isinstance(arguments, dict):
        raise ValueError("Unsupported Zemax operation or arguments")
    _validate_project_inputs(operation, inputs)
    if "retain_zrd" in arguments and type(arguments["retain_zrd"]) is not bool:
        raise ValueError("retain_zrd must be a boolean")
    _validate_timeouts(arguments.get("timeouts"))
    if operation == "project.python":
        allowed = {"parameters", "script", "retain_zrd", "timeouts"}
        if not {"parameters", "script"}.issubset(arguments) or not set(arguments).issubset(allowed):
            raise ValueError("Invalid Zemax project.python arguments")
        if (
            arguments.get("script") != "inputs/automation.py"
            or "inputs/automation.py" not in inputs
        ):
            raise ValueError("Stage a native Python script as inputs/automation.py")
        params = arguments["parameters"]
        if not isinstance(params, dict) or len(params) > 100:
            raise ValueError("parameters must be a JSON object with at most 100 entries")
        return
    allowed = {
        "parameters",
        "lens_units",
        "analyses",
        "exports",
        "sampling",
        "retain_zrd",
        "timeouts",
    }
    if not {"analyses", "exports"}.issubset(arguments) or not set(arguments).issubset(allowed):
        raise ValueError("Invalid Zemax sequential.analyze arguments")
    analyses = arguments["analyses"]
    if (
        not isinstance(analyses, list)
        or not analyses
        or len(set(analyses)) != len(analyses)
        or any(name not in SUPPORTED_ANALYSES for name in analyses)
    ):
        raise ValueError("Specify one or more distinct supported Zemax analyses")
    exports = arguments["exports"]
    if (
        not isinstance(exports, list)
        or not exports
        or len(set(exports)) != len(exports)
        or any(name not in SUPPORTED_EXPORTS for name in exports)
    ):
        raise ValueError("Specify one or more distinct exports from json, csv, png")
    if "lens_units" in arguments and arguments["lens_units"] not in SUPPORTED_LENS_UNITS:
        raise ValueError("lens_units must be one of MM, CM, IN, M")
    if "parameters" in arguments:
        _validate_parameter_edits(arguments["parameters"])
    if "sampling" in arguments and not isinstance(arguments["sampling"], dict):
        raise ValueError("sampling must be a JSON object")


_SURFACE_ATTR_MAP = {
    "radius": "Radius",
    "thickness": "Thickness",
    "conic": "Conic",
    "material": "Material",
    "semidiameter": "SemiDiameter",
    "comment": "Comment",
}


_LENS_UNIT_TOKENS = {
    "MM": frozenset({"MM", "MILLIMETER", "MILLIMETERS", "0"}),
    "CM": frozenset({"CM", "CENTIMETER", "CENTIMETERS", "1"}),
    "IN": frozenset({"IN", "INCH", "INCHES", "2"}),
    "M": frozenset({"M", "METER", "METERS", "3"}),
}


def apply_and_verify_parameters(system, edits, *, expected_lens_units=None):
    """Apply LDE surface edits and verify read-back fidelity (rel_tol=1e-12)."""
    if expected_lens_units is not None:
        units_obj = getattr(getattr(system, "SystemData", None), "Units", None)
        actual_units = str(units_obj or "")
        unit_name = getattr(units_obj, "LensUnits", actual_units)
        unit_token = str(unit_name).strip().rsplit(".", 1)[-1].strip().upper()
        if unit_token not in _LENS_UNIT_TOKENS[expected_lens_units]:
            raise ValueError(
                "OpticStudio lens units mismatch: expected "
                + expected_lens_units
                + ", observed "
                + str(unit_name)
            )
    lde = system.LDE
    observed = []
    for edit in edits or ():
        surf = lde.GetSurfaceAt(int(edit["surface"]))
        if surf is None:
            raise ValueError("Unknown OpticStudio surface index: " + str(edit["surface"]))
        attr = _SURFACE_ATTR_MAP[edit["field"]]
        setattr(surf, attr, edit["value"])
    for edit in edits or ():
        surf = lde.GetSurfaceAt(int(edit["surface"]))
        attr = _SURFACE_ATTR_MAP[edit["field"]]
        actual = getattr(surf, attr)
        expected = edit["value"]
        if edit["field"] in ("material", "comment"):
            if str(actual).strip().casefold() != str(expected).strip().casefold():
                raise ValueError(
                    "Parameter read-back mismatch on surface "
                    + str(edit["surface"])
                    + " "
                    + edit["field"]
                    + ": expected "
                    + repr(expected)
                    + ", observed "
                    + repr(actual)
                )
        else:
            if (
                type(actual) not in (int, float)
                or not math.isfinite(actual)
                or not math.isclose(float(actual), float(expected), rel_tol=1e-12, abs_tol=0.0)
            ):
                raise ValueError(
                    "Parameter read-back mismatch on surface "
                    + str(edit["surface"])
                    + " "
                    + edit["field"]
                    + ": expected "
                    + repr(expected)
                    + ", observed "
                    + repr(actual)
                )
        observed.append(
            {
                "surface": int(edit["surface"]),
                "field": edit["field"],
                "requested": expected,
                "actual": actual,
            }
        )
    return observed


def _stage_extra_inputs_into_work(work_dir, work_project):
    extra_dir = work_dir / "extra"
    if not extra_dir.is_dir():
        return []
    staged = []
    for item in sorted(extra_dir.iterdir()):
        if not item.is_file():
            continue
        if item.suffix.lower() == ".cfg":
            # Companion .CFG is staged next to project.<ext> only when explicitly requested.
            companion = work_project.with_suffix(".CFG")
            shutil.copyfile(item, companion)
            staged.append(companion.name)
        else:
            dest = work_dir / item.name
            if not dest.exists():
                shutil.copyfile(item, dest)
            staged.append(item.name)
    return staged


def _extract_paraxial_data(system):
    fn = getattr(system.LDE, "GetFirstOrderData", None)
    if fn is None:
        return {}
    try:
        first_order = fn(0.0, 0.0, 0.0, 0.0, 0.0)
    except TypeError:
        first_order = fn()
    if isinstance(first_order, dict):
        return {
            key: float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else val
            for key, val in first_order.items()
        }
    if isinstance(first_order, (list, tuple)):
        if len(first_order) >= 6 and isinstance(first_order[0], bool):
            if not first_order[0]:
                raise RuntimeError("ZOS-API GetFirstOrderData returned False")
            efl, para_wfno, real_wfno, para_img_h, para_mag = first_order[1:6]
            return {
                "EFFL": float(efl),
                "paraxial_WFNO": float(para_wfno),
                "WFNO": float(real_wfno),
                "paraxial_image_height": float(para_img_h),
                "MAGN": float(para_mag),
            }
        if len(first_order) >= 5 and not isinstance(first_order[0], bool):
            efl, para_wfno, real_wfno, para_img_h, para_mag = first_order[:5]
            return {
                "EFFL": float(efl),
                "paraxial_WFNO": float(para_wfno),
                "WFNO": float(real_wfno),
                "paraxial_image_height": float(para_img_h),
                "MAGN": float(para_mag),
            }
    return {}


def _batch_pupil_grid(grid_size):
    size = max(3, min(65, int(grid_size)))
    coords = [-1.0 + (2.0 * i) / (size - 1) for i in range(size)]
    points = []
    for py in coords:
        for px in coords:
            if px * px + py * py <= 1.0 + 1e-12:
                points.append((px, py))
    return points


def _read_next_batch_ray(reader):
    try:
        item = reader.ReadNextResult(
            0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        )
    except TypeError:
        item = reader.ReadNextResult()
    if item is None:
        return None
    if isinstance(item, dict):
        if not item.get("success", True):
            return None
        return {
            "ray_number": int(item.get("ray_number", 0)),
            "error_code": int(item.get("error_code", 0)),
            "vignette_code": int(item.get("vignette_code", 0)),
            "x": float(item.get("x", 0.0)),
            "y": float(item.get("y", 0.0)),
            "z": float(item.get("z", 0.0)),
            "opd": float(item.get("opd", 0.0)),
            "intensity": float(item.get("intensity", 1.0)),
        }
    if isinstance(item, (list, tuple)) and len(item) >= 15:
        if not item[0]:
            return None
        return {
            "ray_number": int(item[1]),
            "error_code": int(item[2]),
            "vignette_code": int(item[3]),
            "x": float(item[4]),
            "y": float(item[5]),
            "z": float(item[6]),
            "opd": float(item[13]),
            "intensity": float(item[14]),
        }
    return None


def _run_batch_ray_trace(system, zosapi, work_dir, exports, sampling):
    tools = getattr(system, "Tools", None)
    if tools is None or not hasattr(tools, "OpenBatchRayTrace"):
        raise RuntimeError("ZOS-API system.Tools.OpenBatchRayTrace() is unavailable")
    cfg = sampling if isinstance(sampling, dict) else {}
    grid_n = int(cfg.get("pupil_sampling", 7))
    wave_idx = int(cfg.get("wavelength_index", 1))
    hx = float(cfg.get("hx", 0.0))
    hy = float(cfg.get("hy", 0.0))
    num_surfs = int(getattr(getattr(system, "LDE", None), "NumberOfSurfaces", 1))
    to_surface = int(cfg.get("to_surface", max(0, num_surfs - 1)))
    rt_ns = getattr(getattr(zosapi, "Tools", None), "RayTrace", None)
    ray_type = getattr(getattr(rt_ns, "RaysType", None), "Real", 0)
    opd_mode = getattr(getattr(rt_ns, "OPDMode", None), "None_", 0)
    points = _batch_pupil_grid(grid_n)
    tool = tools.OpenBatchRayTrace()
    try:
        reader = tool.CreateNormUnpol(len(points), ray_type, to_surface)
        for px, py in points:
            reader.AddRay(wave_idx, hx, hy, px, py, opd_mode)
        tool.RunAndWaitForCompletion()
        reader.StartReadingResults()
        rows = []
        while len(rows) < len(points):
            row = _read_next_batch_ray(reader)
            if row is None:
                break
            rows.append(row)
    finally:
        if hasattr(tool, "Close"):
            with suppress(Exception):
                tool.Close()
    data = {
        "ray_count": len(rows),
        "wavelength_index": wave_idx,
        "hx": hx,
        "hy": hy,
        "to_surface": to_surface,
        "x": [r["x"] for r in rows],
        "y": [r["y"] for r in rows],
        "error_codes": [r["error_code"] for r in rows],
        "vignette_codes": [r["vignette_code"] for r in rows],
        "opd": [r["opd"] for r in rows],
        "intensity": [r["intensity"] for r in rows],
        "rows": rows,
    }
    payload = {"status": "completed", "analysis": "batch_ray_trace", "data": data}
    if "json" in exports:
        out_json = work_dir / "batch_ray_trace.json"
        out_json.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        payload["json_artifact"] = "work/" + out_json.name
    if "csv" in exports and rows:
        out_csv = work_dir / "batch_ray_trace.csv"
        with out_csv.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        payload["csv_artifact"] = "work/" + out_csv.name
    return payload


def _run_analysis_window(system, analysis_name, work_dir, scratch_dir, exports):
    analyses = system.Analyses
    runner_map = {
        "spot_diagram": "New_StandardSpot",
        "fft_mtf": "New_FftMtf",
        "huygens_mtf": "New_HuygensMtf",
        "wavefront_map": "New_WavefrontMap",
        "zernike_standard": "New_ZernikeStandardCoefficients",
        "polarization_pupil": "New_PolarizationPupilMap",
    }
    factory_name = runner_map.get(analysis_name)
    if factory_name is None or not hasattr(analyses, factory_name):
        return {"status": "unavailable", "analysis": analysis_name}
    window = getattr(analyses, factory_name)()
    try:
        window.ApplyAndWaitForCompletion()
        results = window.GetResults()
        payload = {"status": "completed", "analysis": analysis_name}
        raw_txt = scratch_dir / (analysis_name + "_raw.txt")
        if hasattr(results, "GetTextFile"):
            results.GetTextFile(str(raw_txt))
            if raw_txt.is_file():
                utf8_txt = work_dir / (analysis_name + ".txt")
                payload["text_encoding"] = transcode_text_export(raw_txt, utf8_txt)
                payload["text_artifact"] = "work/" + utf8_txt.name
        if "json" in exports and hasattr(results, "ToDict"):
            data = results.ToDict()
            if isinstance(data, dict):
                payload["data"] = data
                out_json = work_dir / (analysis_name + ".json")
                out_json.write_text(
                    json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8"
                )
                payload["json_artifact"] = "work/" + out_json.name
        if "csv" in exports and isinstance(payload.get("data"), dict):
            rows = payload["data"].get("rows")
            if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                out_csv = work_dir / (analysis_name + ".csv")
                with out_csv.open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
                    writer.writeheader()
                    writer.writerows(rows)
                payload["csv_artifact"] = "work/" + out_csv.name
        if "png" in exports and hasattr(window, "ExportImage"):
            out_png = work_dir / (analysis_name + ".png")
            window.ExportImage(str(out_png))
            if out_png.is_file():
                payload["png_meta"] = validate_png_artifact(out_png)
                payload["png_artifact"] = "work/" + out_png.name
        return payload
    finally:
        if hasattr(window, "Close"):
            with suppress(Exception):
                window.Close()


def _find_work_project(job, operation, inputs):
    project_key = _validate_project_inputs(operation, inputs)
    suffix = Path(project_key).suffix.lower()
    return Path(job) / "work" / ("project" + suffix)


def execute(job, request, context):
    """Execute a staged OpticStudio Standalone job with STA, seat safety and artifact hygiene."""
    job_dir = Path(job)
    work_dir = job_dir / "work"
    scratch_dir = job_dir / "scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    arguments = request["arguments"]
    timeouts = arguments.get("timeouts") or {}
    close_timeout = float(timeouts.get("close_seconds", 15.0))
    license_wait_timeout = float(timeouts.get("license_wait_seconds", 120.0))
    retain_zrd = bool(arguments.get("retain_zrd", False))

    emit_stage(job_dir, "initializing")
    suppress_windows_error_dialogs()
    com_ready = False
    connection = None
    close_status = None
    try:
        init_com_sta()
        com_ready = True
        zosapi = load_zosapi(request["installation"])
        connection, application, process_record = connect_standalone(
            zosapi,
            request["installation"],
            job_dir,
            context,
            license_wait_timeout=license_wait_timeout,
            close_timeout=close_timeout,
        )
        system = application.PrimarySystem
        work_project = _find_work_project(job_dir, request["operation"], request["inputs"])
        staged_extras = _stage_extra_inputs_into_work(work_dir, work_project)

        if _stop_requested(job_dir, context):
            raise RuntimeError("Job stop requested before loading project")
        emit_stage(job_dir, "loading", work_project.name)
        if not system.LoadFile(str(work_project), False):
            raise RuntimeError("OpticStudio failed to load working project: " + work_project.name)

        output = {
            "zemax_runtime": process_record,
            "project": work_project.name,
            "staged_extras": staged_extras,
        }
        if request["operation"] == "project.python":
            script = job_dir / arguments["script"]
            emit_stage(job_dir, "tracing", "project.python")
            namespace = {
                "TheApplication": application,
                "TheSystem": system,
                "ZOSAPI": zosapi,
                "work_directory": work_dir,
                "scratch_directory": scratch_dir,
                "parameters": dict(arguments["parameters"]),
                "result": {},
                "__name__": "__main__",
                "__file__": str(script),
            }
            previous_argv = sys.argv
            try:
                sys.argv = [str(script)]
                exec(compile(script.read_bytes(), str(script), "exec"), namespace)
            finally:
                sys.argv = previous_argv
            script_result = namespace["result"]
            if not isinstance(script_result, dict):
                raise ValueError("A native Zemax script must leave result as a JSON object")
            output["script_result"] = script_result
            if hasattr(system, "Save"):
                system.Save()
        else:
            emit_stage(job_dir, "updating")
            output["parameter_readback"] = apply_and_verify_parameters(
                system,
                arguments.get("parameters") or (),
                expected_lens_units=arguments.get("lens_units"),
            )
            emit_stage(job_dir, "tracing", ",".join(arguments["analyses"]))
            analyses_out = {}
            for name in arguments["analyses"]:
                if _stop_requested(job_dir, context):
                    raise RuntimeError("Job stop requested during analysis " + name)
                if name == "paraxial":
                    analyses_out["paraxial"] = _extract_paraxial_data(system)
                elif name == "batch_ray_trace":
                    analyses_out["batch_ray_trace"] = _run_batch_ray_trace(
                        system, zosapi, work_dir, arguments["exports"], arguments.get("sampling")
                    )
                else:
                    analyses_out[name] = _run_analysis_window(
                        system, name, work_dir, scratch_dir, arguments["exports"]
                    )
            emit_stage(job_dir, "exporting")
            output["analyses"] = analyses_out
        output["isolated_zrd_files"] = isolate_zrd_files(
            work_dir, scratch_dir, retain_zrd=retain_zrd
        )
        for png_path in sorted(work_dir.rglob("*")):
            if (
                png_path.is_file()
                and not png_path.is_symlink()
                and png_path.suffix.lower() == ".png"
            ):
                validate_png_artifact(png_path)
        return output
    finally:
        if connection is not None:
            emit_stage(job_dir, "closing")
            close_status = close_application_gracefully(connection, close_timeout=close_timeout)
            shared.write(job_dir / "zemax-close.json", close_status)
        if com_ready:
            uninit_com_sta()
