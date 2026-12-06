#!/usr/bin/env python3
"""Deterministic stdlib LPT test sharder, capability detector, and live JUnit gate."""

from __future__ import annotations

import argparse
import ast
import heapq
import json
import math
import re
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_TIMINGS_RELPATH = "ci/test_timings.json"
DEFAULT_UNIT_SECONDS = 5.0
DEFAULT_BROWSER_SECONDS = 15.0

DEFAULT_BUDGETS: dict[str, float] = {
    "max_unit_file_seconds": 45.0,
    "max_browser_file_seconds": 60.0,
    "max_unit_test_seconds": 15.0,
    "max_browser_test_seconds": 25.0,
    "max_shard_pytest_seconds": 180.0,
    "hard_fail_shard_pytest_seconds": 210.0,
    "setup_overhead_budget_seconds": 60.0,
    "max_projected_ci_wall_seconds": 270.0,
    "max_lpt_skew_ratio": 1.20,
    "max_override_cap_seconds": 120.0,
}

FORBIDDEN_CI_SKIP_RE = re.compile(
    r"(?i)(bubblewrap|bwrap|linux namespaces|playwright|chromium|node\.js|headless egl|libegl)"
)

BROWSER_FIXTURE_NAMES = frozenset(
    {"chromium_browser", "browser_context", "make_context", "page_expect"}
)

EXCLUDED_STRAY_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".runtime",
        ".pytest_cache",
        ".ruff_cache",
        ".hypothesis",
        "__pycache__",
        "demos",
        "docs",
        "dist",
        "build",
        "artifacts",
        "node_modules",
        "research",
    }
)
EXCLUDED_STRAY_PREFIXES = ("src/conjecture_solver/vendor/",)

EGL_KNOWN_FILES = frozenset({"tests/test_engineering_tools.py"})
NODE_KNOWN_FILES = frozenset({"tests/test_gui_workflows.py", "tests/test_web_i18n.py"})
CJK_FONT_KNOWN_FILES = frozenset({"tests/test_web_i18n.py"})

EGL_CAPABILITY_RE = re.compile(r"""find_library\(\s*["']EGL["']\s*\)|Headless EGL|libegl""")
NODE_CAPABILITY_RE = re.compile(r"""shutil\.which\(\s*["']node["']\s*\)|Node\.js""")
CJK_FONT_CAPABILITY_RE = re.compile(r"""locale\s*=\s*["']zh-CN["']|fonts-wqy-zenhei""")


def default_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def normalize_pool(pool: str) -> str:
    value = pool.strip().lower()
    if value == "non-browser":
        return "core"
    if value not in {"all", "core", "browser"}:
        raise ValueError(f"Unsupported pool {pool!r}; expected all, core, or browser")
    return value


def read_testpaths(root: Path) -> list[str]:
    pyproject_path = root / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    raw = data.get("tool", {}).get("pytest", {}).get("ini_options", {}).get("testpaths", [])
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ValueError(f"Invalid [tool.pytest.ini_options].testpaths in {pyproject_path}")
    return [Path(item).as_posix().rstrip("/") for item in raw]


def discover_test_files(root: Path) -> list[str]:
    found: set[str] = set()
    for rel_dir in read_testpaths(root):
        base = root / rel_dir
        if not base.is_dir():
            continue
        for path in base.rglob("test_*.py"):
            if path.is_file():
                found.add(path.relative_to(root).as_posix())
    return sorted(found)


def find_nonstandard_test_files(root: Path) -> tuple[list[str], list[str]]:
    testpaths = read_testpaths(root)
    suffix_tests: set[str] = set()
    for rel_dir in testpaths:
        base = root / rel_dir
        if not base.is_dir():
            continue
        for path in base.rglob("*_test.py"):
            if path.is_file():
                suffix_tests.add(path.relative_to(root).as_posix())

    testpath_prefixes = tuple(f"{tp}/" for tp in testpaths)
    stray_tests: set[str] = set()

    def _walk(directory: Path) -> None:
        for entry in directory.iterdir():
            if entry.is_symlink():
                continue
            rel = entry.relative_to(root).as_posix()
            if entry.is_dir():
                if entry.name in EXCLUDED_STRAY_DIRS:
                    continue
                if any(f"{rel}/".startswith(prefix) for prefix in EXCLUDED_STRAY_PREFIXES):
                    continue
                _walk(entry)
            elif entry.is_file() and entry.name.startswith("test_") and entry.suffix == ".py":
                if not any(rel.startswith(prefix) for prefix in testpath_prefixes):
                    stray_tests.add(rel)

    _walk(root)
    return sorted(suffix_tests), sorted(stray_tests)


def _is_playwright_module(name: str | None) -> bool:
    return bool(name and (name == "playwright" or name.startswith("playwright.")))


def _call_imports_playwright(node: ast.Call) -> bool:
    func = node.func
    attr = func.attr if isinstance(func, ast.Attribute) else (
        func.id if isinstance(func, ast.Name) else ""
    )
    if attr == "importorskip":
        if (
            node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and _is_playwright_module(node.args[0].value)
        ):
            return True
        for kw in node.keywords:
            if (
                kw.arg == "modname"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
                and _is_playwright_module(kw.value.value)
            ):
                return True
    elif attr == "import_module":
        if (
            node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and _is_playwright_module(node.args[0].value)
        ):
            return True
    elif attr == "usefixtures":
        for arg in node.args:
            if (
                isinstance(arg, ast.Constant)
                and isinstance(arg.value, str)
                and arg.value in BROWSER_FIXTURE_NAMES
            ):
                return True
    return False


