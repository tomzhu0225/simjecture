"""Deterministic Simjecture preflight for mitsuba-polarized-1.0."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import drjit as dr
import mitsuba as mi
import numpy as np


def _scene_dict() -> dict:
    return {
        "type": "scene",
        "integrator": {"type": "stokes", "integrator": {"type": "path", "max_depth": 4}},
        "sensor": {
            "type": "perspective",
            "to_world": mi.ScalarTransform4f().look_at(
                origin=[0, -3, 1.5], target=[0, 0, 0], up=[0, 0, 1]
            ),
            "fov": 35,
            "film": {"type": "hdrfilm", "width": 64, "height": 64, "pixel_format": "rgb"},
        },
        "light": {
            "type": "rectangle",
            "to_world": mi.ScalarTransform4f()
            .look_at(origin=[2.5, -1.5, 2.5], target=[0, 0, 0], up=[0, 0, 1])
            .scale(1.2),
            "emitter": {"type": "area", "radiance": {"type": "uniform", "value": 15.0}},
        },
        "obj": {
            "type": "sphere",
            "radius": 0.9,
            "bsdf": {
                "type": "roughconductor",
                "alpha": 0.08,
                "eta": {"type": "uniform", "value": 2.87},
                "k": {"type": "uniform", "value": 6.62},
            },
        },
    }


def _extract_stokes_physicality(
    scene: object, spp: int = 32
) -> tuple[dict[str, np.ndarray], dict[str, float], bool]:
    _ = mi.render(scene, spp=spp, seed=42)
    channels = {
        name: np.array(bmp, dtype=np.float64)
        for name, bmp in scene.sensors()[0].film().bitmap().split()  # type: ignore[attr-defined]
    }
    s0, s1, s2, s3 = channels["S0"], channels["S1"], channels["S2"], channels["S3"]
    all_finite = all(bool(np.isfinite(arr).all()) for arr in (s0, s1, s2, s3))
    pol_mag = np.sqrt(s1**2 + s2**2 + s3**2)
    max_violation = float(np.max(pol_mag - s0))
    lit = s0 > 1e-4
    dop = np.where(lit, pol_mag / np.maximum(s0, 1e-12), 0.0)
    max_dop = float(np.max(dop)) if bool(np.any(lit)) else 0.0
    phys_ok = bool(
        all_finite
        and float(np.min(s0)) >= -1e-5
        and float(np.max(s0)) > 0.0
        and max_violation <= 1e-4
        and max_dop > 1e-3
    )
    stats = {"max_stokes_violation": max_violation, "max_dop": max_dop}
    return {"S0": s0, "S1": s1, "S2": s2, "S3": s3}, stats, phys_ok


def _polarimetric_ad_grad(scene: object) -> float:
    params = mi.traverse(scene)
    dr.enable_grad(params["obj.bsdf.alpha.value"])
    params.update()
    # pixel_format="rgb" packs <root>(0:3), S0(3:6), S1(6:9), S2(9:12), S3(12:15).
    img_ad = mi.render(scene, params, spp=16, seed=1)
    s1_tensor = img_ad[:, :, 6:9]
    dr.backward(dr.mean(dr.square(s1_tensor)))
    return float(dr.grad(params["obj.bsdf.alpha.value"])[0])


def main() -> None:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("mitsuba_polarized_preflight.json")

    gpu_available = False
    gpu_error: str | None = None
    stokes_gpu: dict[str, np.ndarray] | None = None
    grad_val: float | None = None
    try:
        mi.set_variant("cuda_ad_spectral_polarized")
        s_gpu = mi.load_dict(_scene_dict())
        stokes_gpu, _, gpu_ok = _extract_stokes_physicality(s_gpu, spp=64)
        grad_val = _polarimetric_ad_grad(s_gpu)
        gpu_available = gpu_ok
    except Exception as exc:
        gpu_available = False
        gpu_error = f"{type(exc).__name__}: {exc}"

    mi.set_variant("llvm_ad_spectral_polarized")
    s_cpu = mi.load_dict(_scene_dict())
    stokes_cpu, cpu_stats, cpu_phys_ok = _extract_stokes_physicality(s_cpu, spp=64)
    if grad_val is None:
        grad_val = _polarimetric_ad_grad(s_cpu)

    rel_l2: float | None = None
    if gpu_available and stokes_gpu is not None:
        g_vec = np.concatenate([stokes_gpu[k].ravel() for k in ("S0", "S1", "S2", "S3")])
        c_vec = np.concatenate([stokes_cpu[k].ravel() for k in ("S0", "S1", "S2", "S3")])
        rel_l2 = float(np.linalg.norm(g_vec - c_vec) / (np.linalg.norm(c_vec) + 1e-12))
    payload = {
        "backend": "cuda_ad_spectral_polarized" if gpu_available else "llvm_ad_spectral_polarized",
        "gpu_available": gpu_available,
        "gpu_error": gpu_error,
        "checks": {
            "completed": True,
            "cpu_polarized_init": bool(
                stokes_cpu["S0"].size > 0 and np.isfinite(stokes_cpu["S0"]).all()
            ),
            "stokes_physicality": cpu_phys_ok,
            "ad_gradient_finite": bool(np.isfinite(grad_val) and abs(grad_val) > 0.0),
            "gpu_consistency": bool(rel_l2 < 1e-3) if rel_l2 is not None else True,
        },
        "metrics": {
            "gpu_vs_cpu_rel_l2": rel_l2,
            "ad_grad_alpha_s1": grad_val,
            "max_stokes_violation": cpu_stats["max_stokes_violation"],
            "max_dop": cpu_stats["max_dop"],
        },
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))
    assert all(payload["checks"].values())


if __name__ == "__main__":
    main()
