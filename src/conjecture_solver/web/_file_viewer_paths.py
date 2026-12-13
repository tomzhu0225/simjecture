"""Path validation, classification, and study visibility rules for ``file_viewer``."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ..path_safety import normalize_relative_path

STUDY_TOP_LEVEL_REPORTS = frozenset(
    {
        "RESULTS_INDEX.md",
        "STUDY_LEDGER.md",
        "claim_summary.md",
        "report.md",
        "research_report.json",
    }
)
STUDY_VISIBLE_DIR_PREFIXES = (
    "research/",
    "workspace/",
    "swarm_results/",
    "figures/",
    "plots/",
    "paper/",
    "artifacts/",
    "deliverables/",
)
_STUDY_VISIBLE_TOP_DIRS = frozenset(p.rstrip("/") for p in STUDY_VISIBLE_DIR_PREFIXES)
_STUDY_PRIMARY_RANK = {
    "research/RESULTS.md": 0,
    "RESULTS_INDEX.md": 1,
    "STUDY_LEDGER.md": 2,
    "claim_summary.md": 3,
    "report.md": 4,
    "research_report.json": 5,
}

MAX_INLINE_BYTES = 512 * 1024
MAX_BASELINE_BYTES = 512 * 1024
MAX_DIFF_LINES = 1500
MAX_CSV_ROWS = 200
MAX_CSV_COLS = 50
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"})
MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})
TABLE_SUFFIXES = frozenset({".csv", ".tsv"})
WRITING_EDITABLE_SUFFIXES = frozenset({".tex", ".bib", ".sty", ".cls", ".bst", ".md", ".markdown"})
LANGUAGE_BY_SUFFIX = {
    ".py": "python",
    ".pyi": "python",
    ".lean": "lean",
    ".tex": "latex",
    ".bib": "bibtex",
    ".md": "markdown",
    ".markdown": "markdown",
    ".json": "json",
    ".jsonl": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "ini",
    ".ini": "ini",
    ".cfg": "ini",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".f": "fortran",
    ".f90": "fortran",
    ".f95": "fortran",
    ".rs": "rust",
    ".go": "go",
    ".js": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".css": "css",
    ".html": "xml",
    ".htm": "xml",
    ".xml": "xml",
    ".sql": "sql",
    ".par": "ini",
    ".in": "plaintext",
    ".out": "plaintext",
    ".log": "plaintext",
    ".txt": "plaintext",
    ".csv": "plaintext",
    ".tsv": "plaintext",
}


def _load_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return {} if default is None else default


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _trim_incomplete_utf8_tail(sample: bytes) -> bytes:
    """Drop at most 3 trailing bytes belonging to a truncated multi-byte UTF-8 sequence."""
    if not sample:
        return sample
    # Walk back over up to 3 UTF-8 continuation bytes (10xxxxxx) to inspect the lead byte.
    end = len(sample)
    scan_start = max(0, end - 4)
    idx = end - 1
    while idx >= scan_start and (sample[idx] & 0xC0) == 0x80:
        idx -= 1
    if idx < scan_start:
        return sample
    lead = sample[idx]
    if lead < 0x80:
        return sample
    if (lead & 0xE0) == 0xC0:
        expected = 2
    elif (lead & 0xF0) == 0xE0:
        expected = 3
    elif (lead & 0xF8) == 0xF0:
        expected = 4
    else:
        return sample
    if end - idx < expected:
        return sample[:idx]
    return sample


def _is_binary_bytes(sample: bytes) -> bool:
    if not sample:
        return False
    if b"\x00" in sample[:8192]:
        return True
    try:
        sample.decode("utf-8")
        return False
    except UnicodeDecodeError:
        return True


def file_category(suffix: str) -> str:
    low = suffix.lower()
    if low in IMAGE_SUFFIXES:
        return "image"
    if low in MARKDOWN_SUFFIXES:
        return "markdown"
    if low in TABLE_SUFFIXES:
        return "data"
    if low == ".pdf":
        return "pdf"
    if low in LANGUAGE_BY_SUFFIX:
        return "code"
    return "binary"


def file_language(name: str) -> str:
    low = Path(name).suffix.lower()
    if low in LANGUAGE_BY_SUFFIX:
        return LANGUAGE_BY_SUFFIX[low]
    if Path(name).name.lower() in {"makefile", "dockerfile", "cmakelists.txt"}:
        return "makefile"
    return "plaintext"


def _normalize_study_rel_path(requested: str) -> str:
    """Strip whitespace and leading ``./`` prefixes without mutating dotfile names."""
    if not isinstance(requested, str):
        return ""
    cleaned = requested.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def is_visible_study_file(rel_posix: str) -> bool:
    """Return True iff ``rel_posix`` is a user-facing study file allowed in the Files tab."""
    if (
        not isinstance(rel_posix, str)
        or not rel_posix
        or "\x00" in rel_posix
        or "\\" in rel_posix
        or rel_posix.startswith("/")
        or rel_posix.endswith("/")
    ):
        return False
    parts = rel_posix.split("/")
    for part in parts:
        if not part or part in {".", ".."} or part.startswith(".") or part == "__pycache__":
            return False
    if parts[-1].lower().endswith(".pid"):
        return False
    if len(parts) == 1:
        return parts[0] in STUDY_TOP_LEVEL_REPORTS
    if parts[0] in _STUDY_VISIBLE_TOP_DIRS:
        return True
    return len(parts) >= 4 and parts[0] == "experiments" and parts[2] == "workspace"


def _study_file_sort_key(rel_posix: str) -> tuple[int, str]:
    rank = _STUDY_PRIMARY_RANK.get(rel_posix)
    if rank is not None:
        return (rank, rel_posix.lower())
    if rel_posix.startswith("research/imported/"):
        return (6, rel_posix.lower())
    if rel_posix.startswith("research/project_inputs/"):
        return (8, rel_posix.lower())
    if rel_posix.startswith("research/"):
        return (7, rel_posix.lower())
    if rel_posix.startswith("paper/"):
        return (9, rel_posix.lower())
    if rel_posix.startswith(("figures/", "plots/")):
        return (10, rel_posix.lower())
    if rel_posix.startswith("workspace/"):
        return (11, rel_posix.lower())
    if rel_posix.startswith(("deliverables/", "artifacts/")):
        return (12, rel_posix.lower())
    if rel_posix.startswith("experiments/"):
        return (13, rel_posix.lower())
    if rel_posix.startswith("swarm_results/"):
        return (14, rel_posix.lower())
    return (15, rel_posix.lower())


def _iter_study_files(base_dir: Path, *, limit: int) -> list[tuple[Path, Path]]:
    """Collect user-facing files in a study directory in priority order, rejecting symlinks."""
    from ..linked_folders import iter_workspace_files

    if limit <= 0 or not base_dir.is_dir() or base_dir.is_symlink():
        return []
    resolved_root = base_dir.resolve()
    candidates: list[tuple[Path, Path]] = []
    seen: set[str] = set()

    def _add(cand: Path, rel: Path) -> None:
        if len(candidates) >= limit:
            return
        rel_posix = rel.as_posix()
        if rel_posix in seen or not is_visible_study_file(rel_posix):
            return
        try:
            if cand.is_symlink() or not cand.is_file():
                return
            if not cand.resolve().is_relative_to(resolved_root):
                return
        except OSError:
            return
        seen.add(rel_posix)
        candidates.append((cand, rel))

    for name in (
        "RESULTS_INDEX.md",
        "STUDY_LEDGER.md",
        "claim_summary.md",
        "report.md",
        "research_report.json",
    ):
        _add(resolved_root / name, Path(name))

    def _walk_subdir(sub_dir: Path, rel_prefix: Path) -> None:
        if len(candidates) >= limit:
            return
        try:
            if sub_dir.is_symlink() or not sub_dir.is_dir():
                return
            if not sub_dir.resolve().is_relative_to(resolved_root):
                return
        except OSError:
            return
        for cand, rel in iter_workspace_files(
            sub_dir, limit=limit - len(candidates), ignore_build_artifacts=False
        ):
            _add(cand, rel_prefix / rel)

    for folder in (
        "research",
        "paper",
        "figures",
        "plots",
        "workspace",
        "deliverables",
        "artifacts",
    ):
        _walk_subdir(resolved_root / folder, Path(folder))

    exp_root = resolved_root / "experiments"
    try:
        exp_ok = (
            len(candidates) < limit
            and not exp_root.is_symlink()
            and exp_root.is_dir()
            and exp_root.resolve().is_relative_to(resolved_root)
        )
    except OSError:
        exp_ok = False
    if exp_ok:
        for exp_dir in sorted(exp_root.iterdir()):
            if len(candidates) >= limit:
                break
            if exp_dir.name.startswith(".") or exp_dir.is_symlink() or not exp_dir.is_dir():
                continue
            _walk_subdir(exp_dir / "workspace", Path("experiments") / exp_dir.name / "workspace")

    _walk_subdir(resolved_root / "swarm_results", Path("swarm_results"))
    candidates.sort(key=lambda pair: _study_file_sort_key(pair[1].as_posix()))
    return candidates


def resolve_safe_file(root: Path, requested: str) -> tuple[Path, str]:
    """Validate and resolve a relative path strictly inside ``root`` without symlinks."""
    if not isinstance(requested, str) or not requested.strip() or "\x00" in requested:
        raise ValueError("Specify a valid relative file path")
    relative = normalize_relative_path(
        requested.strip().replace("\\", "/"),
        allow_hidden=False,
        allow_root=False,
    )
    resolved_root = root.resolve()
    if root.is_symlink():
        raise ValueError("Workspace root cannot be a symlink")
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError("Symlinked workspace files cannot be viewed inline")
    resolved = cursor.resolve()
    if not resolved.is_relative_to(resolved_root):
        raise ValueError("File path escapes the workspace directory")
    if not resolved.is_file():
        raise ValueError("File is missing")
    return resolved, relative.as_posix()