def imports_playwright(path: Path) -> bool:
    name = path.name
    if name.endswith("_browser.py") or "playwright" in name:
        return True
    if not path.is_file():
        return False
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(_is_playwright_module(alias.name) for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if _is_playwright_module(node.module):
                return True
        elif isinstance(node, ast.Call):
            if _call_imports_playwright(node):
                return True
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            arg_names = [
                arg.arg
                for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
            ]
            if any(arg_name in BROWSER_FIXTURE_NAMES for arg_name in arg_names):
                return True
    return False


def is_browser_test(rel_path: str, root: Path | None = None) -> bool:
    if root is not None:
        candidate = root / rel_path
        if candidate.is_file():
            return imports_playwright(candidate)
    name = Path(rel_path).name
    return name.endswith("_browser.py") or "playwright" in name


def classify_pool(root: Path, rel_path: str) -> str:
    return "browser" if is_browser_test(rel_path, root) else "core"


def default_timings_manifest() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_run": "defaults",
        "defaults": {
            "unit_seconds": DEFAULT_UNIT_SECONDS,
            "browser_seconds": DEFAULT_BROWSER_SECONDS,
        },
        "budgets": dict(DEFAULT_BUDGETS),
        "budget_overrides": {},
        "files": {},
    }


def load_timings(timings_path: Path | None) -> dict[str, Any]:
    manifest = default_timings_manifest()
    if timings_path is None or not timings_path.is_file():
        return manifest
    loaded = json.loads(timings_path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"Timings manifest must be a JSON object: {timings_path}")
    manifest["schema_version"] = int(loaded.get("schema_version", SCHEMA_VERSION))
    if "generated_at" in loaded:
        manifest["generated_at"] = loaded["generated_at"]
    if "source_run" in loaded:
        manifest["source_run"] = loaded["source_run"]
    if isinstance(loaded.get("defaults"), dict):
        manifest["defaults"].update(loaded["defaults"])
    if isinstance(loaded.get("budgets"), dict):
        manifest["budgets"].update(loaded["budgets"])
    if isinstance(loaded.get("budget_overrides"), dict):
        manifest["budget_overrides"] = dict(loaded["budget_overrides"])
    if isinstance(loaded.get("files"), dict):
        manifest["files"] = dict(loaded["files"])
    return manifest


def file_weight_seconds(
    rel_path: str,
    timings: dict[str, Any],
    *,
    is_browser: bool,
) -> float:
    files_map = timings.get("files", {})
    raw = files_map.get(rel_path) if isinstance(files_map, dict) else None
    if (
        isinstance(raw, (int, float))
        and not isinstance(raw, bool)
        and math.isfinite(raw)
        and raw >= 0
    ):
        return float(raw)
    defaults = timings.get("defaults", {})
    key = "browser_seconds" if is_browser else "unit_seconds"
    fallback = DEFAULT_BROWSER_SECONDS if is_browser else DEFAULT_UNIT_SECONDS
    val = defaults.get(key, fallback) if isinstance(defaults, dict) else fallback
    return float(val)


def pack_lpt(
    files: list[str],
    weights_s: dict[str, float],
    num_shards: int,
) -> list[list[str]]:
    if num_shards < 1:
        raise ValueError(f"num_shards must be >= 1, got {num_shards}")
    weighted = sorted(
        ((max(1, round(weights_s[path] * 1000)), path) for path in files),
        key=lambda item: (-item[0], item[1]),
    )
    heap: list[tuple[int, int]] = [(0, idx) for idx in range(num_shards)]
    heapq.heapify(heap)
    shards: list[list[str]] = [[] for _ in range(num_shards)]
    for w_ms, path in weighted:
        load_ms, shard_idx = heapq.heappop(heap)
        shards[shard_idx].append(path)
        heapq.heappush(heap, (load_ms + w_ms, shard_idx))
    return shards


def _filter_pool_files(
    root: Path,
    discovered: list[str],
    pool: str,
) -> tuple[list[str], dict[str, bool]]:
    norm_pool = normalize_pool(pool)
    browser_flags = {rel: is_browser_test(rel, root) for rel in discovered}
    if norm_pool == "all":
        selected = list(discovered)
    elif norm_pool == "browser":
        selected = [rel for rel in discovered if browser_flags[rel]]
    else:
        selected = [rel for rel in discovered if not browser_flags[rel]]
    return selected, browser_flags


def _build_weights(
    files: list[str],
    browser_flags: dict[str, bool],
    timings: dict[str, Any],
) -> dict[str, float]:
    return {
        rel: file_weight_seconds(rel, timings, is_browser=browser_flags[rel])
        for rel in files
    }


