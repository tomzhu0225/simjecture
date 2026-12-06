"""Verify the one-hour minimal-run audit extract, without a solver or model call."""

from __future__ import annotations

import collections
import hashlib
import json
from pathlib import Path


def verify():
    root = (Path(__file__).resolve().parent / "minimal_record").resolve()
    manifest = json.loads((root / "manifest.json").read_text())
    files = manifest["files"]

    def contained(name: str) -> Path:
        path = root / name
        if Path(name).is_absolute() or path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError(f"Record path escapes archive: {name}")
        return path

    for name, digest in files.items():
        if hashlib.sha256(contained(name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Record hash mismatch: {name}")
    records = []
    for path in sorted((root / "experiments").glob("*.json")):
        if path.relative_to(root).as_posix() not in files:
            raise ValueError(f"Unlisted receipt: {path.name}")
        records.append(json.loads(path.read_text()))
    if dict(collections.Counter(r["status"] for r in records)) != manifest["experiments"]:
        raise ValueError("Experiment counts differ from manifest")
    omitted_declared = manifest.get("omitted_declared_files", {})
    for record in records:
        prefix = f"experiments/{record['id']}/workspace/"
        for name, digest in record["binding"]["inputs"].items():
            relative = prefix + name
            path = contained(relative)
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError(f"Retained input differs from binding: {relative}")
        for name, artifact in record.get("artifacts", {}).items():
            relative = prefix + name
            path = contained(relative)
            if (
                path.is_file()
                and hashlib.sha256(path.read_bytes()).hexdigest() != artifact["sha256"]
            ):
                raise ValueError(f"Retained artifact differs from receipt: {relative}")
            omission = omitted_declared.get(relative)
            if omission and omission["sha256"] != artifact["sha256"]:
                raise ValueError(f"Omitted artifact identity differs from receipt: {relative}")
    report = json.loads((root / "research_report.json").read_text())
    if report["completed"] is not False:
        raise ValueError("Expected incomplete minimal-run disposition")
    if any(r.get("verdict", {}).get("decision") == "approved" for r in report["reviews"]):
        raise ValueError("Unexpected approved verdict in minimal-run record")
    methods = [json.loads(p.read_text()) for p in (root / "methods").glob("*.json")]
    return {
        "verified_files": len(manifest["files"]),
        "experiment_statuses": manifest["experiments"],
        "method_decisions": dict(
            collections.Counter(m.get("verdict", {}).get("decision") for m in methods)
        ),
        "completed": False,
        "scientific_outcome": manifest["scientific_outcome"],
        "scope": (
            "Integrity and recorded disposition only; omitted bulk histories prevent "
            "complete numerical replay from this extract."
        ),
    }


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
