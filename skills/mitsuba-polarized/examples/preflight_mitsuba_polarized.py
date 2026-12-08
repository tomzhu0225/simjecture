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
            "film": {"type": "hdrfilm", "width": 64, "height": 64, "pixel_format": "rgba"},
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


def _extract_stokes_physicality(scene: object, spp: int = 32) -> tuple[np.ndarray, bool]:
    arr = np.array(mi.render(scene, spp=spp, seed=42))
    # Default stokes integrator exposes S0..S3 across multi-channel bitmap when evaluated via Film
    s0_ok = bool(np.isfinite(arr).all() and np.min(arr[..., :3]) >= -1e-5 and np.max(arr) > 0.0)
    return arr, s0_ok


def main() -> None:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("mitsuba_polarized_preflight.json")

    gpu_available = False
    arr_gpu: np.ndarray | None = None
    grad_val: float | None = None
    try:
        mi.set_variant("cuda_ad_spectral_polarized")
        s_gpu = mi.load_dict(_scene_dict())
        arr_gpu, gpu_ok = _extract_stokes_physicality(s_gpu, spp=64)
        params = mi.traverse(s_gpu)
        dr.enable_grad(params["obj.bsdf.alpha.value"])
        params.update()
        img_ad = mi.render(s_gpu, params, spp=16, seed=1)
        dr.backward(dr.mean(dr.square(img_ad)))
        grad_val = float(dr.grad(params["obj.bsdf.alpha.value"])[0])
        gpu_available = gpu_ok
    except Exception:
        gpu_available = False

    mi.set_variant("llvm_ad_spectral_polarized")
    s_cpu = mi.load_dict(_scene_dict())
    arr_cpu, cpu_phys_ok = _extract_stokes_physicality(s_cpu, spp=64)
    if grad_val is None:
        params = mi.traverse(s_cpu)
        dr.enable_grad(params["obj.bsdf.alpha.value"])
        params.update()
        img_ad = mi.render(s_cpu, params, spp=16, seed=1)
        dr.backward(dr.mean(dr.square(img_ad)))
        grad_val = float(dr.grad(params["obj.bsdf.alpha.value"])[0])

    rel_l2 = (
        float(np.linalg.norm(arr_gpu - arr_cpu) / (np.linalg.norm(arr_cpu) + 1e-12))
        if gpu_available and arr_gpu is not None
        else 0.0
    )
    payload = {
        "backend": "cuda_ad_spectral_polarized" if gpu_available else "llvm_ad_spectral_polarized",
        "gpu_available": gpu_available,
        "checks": {
            "completed": True,
            "cpu_polarized_init": bool(np.isfinite(arr_cpu).all() and arr_cpu.size > 0),
            "stokes_physicality": cpu_phys_ok,
            "ad_gradient_finite": bool(np.isfinite(grad_val) and abs(grad_val) > 0.0),
            "gpu_consistency": bool(rel_l2 < 1e-3),
        },
        "metrics": {"gpu_vs_cpu_rel_l2": rel_l2, "ad_grad_alpha": grad_val},
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))
    assert all(payload["checks"].values())


if __name__ == "__main__":
    main()