def select_shard(
    root: Path,
    *,
    pool: str = "all",
    shards: int,
    index: int,
    timings_path: Path | None = None,
) -> tuple[list[str], dict[str, float], int]:
    if shards < 1:
        raise ValueError(f"--shards must be >= 1, got {shards}")
    if not (0 <= index < shards):
        raise ValueError(f"--index must be in [0, {shards - 1}], got {index}")
    timings = load_timings(timings_path)
    discovered = discover_test_files(root)
    pool_files, browser_flags = _filter_pool_files(root, discovered, pool)
    weights = _build_weights(pool_files, browser_flags, timings)
    packed = pack_lpt(pool_files, weights, shards)
    return packed[index], weights, len(pool_files)


def compute_capabilities(root: Path, shard_files: list[str]) -> dict[str, bool]:
    needs_egl = False
    needs_node = False
    needs_cjk_font = False
    for rel in shard_files:
        if rel in EGL_KNOWN_FILES:
            needs_egl = True
        if rel in NODE_KNOWN_FILES:
            needs_node = True
        if rel in CJK_FONT_KNOWN_FILES:
            needs_cjk_font = True
        if needs_egl and needs_node and needs_cjk_font:
            break
        candidate = root / rel
        if not candidate.is_file():
            continue
        try:
            text = candidate.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not needs_egl and EGL_CAPABILITY_RE.search(text):
            needs_egl = True
        if not needs_node and NODE_CAPABILITY_RE.search(text):
            needs_node = True
        if not needs_cjk_font and CJK_FONT_CAPABILITY_RE.search(text):
            needs_cjk_font = True
    return {
        "NEEDS_EGL": needs_egl,
        "NEEDS_NODE": needs_node,
        "NEEDS_CJK_FONT": needs_cjk_font,
    }


def build_plan(
    root: Path,
    *,
    core_shards: int | None = None,
    browser_shards: int | None = None,
    uniform_shards: int | None = None,
    pool: str = "all",
    timings_path: Path | None = None,
) -> dict[str, Any]:
    timings = load_timings(timings_path)
    discovered = discover_test_files(root)
    browser_flags = {rel: is_browser_test(rel, root) for rel in discovered}
    recorded_files = timings.get("files", {}) if isinstance(timings.get("files"), dict) else {}
    unrecorded = [rel for rel in discovered if rel not in recorded_files]

    if uniform_shards is not None:
        pool_specs = [(normalize_pool(pool), uniform_shards)]
    else:
        c_count = 4 if core_shards is None else core_shards
        b_count = 3 if browser_shards is None else browser_shards
        pool_specs = [("core", c_count), ("browser", b_count)]

    pools_report: dict[str, Any] = {}
    max_shard_s = 0.0
    max_skew = 1.0
    total_files_planned = 0
    total_seconds_planned = 0.0

    for pool_name, shard_count in pool_specs:
        pool_files, _ = _filter_pool_files(root, discovered, pool_name)
        weights = _build_weights(pool_files, browser_flags, timings)
        packed = pack_lpt(pool_files, weights, shard_count)
        pool_total = sum(weights[p] for p in pool_files)
        ideal = pool_total / shard_count if shard_count > 0 else 0.0
        shard_entries: list[dict[str, Any]] = []
        loads: list[float] = []
        for idx, shard_files in enumerate(packed):
            load_s = round(sum(weights[p] for p in shard_files), 2)
            loads.append(load_s)
            caps = compute_capabilities(root, shard_files)
            top3 = [
                {"file": p, "seconds": round(weights[p], 2)}
                for p in shard_files[:3]
            ]
            shard_entries.append(
                {
                    "pool": pool_name,
                    "index": idx,
                    "shards": shard_count,
                    "file_count": len(shard_files),
                    "estimated_seconds": load_s,
                    "capabilities": caps,
                    "top_files": top3,
                    "files": shard_files,
                }
            )
        pool_max = max(loads) if loads else 0.0
        pool_min = min(loads) if loads else 0.0
        skew = round(pool_max / ideal, 4) if ideal > 0 else 1.0
        max_shard_s = max(max_shard_s, pool_max)
        max_skew = max(max_skew, skew)
        total_files_planned += len(pool_files)
        total_seconds_planned += pool_total
        pools_report[pool_name] = {
            "shard_count": shard_count,
            "file_count": len(pool_files),
            "total_seconds": round(pool_total, 2),
            "ideal_seconds": round(ideal, 2),
            "max_seconds": round(pool_max, 2),
            "min_seconds": round(pool_min, 2),
            "skew_ratio": skew,
            "shards": shard_entries,
        }

    budgets = timings.get("budgets", DEFAULT_BUDGETS)
    setup_budget = float(budgets.get("setup_overhead_budget_seconds", 60.0))
    return {
        "discovered_files": len(discovered),
        "planned_files": total_files_planned,
        "total_seconds": round(total_seconds_planned, 2),
        "max_shard_seconds": round(max_shard_s, 2),
        "setup_overhead_budget_seconds": setup_budget,
        "projected_ci_wall_seconds": round(max_shard_s + setup_budget, 2),
        "max_skew_ratio": round(max_skew, 4),
        "unrecorded_files": unrecorded,
        "pools": pools_report,
    }


