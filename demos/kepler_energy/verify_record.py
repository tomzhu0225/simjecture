"""Verify the published Kepler study without model calls or new simulations."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
OMITTABLE_OUTPUTS = frozenset({"trajectories.npz", "errors.png"})


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _verify_case_arrays(arrays: object, case: dict) -> tuple[float, float]:
    key = f"e{case['e']:g}_n{case['steps_per_period']}"
    t, q, exact = (arrays[key + suffix] for suffix in ("_t", "_q_kdk", "_q_exact"))
    energy = arrays[key + "_rel_energy"]
    require(
        bool(np.isfinite(t).all() and np.isfinite(q).all() and np.isfinite(exact).all()),
        f"Non-finite trajectory values for {key}",
    )
    require(bool(np.isfinite(energy).all()), f"Non-finite energy values for {key}")
    require(
        q.shape == exact.shape == (case["sample_count"], 2),
        f"Unexpected trajectory shape for {key}",
    )
    require(len(t) == 20 * case["steps_per_period"] + 1, f"Unexpected sample count for {key}")
    require(
        bool(np.isclose(t[-1], 40 * np.pi, rtol=0, atol=1e-11)),
        f"Unexpected final time for {key}",
    )
    position_error = float(np.linalg.norm(q - exact, axis=1).max())
    energy_error = float(np.abs(energy).max())
    require(
        bool(np.isclose(position_error, case["max_position_error_a"], rtol=1e-12)),
        f"Position error mismatch for {key}",
    )
    require(
        bool(np.isclose(energy_error, case["max_rel_energy_error"], rtol=1e-12)),
        f"Energy error mismatch for {key}",
    )
    if case["e"] == 0:
        reference = np.column_stack((np.cos(t), np.sin(t)))
        require(
            bool(np.allclose(exact, reference, rtol=0, atol=1e-12)),
            f"Circular reference mismatch for {key}",
        )
    return position_error, energy_error


def verify(root: Path = HERE / "record", *, full_arrays: bool = False) -> dict:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    omitted_files = manifest.get("omitted_artifacts", {}).get("files", {})
    for name, digest in manifest["files"].items():
        path = root / name
        if path.resolve().is_relative_to(root.resolve()) is False:
            raise ValueError(f"Record path escapes archive: {name}")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"Record hash mismatch: {name}")
        if path.suffix in {".json", ".md", ".py", ".txt"}:
            require("/home/" not in raw.decode("utf-8"), f"Leaked host path in {name}")

    study = json.loads((root / "research.json").read_text(encoding="utf-8"))
    reviews = [
        json.loads(p.read_text(encoding="utf-8")) for p in (root / "reviews").glob("*.json")
    ]
    approved = [r for r in reviews if r.get("verdict", {}).get("decision") == "approved"]
    require(
        any(r["claim"] == "root" and r["verdict"]["disposition"] == "falsified" for r in approved),
        "The published full-loop demo needs an approved root falsification",
    )
    supported = [
        r for r in approved if r["claim"] != "root" and r["verdict"]["disposition"] == "supported"
    ]
    require(bool(supported), "The published full-loop demo needs a supported repair")
    experiments = {
        p.stem: json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((root / "experiments").glob("*.json"))
    }
    verified_cases, verified_array_cases, counterexamples = 0, 0, []
    for identifier, experiment in experiments.items():
        workspace = root / "experiments" / identifier / "workspace"
        required = set(experiment["binding"]["inputs"]) | set(experiment["outputs"])
        require(
            required <= set(experiment["artifacts"]),
            f"Missing declared artifacts in {identifier}",
        )
        for name, meta in experiment.get("artifacts", {}).items():
            relative = (workspace.relative_to(root) / name).as_posix()
            if name not in required and name.startswith(".cache/fontconfig/"):
                require(
                    omitted_files.get(relative) == meta["sha256"],
                    f"Omitted fontconfig hash mismatch: {relative}",
                )
                continue
            if relative in manifest["files"]:
                actual = hashlib.sha256((workspace / name).read_bytes()).hexdigest()
                require(actual == meta["sha256"], f"Artifact hash mismatch: {relative}")
                continue
            require(name in OMITTABLE_OUTPUTS, f"Unlisted scientific file: {relative}")
            require(
                omitted_files.get(relative) == meta["sha256"],
                f"Omitted output hash mismatch: {relative}",
            )
            artifact_path = workspace / name
            if full_arrays:
                require(artifact_path.exists(), f"Missing full-array output: {relative}")
            if artifact_path.exists():
                actual = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
                require(actual == meta["sha256"], f"Regenerated hash mismatch: {relative}")
        if experiment["status"] != "succeeded":
            continue
        result = json.loads((workspace / "result.json").read_text(encoding="utf-8"))
        trajectories = workspace / "trajectories.npz"
        if full_arrays:
            require(trajectories.exists(), f"Missing trajectories.npz for {identifier}")
        arrays = np.load(trajectories, allow_pickle=False) if trajectories.exists() else None
        try:
            for case in result["cases"]:
                require(
                    case["sample_count"] == 20 * case["steps_per_period"] + 1,
                    f"Unexpected sample count in {identifier}",
                )
                position_error = float(case["max_position_error_a"])
                energy_error = float(case["max_rel_energy_error"])
                require(
                    math.isfinite(position_error) and position_error >= 0.0,
                    f"Invalid position error in {identifier}",
                )
                require(
                    math.isfinite(energy_error) and energy_error >= 0.0,
                    f"Invalid energy error in {identifier}",
                )
                if arrays is not None:
                    position_error, energy_error = _verify_case_arrays(arrays, case)
                    verified_array_cases += 1
                if (
                    experiment.get("commitment") is None
                    and case["e"] in (0.0, 0.3, 0.6)
                    and case["steps_per_period"] in (64, 128, 256, 512)
                    and energy_error < 0.001
                    and position_error > 0.01
                ):
                    counterexamples.append(
                        {"e": case["e"], "steps_per_period": case["steps_per_period"]}
                    )
                verified_cases += 1
        finally:
            if arrays is not None:
                arrays.close()
    require(
        bool(counterexamples),
        "No recorded counterexample meets both parts of the implication",
    )
    for review in supported:
        commitment = json.loads(
            (root / "commitments" / (review["claim"] + ".json")).read_text(encoding="utf-8")
        )
        records = [experiments[i] for i in review["experiments"]]
        require(
            all(
                r["status"] == "succeeded"
                and r["commitment"] == commitment["id"]
                and r["created_at"] >= commitment["created_at"]
                for r in records
            ),
            f"Unsupported commitment execution record for {review['claim']}",
        )
        require(
            all(b in [r["binding"] for r in records] for b in commitment["bindings"]),
            f"Missing committed binding for {review['claim']}",
        )
    array_mode = "full" if verified_array_cases == verified_cases else "compact"
    return {
        "verified_files": len(manifest["files"]),
        "verified_omitted_artifacts": len(omitted_files),
        "verified_numerical_cases": verified_cases,
        "verified_array_cases": verified_array_cases,
        "array_mode": array_mode,
        "counterexamples": counterexamples,
        "completion_policy": study["completion_policy"],
        "accepted_root_disposition": "falsified",
        "supported_repairs": len(supported),
        "scope": "Record integrity and retained numerical checks; no new scientific review.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--record-dir",
        type=Path,
        default=HERE / "record",
        help="Path to the Kepler record directory",
    )
    parser.add_argument(
        "--full-arrays",
        action="store_true",
        help="Require trajectories.npz and errors.png to exist and verify all array samples",
    )
    args = parser.parse_args(argv)
    print(json.dumps(verify(args.record_dir, full_arrays=args.full_arrays), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
