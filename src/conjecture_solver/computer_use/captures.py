"""Private screenshot storage shared by browser and Windows control."""

from pathlib import Path

from ..fs_atomic import atomic_write_bytes
from ..path_safety import resolve_contained_path


def screenshot_path(output_dir: Path, name: str) -> Path:
    if "/" in name or "\\" in name:
        raise ValueError("Use a screenshot filename without a directory")
    dest = resolve_contained_path(output_dir, name, allow_hidden=False)
    if dest.exists() and (not dest.is_file() or dest.stat().st_nlink != 1):
        raise ValueError("Screenshot destination must be a regular, unlinked file")
    return dest


def save_screenshot(dest: Path, image: bytes) -> None:
    if not image:
        raise ValueError("No screenshot data was returned")
    # Never truncate through a link, even if a file changed during the capture.
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write_bytes(dest, image, mode=0o600)