def collect_pytest_files(root: Path) -> set[str]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"pytest --collect-only failed (exit {proc.returncode}): {detail}")
    collected: set[str] = set()
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if "::" not in line:
            continue
        file_part = line.split("::", 1)[0].replace("\\", "/").lstrip("./")
        if file_part.endswith(".py"):
            collected.add(file_part)
    return collected


def verify_partitions(
    root: Path,
    *,
    core_shards: int | None = None,
    browser_shards: int | None = None,
    uniform_shards: int | None = None,
    timings_path: Path | None = None,
    verify_pytest_collect: bool = False,
) -> dict[str, Any]:
    errors: list[str] = []
    testpaths = read_testpaths(root)
    if not testpaths:
        errors.append("pyproject.toml [tool.pytest.ini_options].testpaths is empty")
    for rel_dir in testpaths:
        if not (root / rel_dir).is_dir():
            errors.append(f"Configured testpath directory does not exist: {rel_dir}")

    discovered = discover_test_files(root)
    if not discovered:
        errors.append(f"No test_*.py files discovered under testpaths={testpaths}")

    suffix_tests, stray_tests = find_nonstandard_test_files(root)
    if suffix_tests:
        errors.append(f"Disallowed *_test.py files under testpaths: {suffix_tests}")
    if stray_tests:
        errors.append(f"Stray test_*.py files outside testpaths: {stray_tests}")

    plan = build_plan(
        root,
        core_shards=core_shards,
        browser_shards=browser_shards,
        uniform_shards=uniform_shards,
        pool="all",
        timings_path=timings_path,
    )

    seen: dict[str, str] = {}
    duplicates: list[str] = []
    empty_shards: list[str] = []
    for pool_name, pool_data in plan["pools"].items():
        for shard in pool_data["shards"]:
            label = f"{pool_name}[{shard['index']}/{shard['shards']}]"
            if not shard["files"]:
                empty_shards.append(label)
            for rel in shard["files"]:
                if rel in seen:
                    duplicates.append(f"{rel} ({seen[rel]} and {label})")
                else:
                    seen[rel] = label

    if empty_shards:
        errors.append(f"Empty shard(s) detected: {empty_shards}")
    if duplicates:
        errors.append(f"Overlapping shard assignments: {duplicates}")

    discovered_set = set(discovered)
    assigned_set = set(seen)
    missing = sorted(discovered_set - assigned_set)
    extra = sorted(assigned_set - discovered_set)
    if missing:
        errors.append(f"Discovered test files missing from shards: {missing}")
    if extra:
        errors.append(f"Unexpected shard files not in discovered set: {extra}")

    pytest_collected_count: int | None = None
    if verify_pytest_collect:
        try:
            collected = collect_pytest_files(root)
            pytest_collected_count = len(collected)
            only_pytest = sorted(collected - discovered_set)
            only_shards = sorted(discovered_set - collected)
            if only_pytest:
                errors.append(f"Files collected by pytest but missed by sharder: {only_pytest}")
            if only_shards:
                errors.append(f"Files in sharder but not collected by pytest: {only_shards}")
        except RuntimeError as exc:
            errors.append(str(exc))

    return {
        "ok": not errors,
        "errors": errors,
        "discovered_count": len(discovered),
        "assigned_count": len(assigned_set),
        "pytest_collected_count": pytest_collected_count,
        "suffix_tests": suffix_tests,
        "stray_tests": stray_tests,
        "plan": plan,
    }


def _parse_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    return val if math.isfinite(val) and val >= 0.0 else None


def _build_module_map(root: Path | None) -> dict[str, str]:
    if root is None or not (root / "pyproject.toml").is_file():
        return {}
    try:
        discovered = discover_test_files(root)
    except (OSError, ValueError):
        return {}
    return {rel[:-3].replace("/", "."): rel for rel in discovered if rel.endswith(".py")}


def resolve_testcase_file(testcase: ET.Element, module_map: dict[str, str]) -> str:
    file_attr = (testcase.get("file") or "").strip()
    if file_attr:
        return file_attr.replace("\\", "/").lstrip("./")
    classname = (testcase.get("classname") or "").strip()
    if not classname:
        return "<unknown>"
    parts = classname.split(".")
    for end in range(len(parts), 0, -1):
        prefix = ".".join(parts[:end])
        if prefix in module_map:
            return module_map[prefix]
    for idx in range(len(parts) - 1, -1, -1):
        seg = parts[idx]
        if seg.startswith("test_") or seg.endswith("_test"):
            return "/".join(parts[: idx + 1]) + ".py"
    return "/".join(parts) + ".py"


