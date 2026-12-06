"""Stdlib-only atomic JSON persistence and deterministic content fingerprinting."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def put(path: str | Path, value: Any) -> None:
    target = Path(path)
    temp = target.with_name("." + target.name + "." + uuid.uuid4().hex)
    with temp.open("w") as handle:
        json.dump(value, handle, indent=2, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, target)
