"""Safe inline file viewer, diff tracking, and turn baselines for workspace files.

All file reads enforce strict directory containment, reject symlinks at every path
segment, bound inline payloads, and never execute or unsafely render file contents.
"""

from __future__ import annotations

from pathlib import Path

from ._file_viewer_baselines import (
    _DIFF_STAT_CACHE as _DIFF_STAT_CACHE,
)
from ._file_viewer_baselines import (
    _capture_dir_baseline as _capture_dir_baseline,
)
from ._file_viewer_baselines import (
    _compute_diff_stats as _compute_diff_stats,
)
from ._file_viewer_baselines import (
    _describe_single_root as _describe_single_root,
)
from ._file_viewer_baselines import (
    _latest_baseline as _latest_baseline,
)
from ._file_viewer_baselines import (
    _snapshot_text as _snapshot_text,
)
from ._file_viewer_baselines import (
    _structured_diff as _structured_diff,
)
from ._file_viewer_baselines import (
    capture_file_baseline,
    describe_project_files,
)
from ._file_viewer_paths import (
    _STUDY_PRIMARY_RANK as _STUDY_PRIMARY_RANK,
)
from ._file_viewer_paths import (
    _STUDY_VISIBLE_TOP_DIRS as _STUDY_VISIBLE_TOP_DIRS,
)
from ._file_viewer_paths import (
    IMAGE_SUFFIXES,
    LANGUAGE_BY_SUFFIX,
    MARKDOWN_SUFFIXES,
    MAX_BASELINE_BYTES,
    MAX_CSV_COLS,
    MAX_CSV_ROWS,
    MAX_DIFF_LINES,
    MAX_INLINE_BYTES,
    STUDY_TOP_LEVEL_REPORTS,
    STUDY_VISIBLE_DIR_PREFIXES,
    TABLE_SUFFIXES,
    WRITING_EDITABLE_SUFFIXES,
    file_category,
    file_language,
    is_visible_study_file,
)
from ._file_viewer_paths import (
    _file_sha256 as _file_sha256,
)
from ._file_viewer_paths import (
    _is_binary_bytes as _is_binary_bytes,
)
from ._file_viewer_paths import (
    _iter_study_files as _iter_study_files,
)
from ._file_viewer_paths import (
    _load_json as _load_json,
)
from ._file_viewer_paths import (
    _normalize_study_rel_path as _normalize_study_rel_path,
)
from ._file_viewer_paths import (
    _study_file_sort_key as _study_file_sort_key,
)
from ._file_viewer_paths import (
    _trim_incomplete_utf8_tail as _trim_incomplete_utf8_tail,
)
from ._file_viewer_paths import (
    resolve_safe_file as _resolve_safe_file,
)
from ._file_viewer_renderers import (
    _parse_table as _parse_table,
)
from ._file_viewer_renderers import (
    _read_pdf_view as _read_pdf_view,
)
from ._file_viewer_renderers import (
    _read_snapshot_version_text as _read_snapshot_version_text,
)
from ._file_viewer_renderers import (
    read_file_view,
)


def resolve_safe_file(root: Path, requested: str) -> tuple[Path, str]:
    """Validate and resolve a relative path strictly inside ``root`` without symlinks."""
    if root.is_symlink():
        raise ValueError("Workspace root cannot be a symlink")
    return _resolve_safe_file(root, requested)


__all__ = [
    "IMAGE_SUFFIXES",
    "LANGUAGE_BY_SUFFIX",
    "MARKDOWN_SUFFIXES",
    "MAX_BASELINE_BYTES",
    "MAX_CSV_COLS",
    "MAX_CSV_ROWS",
    "MAX_DIFF_LINES",
    "MAX_INLINE_BYTES",
    "STUDY_TOP_LEVEL_REPORTS",
    "STUDY_VISIBLE_DIR_PREFIXES",
    "TABLE_SUFFIXES",
    "WRITING_EDITABLE_SUFFIXES",
    "capture_file_baseline",
    "describe_project_files",
    "file_category",
    "file_language",
    "is_visible_study_file",
    "read_file_view",
    "resolve_safe_file",
]