def parse_junit_file(xml_path: Path, module_map: dict[str, str]) -> dict[str, Any]:
    tree = ET.parse(xml_path)
    root_el = tree.getroot()
    if root_el.tag == "testsuite":
        suites = [root_el]
    else:
        suites = list(root_el.findall(".//testsuite"))
        if not suites:
            suites = [root_el]

    suite_times: list[float] = []
    cases: list[dict[str, Any]] = []
    for suite in suites:
        st = _parse_float(suite.get("time"))
        if st is not None:
            suite_times.append(st)
        for tc in suite.findall("testcase"):
            duration = _parse_float(tc.get("time")) or 0.0
            file_rel = resolve_testcase_file(tc, module_map)
            skipped_reasons: list[str] = []
            for sk in tc.findall("skipped"):
                msg = (sk.get("message") or "").strip()
                body = (sk.text or "").strip()
                reason = f"{msg} {body}".strip() if msg and body and msg not in body else (
                    msg or body
                )
                skipped_reasons.append(reason)
            cases.append(
                {
                    "file": file_rel,
                    "classname": tc.get("classname") or "",
                    "name": tc.get("name") or "",
                    "time": duration,
                    "skipped_reasons": skipped_reasons,
                }
            )

    total_case_time = sum(c["time"] for c in cases)
    max_case_time = max((c["time"] for c in cases), default=0.0)
    suite_time = sum(suite_times) if suite_times else None
    if (
        suite_time is not None
        and suite_time > 0.0
        and suite_time >= max_case_time
        and suite_time >= total_case_time / 4.0
    ):
        shard_duration_s = suite_time
    else:
        shard_duration_s = total_case_time

    return {
        "xml": str(xml_path),
        "cases": cases,
        "suite_time": suite_time,
        "total_case_time": round(total_case_time, 3),
        "shard_duration_s": round(shard_duration_s, 3),
    }


def _file_limits(
    rel_path: str,
    *,
    is_browser: bool,
    budgets: dict[str, Any],
    overrides: dict[str, Any],
) -> tuple[float, float]:
    max_cap = float(budgets.get("max_override_cap_seconds", 120.0))
    file_limit = float(
        budgets.get("max_browser_file_seconds", 60.0)
        if is_browser
        else budgets.get("max_unit_file_seconds", 45.0)
    )
    test_limit = float(
        budgets.get("max_browser_test_seconds", 25.0)
        if is_browser
        else budgets.get("max_unit_test_seconds", 15.0)
    )
    override = overrides.get(rel_path) if isinstance(overrides, dict) else None
    if isinstance(override, dict) and isinstance(override.get("max_seconds"), (int, float)):
        ov_file = min(float(override["max_seconds"]), max_cap)
        if ov_file > file_limit:
            file_limit = ov_file
        ov_test = override.get("max_test_seconds")
        if isinstance(ov_test, (int, float)):
            test_limit = max(test_limit, min(float(ov_test), max_cap))
        else:
            test_limit = max(test_limit, min(ov_file, max_cap))
    return file_limit, test_limit


def check_junit_files(
    xml_paths: list[Path],
    *,
    root: Path | None = None,
    timings_path: Path | None = None,
    ci_strict: bool = False,
) -> dict[str, Any]:
    timings = load_timings(timings_path)
    budgets = timings.get("budgets", DEFAULT_BUDGETS)
    overrides = timings.get("budget_overrides", {})
    shard_warn = float(budgets.get("max_shard_pytest_seconds", 180.0))
    shard_fail = float(budgets.get("hard_fail_shard_pytest_seconds", 210.0))
    module_map = _build_module_map(root)

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    file_totals: dict[str, float] = {}
    shard_summaries: list[dict[str, Any]] = []
    total_cases = 0
    total_skipped = 0

    for xml_path in xml_paths:
        if not xml_path.is_file():
            errors.append(
                {
                    "code": "JUNIT-MISSING",
                    "path": str(xml_path),
                    "message": f"JUnit XML file not found: {xml_path}",
                }
            )
            continue
        try:
            parsed = parse_junit_file(xml_path, module_map)
        except ET.ParseError as exc:
            errors.append(
                {
                    "code": "JUNIT-PARSE",
                    "path": str(xml_path),
                    "message": f"Failed to parse JUnit XML {xml_path}: {exc}",
                }
            )
            continue

        shard_dur = parsed["shard_duration_s"]
        shard_summaries.append(
            {
                "xml": str(xml_path),
                "cases": len(parsed["cases"]),
                "shard_duration_s": shard_dur,
                "total_case_time": parsed["total_case_time"],
            }
        )
        if shard_dur > shard_fail:
            errors.append(
                {
                    "code": "JUNIT-SHARD-BUDGET",
                    "path": str(xml_path),
                    "message": (
                        f"Shard pytest duration {shard_dur:.2f}s exceeds hard limit "
                        f"{shard_fail:.1f}s"
                    ),
                }
            )
        elif shard_dur > shard_warn:
            warnings.append(
                {
                    "code": "JUNIT-SHARD-WARN",
                    "path": str(xml_path),
                    "message": (
                        f"Shard pytest duration {shard_dur:.2f}s exceeds warning threshold "
                        f"{shard_warn:.1f}s"
                    ),
                }
            )

        for case in parsed["cases"]:
            total_cases += 1
            rel_file = case["file"]
            case_t = float(case["time"])
            file_totals[rel_file] = file_totals.get(rel_file, 0.0) + case_t
            browser = is_browser_test(rel_file, root)
            _, test_limit = _file_limits(
                rel_file, is_browser=browser, budgets=budgets, overrides=overrides
            )
            if case_t > test_limit:
                errors.append(
                    {
                        "code": "JUNIT-TEST-BUDGET",
                        "path": rel_file,
                        "test": case["name"],
                        "message": (
                            f"Test {rel_file}::{case['name']} took {case_t:.2f}s "
                            f"(limit {test_limit:.1f}s)"
                        ),
                    }
                )
            for reason in case["skipped_reasons"]:
                total_skipped += 1
                if ci_strict and FORBIDDEN_CI_SKIP_RE.search(reason):
                    errors.append(
                        {
                            "code": "JUNIT-FORBIDDEN-SKIP",
                            "path": rel_file,
                            "test": case["name"],
                            "message": (
                                f"Forbidden CI skip in {rel_file}::{case['name']}: {reason}"
                            ),
                        }
                    )

    for rel_file, total_s in sorted(file_totals.items()):
        browser = is_browser_test(rel_file, root)
        file_limit, _ = _file_limits(
            rel_file, is_browser=browser, budgets=budgets, overrides=overrides
        )
        if total_s > file_limit:
            errors.append(
                {
                    "code": "JUNIT-FILE-BUDGET",
                    "path": rel_file,
                    "message": (
                        f"File {rel_file} total duration {total_s:.2f}s exceeds limit "
                        f"{file_limit:.1f}s"
                    ),
                }
            )

    return {
        "ok": not errors,
        "ci_strict": ci_strict,
        "total_cases": total_cases,
        "total_skipped": total_skipped,
        "shards": shard_summaries,
        "file_totals": {k: round(v, 2) for k, v in sorted(file_totals.items())},
        "warnings": warnings,
        "errors": errors,
    }


