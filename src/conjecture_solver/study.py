"""Launch an agent-owned study; minimal is the default for new studies."""

from __future__ import annotations

from .study_cli import _run, configure_parser, main, run
from .study_contract import (
    MODES,
    PreparedStudyLaunch,
    StudyMode,
    persist_study_launch_record,
    prepare_study_launch,
    selected_mode,
)

__all__ = [
    "MODES",
    "PreparedStudyLaunch",
    "StudyMode",
    "_run",
    "configure_parser",
    "main",
    "persist_study_launch_record",
    "prepare_study_launch",
    "run",
    "selected_mode",
]

if __name__ == "__main__":
    raise SystemExit(main())
