"""Preflight physics oracle for mujoco-mbd-1.0.

Verifies:
  1. MuJoCo runtime import and version.
  2. Harmonic oscillator analytical period T = 2*pi*sqrt(m/k) (< 0.5% error).
  3. Closed-loop 4-bar linkage <connect> constraint matching exact analytical closure.
  4. Implicit <equality><joint> sear lock + dynamic eq_active=0 trip-free snap release.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import mujoco
import numpy as np


def _check_harmonic_oscillator() -> tuple[bool, dict[str, float]]:
    m_kg, k_nm = 0.05, 50.0
    t_exact = 2.0 * math.pi * math.sqrt(m_kg / k_nm)
    xml = f"""<mujoco>
      <option timestep="0.0001" integrator="RK4" gravity="0 0 0"/>
      <worldbody>
        <body name="mass" pos="0 0 0">
          <inertial pos="0 0 0" mass="{m_kg}" diaginertia="1e-5 1e-5 1e-5"/>
          <joint name="x" type="slide" axis="1 0 0" stiffness="{k_nm}" damping="0"/>
          <geom type="sphere" size="0.01"/>
        </body>
      </worldbody>
    </mujoco>"""
    model = mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(model)
    data.qpos[0] = 0.01
    mujoco.mj_forward(model, data)
    steps = int(round((0.5 * t_exact) / model.opt.timestep))
    for _ in range(steps):
        mujoco.mj_step(model, data)
    rel_err = abs(float(data.qpos[0]) + 0.01) / 0.01
    metrics = {"T_exact_s": round(t_exact, 5), "half_period_rel_err": round(rel_err, 6)}
    return rel_err < 5e-3, metrics


def _check_fourbar_closure() -> tuple[bool, dict[str, float]]:
    xml = """<mujoco>
      <compiler angle="radian" coordinate="local"/>
      <option timestep="0.0005" integrator="implicitfast" gravity="0 0 0" iterations="80"/>
      <worldbody>
        <body name="crank" pos="0 0 0">
          <inertial pos="0.01 0 0" mass="0.01" diaginertia="1e-6 1e-6 1e-6"/>
          <joint name="j_crank" type="hinge" axis="0 0 1"/>
          <body name="coupler" pos="0 0.02 0">
            <inertial pos="0.02 0 0" mass="0.01" diaginertia="1e-6 1e-6 1e-6"/>
            <joint name="j_coupler" type="hinge" axis="0 0 1"/>
            <site name="s_c" pos="0.04 0 0" size="0.001"/>
          </body>
        </body>
        <body name="rocker" pos="0.04 0 0">
          <inertial pos="0 0.01 0" mass="0.01" diaginertia="1e-6 1e-6 1e-6"/>
          <joint name="j_rocker" type="hinge" axis="0 0 1"/>
          <site name="s_r" pos="0 0.02 0" size="0.001"/>
        </body>
      </worldbody>
      <equality>
        <connect body1="coupler" body2="rocker" anchor="0.04 0 0" solref="0.001 1"/>
      </equality>
      <actuator><position joint="j_crank" kp="2.0" kv="0.05"/></actuator>
    </mujoco>"""
    model = mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(model)
    s_c = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_SITE, "s_c")
    s_r = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_SITE, "s_r")
    target = 0.45
    data.ctrl[0] = target
    for _ in range(400):
        mujoco.mj_step(model, data)
    ang_err = abs(float(data.qpos[2] - data.qpos[0]))
    gap_m = float(np.linalg.norm(data.site_xpos[s_c] - data.site_xpos[s_r]))
    ok = ang_err < 2e-3 and gap_m < 1e-4 and abs(float(data.qpos[0]) - target) < 0.05
    metrics = {
        "crank_rad": round(float(data.qpos[0]), 5),
        "ang_err_rad": round(ang_err, 6),
        "closure_gap_m": round(gap_m, 7),
    }
    return ok, metrics


def _check_sear_release() -> tuple[bool, dict[str, float]]:
    xml = """<mujoco>
      <compiler angle="radian"/>
      <option timestep="0.0001" integrator="implicitfast" gravity="0 0 0"/>
      <worldbody>
        <body name="carrier" pos="0 0 0">
          <inertial pos="0 0 0" mass="0.005" diaginertia="5e-7 5e-7 5e-7"/>
          <joint name="j_carrier" type="hinge" axis="0 0 1"
                 stiffness="0.1" springref="0.6" damping="0.0002"/>
          <geom type="box" size="0.01 0.002 0.002"/>
        </body>
      </worldbody>
      <equality>
        <joint name="sear" joint1="j_carrier" polycoef="0 0 0 0 0" solref="0.0002 1"/>
      </equality>
    </mujoco>"""
    model = mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(model)
    eq_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_EQUALITY, "sear")
    for _ in range(20):
        mujoco.mj_step(model, data)
    q_latched = float(data.qpos[0])
    data.eq_active[eq_id] = 0
    for _ in range(80):
        mujoco.mj_step(model, data)
    q_released = float(data.qpos[0])
    ok = abs(q_latched) < 2e-3 and q_released > 0.35
    return ok, {"q_latched_rad": round(q_latched, 6), "q_released_rad": round(q_released, 4)}


def main() -> None:
    osc_ok, osc_m = _check_harmonic_oscillator()
    fb_ok, fb_m = _check_fourbar_closure()
    sear_ok, sear_m = _check_sear_release()
    result = {
        "mujoco_version": mujoco.__version__,
        "metrics": {
            "harmonic_oscillator": osc_m,
            "fourbar_closure": fb_m,
            "sear_release": sear_m,
        },
        "checks": {
            "completed": True,
            "mujoco_import": True,
            "harmonic_oscillator_period": osc_ok,
            "fourbar_kinematic_closure": fb_ok,
            "sear_release_trip_free": sear_ok,
        },
    }
    out = Path("mujoco_mbd_preflight.json")
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    assert all(result["checks"].values()), result


if __name__ == "__main__":
    main()