def refresh_timings(
    xml_paths: list[Path],
    *,
    output_path: Path,
    root: Path | None = None,
    ema: float = 0.7,
    prune_missing: bool = False,
    source_run: str | None = None,
) -> dict[str, Any]:
    if not (0.0 < ema <= 1.0):
        raise ValueError(f"--ema must be in (0.0, 1.0], got {ema}")
    manifest = load_timings(output_path if output_path.is_file() else None)
    module_map = _build_module_map(root)

    measured: dict[str, float] = {}
    for xml_path in xml_paths:
        if not xml_path.is_file():
            raise FileNotFoundError(f"JUnit XML not found: {xml_path}")
        parsed = parse_junit_file(xml_path, module_map)
        for case in parsed["cases"]:
            rel_file = case["file"]
            if rel_file == "<unknown>":
                continue
            measured[rel_file] = measured.get(rel_file, 0.0) + float(case["time"])

    files_map: dict[str, float] = {}
    existing = manifest.get("files", {})
    if isinstance(existing, dict):
        for k, v in existing.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                files_map[k] = round(max(0.0, float(v)), 2)

    for rel_file, obs_s in measured.items():
        if rel_file in files_map:
            blended = ema * obs_s + (1.0 - ema) * files_map[rel_file]
        else:
            blended = obs_s
        files_map[rel_file] = round(max(0.0, blended), 2)

    pruned: list[str] = []
    if prune_missing and root is not None:
        live = set(discover_test_files(root))
        for key in sorted(list(files_map)):
            if key not in live:
                del files_map[key]
                pruned.append(key)

    ordered_overrides = {
        k: manifest["budget_overrides"][k]
        for k in sorted(manifest.get("budget_overrides", {}))
    }
    updated = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_run": source_run or manifest.get("source_run") or "junit-refresh",
        "defaults": manifest["defaults"],
        "budgets": manifest["budgets"],
        "budget_overrides": ordered_overrides,
        "files": {k: files_map[k] for k in sorted(files_map)},
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
    return {
        "output": str(output_path),
        "updated_files": len(measured),
        "total_files": len(updated["files"]),
        "pruned_files": pruned,
    }


def _resolve_root_and_timings(args: argparse.Namespace) -> tuple[Path, Path]:
    root = Path(args.root).resolve() if getattr(args, "root", None) else default_repo_root()
    raw_timings = getattr(args, "timings", None)
    if raw_timings:
        timings_path = Path(raw_timings)
        if not timings_path.is_absolute():
            timings_path = root / timings_path
    else:
        timings_path = root / DEFAULT_TIMINGS_RELPATH
    return root, timings_path


def _cmd_select(args: argparse.Namespace) -> int:
    root, timings_path = _resolve_root_and_timings(args)
    shard_files, _, _ = select_shard(
        root,
        pool=args.pool,
        shards=args.shards,
        index=args.index,
        timings_path=timings_path,
    )
    if args.format == "json":
        print(json.dumps(shard_files, indent=2))
    else:
        for rel in shard_files:
            print(rel)
    return 0


