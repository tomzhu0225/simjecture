"""Resolve reviewer settings without borrowing another backend's connection."""

from __future__ import annotations


def review_route(
    backend: str,
    executable: str,
    provider_config: str | None,
    *,
    judge_backend: str | None = None,
    judge_executable: str | None = None,
    judge_provider_config: str | None = None,
) -> dict[str, str | None]:
    selected = judge_backend or backend
    same_backend = selected == backend
    return {
        "backend": selected,
        "executable": judge_executable or (executable if same_backend else selected),
        "provider_config": judge_provider_config or (provider_config if same_backend else None),
    }
