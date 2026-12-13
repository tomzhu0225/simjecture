"""Unit tests for Layer-0 ``conjecture_solver.path_safety`` containment helpers."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from conjecture_solver.path_safety import (
    assert_no_symlink_ancestors,
    normalize_relative_path,
    resolve_contained_file,
    resolve_contained_path,
    validate_identifier,
)


def test_normalize_relative_path_accepts_valid_and_strips_dot_slash() -> None:
    assert normalize_relative_path("a/b/c.txt") == Path("a/b/c.txt")
    assert normalize_relative_path("./a/b.txt") == Path("a/b.txt")
    assert normalize_relative_path("./././nested/./file.json") == Path("nested/file.json")
    assert normalize_relative_path(Path("sub/data.csv")) == Path("sub/data.csv")
    assert normalize_relative_path(".hidden.pdf", allow_hidden=True) == Path(".hidden.pdf")
    assert normalize_relative_path("./.hidden/file.txt", allow_hidden=True) == Path(
        ".hidden/file.txt"
    )
    assert normalize_relative_path(".", allow_root=True) == Path(".")
    assert normalize_relative_path("./", allow_root=True) == Path(".")
    assert normalize_relative_path("././", allow_root=True) == Path(".")


@pytest.mark.parametrize(
    "bad",
    [
        "",
        ".",
        "./",
        "./.",
        "..",
        "../secret.txt",
        "./../secret.txt",
        "././../main.pdf",
        "a/b/..",
        "a/../b",
        "/etc/passwd",
        "//server/share/file",
        "\\\\server\\share\\file",
        "C:relative.txt",
        "C:/Windows/win.ini",
        "C:\\Windows\\win.ini",
        "good\x00evil.txt",
        "\x00",
        "sub\\..\\escape",
        "a\\b\\c.zmx",
        "file\\name.txt",
        "file.txt:ads",
        "file.txt:$DATA",
        "sub/data:stream.txt",
        ":hidden",
        "CON",
        "con",
        "PRN",
        "AUX.json",
        "nul.txt",
        "NUL.tar.gz",
        "COM1",
        "com9.log",
        "LPT1",
        "lpt9.dat",
        "sub/nul.txt",
        "con/file.txt",
        "CON .txt",
        "trailing.",
        "trailing..",
        "file.txt ",
        "sub/dir /file.txt",
        "sub/trailing./file.txt",
        " ",
        ". ",
    ],
)
def test_normalize_relative_path_rejects_unsafe_inputs(bad: str) -> None:
    with pytest.raises(ValueError):
        normalize_relative_path(bad)


def test_normalize_relative_path_accepts_safe_windows_lookalikes() -> None:
    for safe in (
        "console.txt",
        "null.txt",
        "com10.txt",
        "lpt0.txt",
        "auxiliary.py",
        ".con",
        "Two Coils.cst",
        "data.v1.2.csv",
        "dir/file with spaces.txt",
    ):
        assert normalize_relative_path(safe) == Path(safe)
    with pytest.raises(ValueError):
        normalize_relative_path(Path("sub\\..\\escape"))


def test_normalize_relative_path_rejects_empty_even_with_allow_root() -> None:
    with pytest.raises(ValueError):
        normalize_relative_path("", allow_root=True)
    with pytest.raises(ValueError):
        normalize_relative_path(123, allow_root=True)  # type: ignore[arg-type]


def test_normalize_relative_path_hidden_enforcement_without_lstrip_bug() -> None:
    # A buggy `.lstrip("./")` would turn ".hidden.pdf" into "hidden.pdf" and bypass checks.
    with pytest.raises(ValueError):
        normalize_relative_path(".hidden.pdf", allow_hidden=False)
    with pytest.raises(ValueError):
        normalize_relative_path("./.hidden.pdf", allow_hidden=False)
    with pytest.raises(ValueError):
        normalize_relative_path("dir/.secret/data.json", allow_hidden=False)
    assert normalize_relative_path("dir/visible.pdf", allow_hidden=False) == Path(
        "dir/visible.pdf"
    )


def test_assert_no_symlink_ancestors_and_resolve_contained_path(tmp_path: Path) -> None:
    root = tmp_path / "sandbox"
    (root / "real").mkdir(parents=True)
    target = root / "real" / "ok.txt"
    target.write_text("hello", encoding="utf-8")

    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    # Internal file symlink and directory symlink aliases must be rejected before resolve().
    (root / "file_link.txt").symlink_to(target)
    (root / "dir_link").symlink_to(root / "real", target_is_directory=True)
    (root / "alias_dot").symlink_to(root, target_is_directory=True)
    (root / "escape_link.txt").symlink_to(outside)

    assert resolve_contained_path(root, "real/ok.txt") == target.resolve()
    assert resolve_contained_path(root, ".", allow_root=True) == root.resolve()

    with pytest.raises(ValueError):
        resolve_contained_path(root, ".", allow_root=False)
    with pytest.raises(ValueError):
        resolve_contained_path(root, "file_link.txt")
    with pytest.raises(ValueError):
        resolve_contained_path(root, "dir_link/ok.txt")
    with pytest.raises(ValueError):
        resolve_contained_path(root, "alias_dot/real/ok.txt")
    with pytest.raises(ValueError):
        resolve_contained_path(root, "escape_link.txt")
    with pytest.raises(ValueError):
        resolve_contained_path(root, "alias_dot", allow_symlinks=True, allow_root=False)

    # Symlinked root itself is rejected when check_root=True.
    root_link = tmp_path / "root_link"
    root_link.symlink_to(root, target_is_directory=True)
    with pytest.raises(ValueError):
        assert_no_symlink_ancestors(root_link, Path("real/ok.txt"), check_root=True)
    assert_no_symlink_ancestors(root_link, Path("real/ok.txt"), check_root=False)


def test_resolve_contained_path_rejects_symlink_loops(tmp_path: Path) -> None:
    root = tmp_path / "loop_root"
    root.mkdir()
    (root / "a").symlink_to(root / "b")
    (root / "b").symlink_to(root / "a")

    with pytest.raises(ValueError):
        resolve_contained_path(root, "a")
    with pytest.raises(ValueError):
        resolve_contained_path(root, "a/child", allow_symlinks=True)


def test_resolve_contained_file_regular_fifo_and_max_bytes(tmp_path: Path) -> None:
    root = tmp_path / "files"
    root.mkdir()
    regular = root / "data.json"
    regular.write_bytes(b"0123456789")
    (root / "subdir").mkdir()

    assert resolve_contained_file(root, "data.json", max_bytes=10) == regular.resolve()
    with pytest.raises(ValueError):
        resolve_contained_file(root, "data.json", max_bytes=9)
    with pytest.raises(ValueError):
        resolve_contained_file(root, "subdir")
    with pytest.raises(FileNotFoundError):
        resolve_contained_file(root, "missing.json")

    if hasattr(os, "mkfifo"):
        fifo = root / "pipe"
        os.mkfifo(fifo)
        with pytest.raises(ValueError):
            resolve_contained_file(root, "pipe")


@pytest.mark.parametrize(
    "valid",
    ["exp_001", "job-abc.123", "A", "0a_b-c.d"],
)
def test_validate_identifier_accepts_safe_ids(valid: str) -> None:
    assert validate_identifier(valid) == valid


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        123,
        True,
        "",
        ".",
        "..",
        ".hidden",
        "../escape",
        "a/b",
        "a\\b",
        "bad\x00id",
        "bad\n",
        "a" * 129,
    ],
)
def test_validate_identifier_rejects_unsafe_values(invalid: object) -> None:
    with pytest.raises(ValueError):
        validate_identifier(invalid, label="job_id")