def _cmd_capabilities(args: argparse.Namespace) -> int:
    root, timings_path = _resolve_root_and_timings(args)
    shard_files, _, _ = select_shard(
        root,
        pool=args.pool,
        shards=args.shards,
        index=args.index,
        timings_path=timings_path,
    )
    caps = compute_capabilities(root, shard_files)
    lines = [f"{key}={'true' if value else 'false'}" for key, value in caps.items()]
    if args.github_output:
        gh_out = Path(args.github_output)
        gh_out.parent.mkdir(parents=True, exist_ok=True)
        with gh_out.open("a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(f"{line}\n")
    if args.json:
        print(json.dumps(caps, indent=2))
    else:
        for line in lines:
            print(line)
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    root, timings_path = _resolve_root_and_timings(args)
    norm_pool = normalize_pool(args.pool)
    shard_files, weights, pool_total = select_shard(
        root,
        pool=norm_pool,
        shards=args.shards,
        index=args.index,
        timings_path=timings_path,
    )
    if not shard_files:
        print(
            f"ERROR: Empty pytest shard {norm_pool}[{args.index}/{args.shards}]",
            file=sys.stderr,
        )
        return 1
    est_s = sum(weights[p] for p in shard_files)
    print(
        f"Running {len(shard_files)}/{pool_total} test files in {norm_pool} shard "
        f"{args.index}/{args.shards} (est. {est_s:.2f}s)",
        flush=True,
    )

    extra_args = list(args.pytest_args or [])
    if extra_args and extra_args[0] == "--":
        extra_args = extra_args[1:]

    junit_path: Path | None = None
    junit_flags: list[str] = []
    if args.junitxml:
        junit_path = Path(args.junitxml)
        junit_path.parent.mkdir(parents=True, exist_ok=True)
        has_junit_flag = any(
            arg == "--junitxml" or arg.startswith("--junitxml=") for arg in extra_args
        )
        if not has_junit_flag:
            junit_flags.append(f"--junitxml={junit_path}")

    cmd = [sys.executable, "-m", "pytest", *junit_flags, *extra_args, *shard_files]
    proc = subprocess.run(cmd, cwd=root, check=False)

    junit_ok = True
    if junit_path is not None:
        report = check_junit_files(
            [junit_path],
            root=root,
            timings_path=timings_path,
            ci_strict=args.ci_strict,
        )
        _print_junit_report(report)
        junit_ok = report["ok"]

    if proc.returncode != 0:
        return proc.returncode
    return 0 if junit_ok else 1


def _print_junit_report(report: dict[str, Any]) -> None:
    for warn in report["warnings"]:
        print(f"WARNING [{warn['code']}]: {warn['message']}", file=sys.stderr)
    for err in report["errors"]:
        print(f"ERROR [{err['code']}]: {err['message']}", file=sys.stderr)
    if report["ok"]:
        shard_bits = ", ".join(
            f"{Path(s['xml']).name}={s['shard_duration_s']:.2f}s"
            for s in report["shards"]
        )
        print(
            f"JUnit audit OK ({report['total_cases']} tests, "
            f"{report['total_skipped']} skipped, strict={report['ci_strict']}): {shard_bits}",
            flush=True,
        )


def _cmd_plan(args: argparse.Namespace) -> int:
    root, timings_path = _resolve_root_and_timings(args)
    plan = build_plan(
        root,
        core_shards=args.core_shards,
        browser_shards=args.browser_shards,
        uniform_shards=args.shards,
        pool=args.pool,
        timings_path=timings_path,
    )
    if args.json:
        print(json.dumps(plan, indent=2))
        return 0
    print(
        f"Discovered: {plan['discovered_files']} files | Planned: {plan['planned_files']} files | "
        f"Total est: {plan['total_seconds']:.2f}s"
    )
    print(
        f"Max shard: {plan['max_shard_seconds']:.2f}s | "
        f"Setup budget: {plan['setup_overhead_budget_seconds']:.1f}s | "
        f"Projected wall: {plan['projected_ci_wall_seconds']:.2f}s | "
        f"Max skew: {plan['max_skew_ratio']:.4f}x | "
        f"Unrecorded: {len(plan['unrecorded_files'])}"
    )
    for pool_name, pool_data in plan["pools"].items():
        print(
            f"\nPool [{pool_name}]: {pool_data['file_count']} files, "
            f"{pool_data['shard_count']} shards, total={pool_data['total_seconds']:.2f}s, "
            f"ideal={pool_data['ideal_seconds']:.2f}s, max={pool_data['max_seconds']:.2f}s, "
            f"min={pool_data['min_seconds']:.2f}s, skew={pool_data['skew_ratio']:.4f}x"
        )
        for shard in pool_data["shards"]:
            caps = ",".join(k for k, v in shard["capabilities"].items() if v) or "none"
            top3 = ", ".join(
                f"{Path(t['file']).name}({t['seconds']:.1f}s)" for t in shard["top_files"]
            )
            print(
                f"  shard {shard['index']}/{shard['shards']}: "
                f"{shard['file_count']:3d} files, {shard['estimated_seconds']:6.2f}s "
                f"[caps: {caps}] | top3: {top3}"
            )
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    root, timings_path = _resolve_root_and_timings(args)
    result = verify_partitions(
        root,
        core_shards=args.core_shards,
        browser_shards=args.browser_shards,
        uniform_shards=args.shards,
        timings_path=timings_path,
        verify_pytest_collect=args.verify_pytest_collect,
    )
    if args.json:
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    if not result["ok"]:
        for err in result["errors"]:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    pool_summary = ", ".join(
        f"{name}={data['file_count']} files/{data['shard_count']} shards"
        for name, data in result["plan"]["pools"].items()
    )
    collect_msg = (
        f", pytest-collect={result['pytest_collected_count']} exact match"
        if result["pytest_collected_count"] is not None
        else ""
    )
    print(
        f"Verified {result['discovered_count']} test_*.py files across {pool_summary} "
        f"(100% union, pairwise disjoint, 0 *_test.py, 0 stray{collect_msg})."
    )
    return 0


def _cmd_check_junit(args: argparse.Namespace) -> int:
    root, timings_path = _resolve_root_and_timings(args)
    report = check_junit_files(
        [Path(p) for p in args.xml_paths],
        root=root,
        timings_path=timings_path,
        ci_strict=args.ci_strict,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_junit_report(report)
    return 0 if report["ok"] else 1


def _cmd_refresh(args: argparse.Namespace) -> int:
    root, _ = _resolve_root_and_timings(args)
    out = Path(args.output)
    if not out.is_absolute():
        out = root / out
    result = refresh_timings(
        [Path(p) for p in args.junit],
        output_path=out,
        root=root,
        ema=args.ema,
        prune_missing=args.prune_missing,
        source_run=args.source_run,
    )
    print(
        f"Refreshed {result['output']}: updated {result['updated_files']} files, "
        f"total {result['total_files']} files, pruned {len(result['pruned_files'])} missing."
    )
    return 0


def _add_common_io_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=None, help="Repository root path (default: auto)")
    parser.add_argument(
        "--timings",
        default=None,
        help=f"Path to timings manifest (default: {DEFAULT_TIMINGS_RELPATH})",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ci_shard.py",
        description="Deterministic stdlib LPT test sharder and live JUnit enforcement gate.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    pool_choices = ["all", "core", "browser", "non-browser"]

    p_select = sub.add_parser("select", help="Print test files assigned to a shard.")
    _add_common_io_args(p_select)
    p_select.add_argument("--pool", default="all", choices=pool_choices)
    p_select.add_argument("--shards", type=int, required=True)
    p_select.add_argument("--index", type=int, required=True)
    p_select.add_argument("--format", default="lines", choices=["lines", "json"])
    p_select.set_defaults(func=_cmd_select)

    p_caps = sub.add_parser("capabilities", help="Emit shard runtime capability flags.")
    _add_common_io_args(p_caps)
    p_caps.add_argument("--pool", default="all", choices=["all", "core", "browser", "non-browser"])
    p_caps.add_argument("--shards", type=int, required=True)
    p_caps.add_argument("--index", type=int, required=True)
    p_caps.add_argument("--github-output", default=None, help="Append KEY=value to GITHUB_OUTPUT")
    p_caps.add_argument("--json", action="store_true")
    p_caps.set_defaults(func=_cmd_capabilities)

    p_run = sub.add_parser("run", help="Run pytest on a shard and validate its JUnit XML.")
    _add_common_io_args(p_run)
    p_run.add_argument("--pool", default="all", choices=["all", "core", "browser", "non-browser"])
    p_run.add_argument("--shards", type=int, required=True)
    p_run.add_argument("--index", type=int, required=True)
    p_run.add_argument("--junitxml", default=None, help="Path for pytest JUnit XML output")
    p_run.add_argument("--ci-strict", action="store_true", help="Fail on forbidden CI skips")
    p_run.add_argument("pytest_args", nargs=argparse.REMAINDER, help="Extra args after --")
    p_run.set_defaults(func=_cmd_run)

    p_plan = sub.add_parser("plan", help="Display LPT shard loads, skew, and makespan.")
    _add_common_io_args(p_plan)
    p_plan.add_argument("--core-shards", type=int, default=None)
    p_plan.add_argument("--browser-shards", type=int, default=None)
    p_plan.add_argument("--shards", type=int, default=None, help="Uniform shard count")
    p_plan.add_argument("--pool", default="all", choices=["all", "core", "browser", "non-browser"])
    p_plan.add_argument("--json", action="store_true")
    p_plan.set_defaults(func=_cmd_plan)

    p_verify = sub.add_parser("verify", help="Verify 100% shard coverage and discovery parity.")
    _add_common_io_args(p_verify)
    p_verify.add_argument("--core-shards", type=int, default=None)
    p_verify.add_argument("--browser-shards", type=int, default=None)
    p_verify.add_argument("--shards", type=int, default=None, help="Uniform shard count")
    p_verify.add_argument("--verify-pytest-collect", action="store_true")
    p_verify.add_argument("--json", action="store_true")
    p_verify.set_defaults(func=_cmd_verify)

    p_check = sub.add_parser("check-junit", help="Enforce duration budgets and CI skip rules.")
    _add_common_io_args(p_check)
    p_check.add_argument("xml_paths", nargs="+", help="One or more pytest JUnit XML paths")
    p_check.add_argument("--ci-strict", action="store_true", help="Fail on forbidden CI skips")
    p_check.add_argument("--json", action="store_true")
    p_check.set_defaults(func=_cmd_check_junit)

    p_refresh = sub.add_parser("refresh", help="Update ci/test_timings.json from JUnit XMLs.")
    _add_common_io_args(p_refresh)
    p_refresh.add_argument("--junit", nargs="+", action="extend", required=True)
    p_refresh.add_argument("--output", default=DEFAULT_TIMINGS_RELPATH)
    p_refresh.add_argument("--ema", type=float, default=0.7)
    p_refresh.add_argument("--prune-missing", action="store_true")
    p_refresh.add_argument("--source-run", default=None)
    p_refresh.set_defaults(func=_cmd_refresh)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ValueError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
