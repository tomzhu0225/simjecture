"""Canonical hashing and WarpX version comparison helpers."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _warpx_versions_equivalent(left: str, right: str) -> bool:
    """Treat release spellings such as 26.07 and Python metadata 26.7 as equal."""

    try:
        return tuple(int(part) for part in left.split(".")) == tuple(
            int(part) for part in right.split(".")
        )
    except ValueError:
        return left == right
