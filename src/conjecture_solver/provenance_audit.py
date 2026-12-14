"""Zero-token deterministic provenance and numerical faithfulness pre-check."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from .research_audit import strict_json
from .research_storage import sha

_CODE_SUFFIXES = frozenset(
    {".py", ".pyx", ".c", ".h", ".cpp", ".hpp", ".f90", ".F90", ".sh", ".par", ".in"}
)
_IGNORED_WORK_FILES = frozenset({"lab.py", "RESEARCH_GUIDE.md", "RESEARCH_BRIEF.md"})
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_BACKTICK_PATH_RE = re.compile(
    r"`([A-Za-z0-9_./-]+\.(?:json|csv|tsv|png|pdf|tex|svg|py|npz|npy|txt|md))`"
)
_EXP_ID_RE = re.compile(r"\b(exp_[a-f0-9]{12,32})\b")
_DELIVERABLE_EXTS = r"(?:json|csv|tsv|pdf|tex|png|svg|md)"
_REQUIRED_BACKTICK_RE = re.compile(
    rf"`(?:\./)?([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\.(?:{_DELIVERABLE_EXTS}|py))`"
)
_REQUIRED_DOTSLASH_RE = re.compile(
    rf"(?<![A-Za-z0-9_./-])\./([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\.(?:{_DELIVERABLE_EXTS}|py))\b"
)
_REQUIRED_CANONICAL_RE = re.compile(
    r"\b(RESULTS\.md|metrics\.json|sweep_table\.json|reproduce(?:_[A-Za-z0-9_-]+)?\.py)\b"
)
_HARNESS_FILENAMES = frozenset(
    {
        "lab.py",
        "RESEARCH_GUIDE.md",
        "RESEARCH_BRIEF.md",
        "STUDY_LEDGER.md",
        "RESULTS_INDEX.md",
        "research_report.json",
        "research.json",
        "study-launch.json",
        "study-mode.json",
        "finalization.json",
        "HELPER_RESULT.json",
        "CONTEXT.json",
        "experiments.tsv",
        "state.json",
        "packet.json",
        "response.json",
    }
)
_NUM_RE = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_MAX_SCALAR_BYTES = 512 * 1024


def _current_workspace_hashes(work: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    if not work.is_dir():
        return hashes
    for path in sorted(work.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(work).as_posix()
        if rel in _IGNORED_WORK_FILES or "__pycache__" in path.parts or rel.startswith("."):
            continue
        if path.suffix in _CODE_SUFFIXES or rel in {"metrics.json", "sweep_table.json"}:
            try:
                if path.stat().st_size <= 4 * 1024 * 1024:
                    hashes[rel] = sha(path)
            except OSError:
                continue
    return hashes


def _extract_finite_scalars(obj: Any, *, prefix: str = "", depth: int = 0) -> dict[str, float]:
    scalars: dict[str, float] = {}
    if depth > 6:
        return scalars
    if isinstance(obj, dict):
        for key, value in obj.items():
            if not isinstance(key, str):
                continue
            dotted = f"{prefix}.{key}" if prefix else key
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                fval = float(value)
                if math.isfinite(fval):
                    scalars[dotted] = fval
            elif isinstance(value, (dict, list)):
                scalars.update(_extract_finite_scalars(value, prefix=dotted, depth=depth + 1))
                if len(scalars) >= 256:
                    break
    elif isinstance(obj, list) and len(obj) <= 64:
        for idx, item in enumerate(obj):
            if isinstance(item, dict):
                scalars.update(
                    _extract_finite_scalars(item, prefix=f"{prefix}[{idx}]", depth=depth + 1)
                )
                if len(scalars) >= 256:
                    break
    return scalars


def _extract_referenced_files(report_text: str) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()
    for raw in (*_MD_LINK_RE.findall(report_text), *_BACKTICK_PATH_RE.findall(report_text)):
        candidate = raw.strip().split("#", 1)[0].split("?", 1)[0]
        if not candidate or candidate.startswith(("http://", "https://", "mailto:", "/", "~")):
            continue
        if candidate in _IGNORED_WORK_FILES or "ID" in candidate or "*" in candidate:
            continue
        if candidate not in seen:
            seen.add(candidate)
            refs.append(candidate)
    return refs[:100]


def _scalars_match(a: float, b: float, *, rel_tol: float = 1e-3, abs_tol: float = 1e-9) -> bool:
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))


def _audit_experiments(
    root: Path,
    work_hashes: dict[str, str],
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, list[tuple[str, float, bool]]],
    dict[str, str],
    dict[str, dict[str, Any]],
]:
    exp_dir = root / "experiments"
    blocking: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    current_receipts: list[dict[str, Any]] = []
    stale_receipts: list[dict[str, Any]] = []
    # key -> list of (exp_id, float_value, matches_current_code)
    exp_scalars: dict[str, list[tuple[str, float, bool]]] = {}
    # artifact_sha256 -> exp_id (latest succeeded)
    artifact_sha_to_exp: dict[str, str] = {}
    records_by_id: dict[str, dict[str, Any]] = {}
    if not exp_dir.is_dir():
        return (
            blocking,
            warnings,
            current_receipts,
            stale_receipts,
            exp_scalars,
            artifact_sha_to_exp,
            records_by_id,
        )

    records: list[dict[str, Any]] = []
    for path in sorted(exp_dir.glob("*.json")):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            blocking.append({"kind": "corrupt_receipt", "path": path.name})
            continue
        if isinstance(rec, dict) and isinstance(rec.get("id"), str):
            records.append(rec)
            records_by_id[rec["id"]] = rec
    records.sort(key=lambda r: (float(r.get("created_at") or 0.0), r["id"]))

    for rec in records:
        exp_id = rec["id"]
        if rec.get("status") != "succeeded":
            continue
        binding = rec.get("binding") or {}
        inputs = binding.get("inputs") or {}
        changed_files: list[dict[str, str]] = []
        for rel, recorded_sha in inputs.items():
            cur_sha = work_hashes.get(rel)
            if cur_sha is not None and isinstance(recorded_sha, str) and cur_sha != recorded_sha:
                changed_files.append(
                    {
                        "path": rel,
                        "receipt_sha256": recorded_sha[:16],
                        "current_sha256": cur_sha[:16],
                    }
                )
        matches_current = not changed_files
        entry = {
            "experiment_id": exp_id,
            "source": binding.get("source"),
            "outputs": list(rec.get("outputs") or []),
            "stage": rec.get("stage", "evidence"),
        }
        if matches_current:
            current_receipts.append(entry)
        else:
            stale_receipts.append({**entry, "changed_files": changed_files})

        ws = exp_dir / exp_id / "workspace"
        artifacts = rec.get("artifacts") or {}
        for out_name in rec.get("outputs") or []:
            meta = artifacts.get(out_name)
            if not isinstance(meta, dict):
                continue
            out_path = ws / out_name
            if not out_path.is_file() or out_path.is_symlink():
                blocking.append(
                    {"kind": "missing_recorded_artifact", "experiment_id": exp_id, "path": out_name}
                )
                continue
            try:
                actual_sha = sha(out_path)
            except OSError:
                continue
            if actual_sha != meta.get("sha256"):
                blocking.append(
                    {
                        "kind": "tampered_recorded_artifact",
                        "experiment_id": exp_id,
                        "path": out_name,
                    }
                )
                continue
            artifact_sha_to_exp[actual_sha] = exp_id
            if out_path.suffix.lower() == ".json" and out_path.stat().st_size <= _MAX_SCALAR_BYTES:
                try:
                    parsed = strict_json(out_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, UnicodeError) as exc:
                    blocking.append(
                        {
                            "kind": "non_finite_or_invalid_experiment_json",
                            "experiment_id": exp_id,
                            "path": out_name,
                            "detail": str(exc)[:240],
                        }
                    )
                    continue
                for dotted, fval in _extract_finite_scalars(parsed).items():
                    exp_scalars.setdefault(dotted, []).append((exp_id, fval, matches_current))
                    leaf = dotted.rsplit(".", 1)[-1]
                    if leaf != dotted:
                        exp_scalars.setdefault(leaf, []).append((exp_id, fval, matches_current))
    return (
        blocking,
        warnings,
        current_receipts,
        stale_receipts,
        exp_scalars,
        artifact_sha_to_exp,
        records_by_id,
    )


def _audit_deliverable_json(
    work: Path,
    name: str,
    artifact_sha_to_exp: dict[str, str],
    exp_scalars: dict[str, list[tuple[str, float, bool]]],
    blocking: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, float]]:
    path = work / name
    if not path.is_file() or path.is_symlink():
        return {"present": False}, {}
    size = path.stat().st_size
    digest = sha(path)
    info: dict[str, Any] = {
        "present": True,
        "bytes": size,
        "sha256": digest,
        "verified_by_receipt": artifact_sha_to_exp.get(digest),
    }
    if size > _MAX_SCALAR_BYTES:
        info["valid"] = True
        info["note"] = "Exceeds inline scalar audit size limit"
        return info, {}
    try:
        parsed = strict_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        info["valid"] = False
        info["error"] = str(exc)[:240]
        blocking.append(
            {
                "kind": "deliverable_non_finite_or_invalid_json",
                "path": name,
                "detail": str(exc)[:240],
            }
        )
        return info, {}
    info["valid"] = True
    scalars = _extract_finite_scalars(parsed)
    info["scalar_count"] = len(scalars)
    if exp_scalars:
        discrepancies = 0
        for dotted, val in scalars.items():
            leaf = dotted.rsplit(".", 1)[-1]
            candidates = exp_scalars.get(dotted) or exp_scalars.get(leaf)
            if not candidates:
                continue
            current_only = [c for c in candidates if c[2]]
            pool = current_only or candidates
            if not any(_scalars_match(val, exp_val) for _, exp_val, _ in pool):
                latest_id, latest_val, is_cur = pool[-1]
                blocking.append(
                    {
                        "kind": "numerical_discrepancy",
                        "deliverable": name,
                        "key": dotted,
                        "deliverable_value": val,
                        "receipt_value": latest_val,
                        "receipt_experiment": latest_id,
                        "receipt_matches_current_code": is_cur,
                    }
                )
                discrepancies += 1
                if discrepancies >= 12:
                    break
        if info["verified_by_receipt"] is None and not discrepancies and not current_only_match(
            scalars, exp_scalars
        ):
            warnings.append(
                {
                    "kind": "unsealed_deliverable_json",
                    "path": name,
                    "detail": (
                        "File hash does not match any sealed experiment output directly; verify "
                        "values trace to current-code experiment receipts."
                    ),
                }
            )
    return info, scalars


def current_only_match(
    scalars: dict[str, float],
    exp_scalars: dict[str, list[tuple[str, float, bool]]],
) -> bool:
    matched = 0
    for dotted, val in scalars.items():
        leaf = dotted.rsplit(".", 1)[-1]
        candidates = [c for c in (exp_scalars.get(dotted) or exp_scalars.get(leaf) or []) if c[2]]
        if candidates and any(_scalars_match(val, exp_val) for _, exp_val, _ in candidates):
            matched += 1
    return matched > 0


def _check_report_scalars(
    report_text: str,
    deliverable_scalars: dict[str, float],
    blocking: list[dict[str, Any]],
) -> None:
    checked = 0
    for key, expected in deliverable_scalars.items():
        leaf = key.rsplit(".", 1)[-1]
        if len(leaf) < 4 or leaf.isdigit() or "[" in leaf:
            continue
        pattern = re.compile(
            rf"(?:`{re.escape(leaf)}`|\b{re.escape(leaf)}\b)\s*(?:=|:)\s*`?({_NUM_RE})`?"
        )
        matches = pattern.findall(report_text)
        if not matches:
            continue
        parsed_vals: list[float] = []
        for raw in matches:
            try:
                v = float(raw)
                if math.isfinite(v):
                    parsed_vals.append(v)
            except ValueError:
                continue
        if parsed_vals and not any(_scalars_match(v, expected, rel_tol=2e-2) for v in parsed_vals):
            blocking.append(
                {
                    "kind": "report_numerical_discrepancy",
                    "key": leaf,
                    "report_values": parsed_vals[:4],
                    "metrics_value": expected,
                }
            )
            checked += 1
            if checked >= 8:
                break


def _extract_required_deliverables(root: Path) -> list[str]:
    """Parse required workspace deliverable filenames from frozen operator instructions."""
    texts: list[str] = []
    manifest_path = root / "research.json"
    if manifest_path.is_file():
        try:
            proto = json.loads(manifest_path.read_text(encoding="utf-8")).get("operator_protocol")
            if isinstance(proto, str) and proto.strip():
                texts.append(proto)
        except (OSError, ValueError):
            pass
    inst_path = root / "operator_input" / "instruction.txt"
    if inst_path.is_file():
        try:
            txt = inst_path.read_text(encoding="utf-8", errors="replace")
            if txt.strip():
                texts.append(txt)
        except OSError:
            pass
    found: list[str] = []
    seen: set[str] = set()
    for text in texts:
        matches: list[str] = []
        matches.extend(_REQUIRED_DOTSLASH_RE.findall(text))
        matches.extend(_REQUIRED_CANONICAL_RE.findall(text))
        for m in _REQUIRED_BACKTICK_RE.findall(text):
            if m.endswith(".py") and not Path(m).name.startswith("reproduce"):
                continue
            matches.append(m)
        for raw in matches:
            rel = raw.lstrip("./")
            if (
                not rel
                or ".." in Path(rel).parts
                or rel.startswith(("experiments/", "supervisor/", "review_objects/"))
                or Path(rel).name in _HARNESS_FILENAMES
                or "ID" in rel
            ):
                continue
            if rel not in seen:
                seen.add(rel)
                found.append(rel)
    return found[:32]


def _find_trapped_in_experiments(
    root: Path,
    rel: str,
    current_receipts: list[dict[str, Any]],
    stale_receipts: list[dict[str, Any]],
) -> str | None:
    for group in (reversed(current_receipts), reversed(stale_receipts)):
        for entry in group:
            exp_id = entry["experiment_id"]
            cand = root / "experiments" / exp_id / "workspace" / rel
            if cand.is_file() and not cand.is_symlink():
                return str(exp_id)
    return None


def audit_study_provenance(root: str | Path) -> dict[str, Any]:
    """Deterministically verify deliverables against sealed SHA-256 receipts (0 LLM tokens)."""
    root_path = Path(root).resolve()
    work = root_path / "research"
    work_hashes = _current_workspace_hashes(work)
    (
        blocking,
        warnings,
        current_receipts,
        stale_receipts,
        exp_scalars,
        artifact_sha_to_exp,
        records_by_id,
    ) = _audit_experiments(root_path, work_hashes)

    stale_by_id = {r["experiment_id"]: r for r in stale_receipts}
    report_path = work / "RESULTS.md"
    if not report_path.is_file() and (work / "research/RESULTS.md").is_file():
        report_path = work / "research/RESULTS.md"
    report_text = ""
    results_info: dict[str, Any] = {"present": False}
    if report_path.is_file() and not report_path.is_symlink():
        raw_bytes = report_path.read_bytes()
        if raw_bytes.strip():
            report_text = raw_bytes.decode("utf-8", errors="replace")
            results_info = {
                "present": True,
                "path": report_path.relative_to(root_path).as_posix(),
                "bytes": len(raw_bytes),
                "sha256": sha(report_path),
            }
        else:
            blocking.append({"kind": "empty_results_md", "path": "research/RESULTS.md"})
    else:
        blocking.append({"kind": "missing_results_md", "path": "research/RESULTS.md"})

    metrics_info, metrics_scalars = _audit_deliverable_json(
        work, "metrics.json", artifact_sha_to_exp, exp_scalars, blocking, warnings
    )
    sweep_info, sweep_scalars = _audit_deliverable_json(
        work, "sweep_table.json", artifact_sha_to_exp, exp_scalars, blocking, warnings
    )

    required_deliverables = _extract_required_deliverables(root_path)
    missing_deliverables: list[dict[str, Any]] = []
    for req_rel in required_deliverables:
        if req_rel == "RESULTS.md":
            continue
        target_file = work / req_rel
        if not target_file.is_file() or target_file.is_symlink() or target_file.stat().st_size == 0:
            trapped = _find_trapped_in_experiments(
                root_path, req_rel, current_receipts, stale_receipts
            )
            entry = {
                "kind": "missing_workspace_deliverable",
                "path": req_rel,
                "trapped_in_experiment": trapped,
                "detail": (
                    f"Required deliverable `{req_rel}` from operator instructions is missing in "
                    "research/"
                    + (
                        f" (found trapped inside experiments/{trapped}/workspace/{req_rel}; "
                        "copy to research/ or re-run with sync_outputs=True)."
                        if trapped
                        else "."
                    )
                ),
            }
            missing_deliverables.append(entry)
            blocking.append(entry)

    if report_text:
        for ref in _extract_referenced_files(report_text):
            if not ((work / ref).exists() or (root_path / ref).exists()):
                blocking.append({"kind": "missing_referenced_file", "path": ref})
        for exp_id in sorted(set(_EXP_ID_RE.findall(report_text))):
            rec = records_by_id.get(exp_id)
            if rec is None:
                blocking.append({"kind": "unknown_experiment_id", "experiment_id": exp_id})
            elif rec.get("status") != "succeeded":
                blocking.append(
                    {
                        "kind": "cited_non_succeeded_experiment",
                        "experiment_id": exp_id,
                        "status": rec.get("status"),
                    }
                )
            elif exp_id in stale_by_id:
                stale_entry = stale_by_id[exp_id]
                has_current_for_source = any(
                    r.get("source") == stale_entry.get("source") for r in current_receipts
                )
                target_list = warnings if has_current_for_source else blocking
                target_list.append(
                    {
                        "kind": (
                            "cited_pre_fix_receipt"
                            if has_current_for_source
                            else "cited_stale_receipt"
                        ),
                        "experiment_id": exp_id,
                        "source": stale_entry.get("source"),
                        "changed_files": stale_entry["changed_files"],
                    }
                )
        combined_scalars = {**sweep_scalars, **metrics_scalars}
        if combined_scalars:
            _check_report_scalars(report_text, combined_scalars, blocking)

    if stale_receipts and not current_receipts:
        blocking.append(
            {
                "kind": "all_receipts_stale_pre_fix",
                "detail": (
                    "Every succeeded experiment receipt has a source_sha256 differing from "
                    "current solver files on disk; re-run final solver via lab.run()."
                ),
                "stale_experiment_ids": [r["experiment_id"] for r in stale_receipts[-8:]],
            }
        )
    elif stale_receipts:
        warnings.append(
            {
                "kind": "stale_pre_fix_receipts_present",
                "count": len(stale_receipts),
                "stale_experiment_ids": [r["experiment_id"] for r in stale_receipts[-8:]],
                "detail": (
                    "Earlier pre-fix receipts exist alongside current-code receipts; verify final "
                    "headline metrics and sweeps come only from current-code receipts."
                ),
            }
        )

    other_files = [
        p.relative_to(work).as_posix()
        for p in sorted(work.rglob("*"))
        if p.is_file()
        and not p.is_symlink()
        and p.relative_to(work).as_posix() not in _IGNORED_WORK_FILES
        and "__pycache__" not in p.parts
        and not p.relative_to(work).as_posix().startswith(".")
    ][:40]

    return {
        "summary": {
            "total_experiments": len(records_by_id),
            "succeeded_experiments": len(current_receipts) + len(stale_receipts),
            "current_code_succeeded_experiments": len(current_receipts),
            "stale_receipt_count": len(stale_receipts),
            "blocking_finding_count": len(blocking),
            "warning_count": len(warnings),
        },
        "deliverables": {
            "results_md": results_info,
            "metrics_json": metrics_info,
            "sweep_table_json": sweep_info,
            "required_from_instructions": required_deliverables,
            "missing_required": missing_deliverables,
            "workspace_files": other_files,
        },
        "blocking_findings": blocking[:24],
        "warnings": warnings[:16],
        "current_code_receipts": current_receipts[-16:],
        "stale_receipts": stale_receipts[-12:],
    }


__all__ = ["audit_study_provenance"]
