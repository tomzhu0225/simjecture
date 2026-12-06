"""Make the documentation figure from retained or regenerated Kepler arrays."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent


def _load_selected_arrays(root: Path) -> dict[int, dict[str, np.ndarray]]:
    selected: dict[int, dict[str, np.ndarray]] = {}
    receipts = sorted((root / "experiments").glob("*.json"))
    for receipt in receipts:
        record = json.loads(receipt.read_text(encoding="utf-8"))
        workspace = root / "experiments" / record["id"] / "workspace"
        npz_path = workspace / "trajectories.npz"
        if not npz_path.exists():
            continue
        with np.load(npz_path, allow_pickle=False) as arrays:
            for n in (256, 2048):
                key = f"e0_n{n}"
                if key + "_t" in arrays:
                    selected[n] = {
                        suffix: arrays[key + suffix].copy()
                        for suffix in ("_t", "_q_kdk", "_q_exact", "_rel_energy")
                    }
    if set(selected) == {256, 2048}:
        return selected

    with tempfile.TemporaryDirectory(prefix="kepler-plot-") as tmp:
        tmp_root = Path(tmp)
        for receipt in receipts:
            if set(selected) == {256, 2048}:
                break
            record = json.loads(receipt.read_text(encoding="utf-8"))
            workspace = root / "experiments" / record["id"] / "workspace"
            result = json.loads((workspace / "result.json").read_text(encoding="utf-8"))
            wanted = {
                c["steps_per_period"]
                for c in result["cases"]
                if c["e"] == 0 and c["steps_per_period"] in (256, 2048)
            } - set(selected)
            if not wanted:
                continue
            run_dir = tmp_root / record["id"]
            run_dir.mkdir(parents=True, exist_ok=True)
            for rel in record["binding"]["inputs"]:
                dest = run_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(workspace / rel, dest)
            command = [sys.executable, record["binding"]["source"], *record["binding"]["args"]]
            subprocess.run(command, cwd=run_dir, check=True, timeout=300)
            with np.load(run_dir / "trajectories.npz", allow_pickle=False) as arrays:
                for n in wanted:
                    key = f"e0_n{n}"
                    selected[n] = {
                        suffix: arrays[key + suffix].copy()
                        for suffix in ("_t", "_q_kdk", "_q_exact", "_rel_energy")
                    }
    if set(selected) != {256, 2048}:
        raise ValueError(f"Missing required Kepler trajectory cases: {sorted(selected)}")
    return selected


def plot(record_dir: Path = HERE / "record", output_dir: Path | None = None) -> None:
    selected = _load_selected_arrays(record_dir)
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 12,
            "axes.spines.top": False,
            "axes.spines.right": False,
        }
    )
    fig, axes = plt.subplots(1, 2, figsize=(11.4, 4.8))
    fig.subplots_adjust(left=0.09, right=0.98, bottom=0.23, top=0.86, wspace=0.3)
    for n, color, label in [
        (256, "#6658d9", "Original test · 256 steps / orbit"),
        (2048, "#16877a", "Fresh repair test · 2,048 steps / orbit"),
    ]:
        data = selected[n]
        time = data["_t"] / (2 * np.pi)
        energy = np.maximum.accumulate(np.abs(data["_rel_energy"]))
        position = np.linalg.norm(data["_q_kdk"] - data["_q_exact"], axis=1)
        axes[0].semilogy(time, np.maximum(energy, 1e-16), color=color, lw=1.35, label=label)
        axes[1].plot(time, position, color=color, lw=2)
    axes[0].axhline(0.001, color="#bd4b4b", ls="--", lw=1.5)
    axes[0].text(0.4, 0.001 * 1.8, "Energy criterion: 0.001", color="#9f3636", fontsize=10)
    axes[0].set(
        title="Energy stays within the criterion",
        ylabel="Maximum relative energy error so far",
        ylim=(1e-13, 1e-2),
    )
    axes[1].axhline(0.01, color="#bd4b4b", ls="--", lw=1.5)
    axes[1].text(0.4, 0.0107, "Position criterion: 0.01a", color="#9f3636", fontsize=10)
    axes[1].set(
        title="Position error exceeds the bound", ylabel="Position error / a", ylim=(0, 0.029)
    )
    fig.legend(
        *axes[0].get_legend_handles_labels(),
        loc="lower center",
        bbox_to_anchor=(0.54, 0.01),
        ncol=2,
        frameon=False,
        fontsize=9.5,
    )
    for ax in axes:
        ax.set(xlabel="Time / orbital period", xlim=(0, 20))
        ax.grid(alpha=0.15)
    output = output_dir if output_dir is not None else HERE.parents[1] / "docs/_static/demos"
    output.mkdir(parents=True, exist_ok=True)
    for suffix in ("png", "pdf"):
        fig.savefig(output / f"kepler-energy.{suffix}", dpi=180, bbox_inches="tight")
    plt.close(fig)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--record-dir",
        type=Path,
        default=HERE / "record",
        help="Path to the Kepler record directory",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Output directory for kepler-energy.{png,pdf}",
    )
    args = parser.parse_args(argv)
    plot(record_dir=args.record_dir, output_dir=args.output_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
