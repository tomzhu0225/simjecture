---
name: mujoco-mbd
description: 3D multibody dynamics, closed-loop linkages, springs, contact impact, and trip-free mechanism simulation (`mujoco-mbd-1.0`).
---

# MuJoCo MBD (`mujoco-mbd-1.0`)

Use this capability for time-domain 3D rigid-body and rigid-flexible multibody dynamics
(MBD) of articulated mechanical assemblies such as circuit-breaker operating mechanisms,
over-center toggle linkages, spring-actuated latches, and contact-bounce dynamics.

## Provisioned Runtime

- Capability ID: `mujoco-mbd-1.0`
- Install: `simjecture install mujoco-mbd`
- Verify: `simjecture doctor --profile mujoco-mbd`
- Key packages: `mujoco`, `numpy`, `scipy`, `trimesh`, `matplotlib`, `imageio`, `pillow`

## Recommended Workflow

1. Run `examples/preflight_mujoco_mbd.py` first to verify analytical harmonic-oscillator
   period accuracy, closed-loop four-bar `<connect>` closure against exact circle-circle
   kinematics, and implicit `<equality><joint>` sear-release dynamics.
2. Author CAD parts in pivot-local coordinate frames (e.g., via `cad-fem-1.0`) and import
   exact CAD volumes, centers of mass, and diagonal inertias into MJCF in SI meters/kg.
3. Initialize `qpos` to an exact kinematically closed configuration before calling
   `mj_forward`, and verify `<connect>` site residual `< 1e-4 m` before stepping.
4. Use MuJoCo's `implicitfast` integrator (`timestep <= 5e-5 s`) with explicit hard-stop
   `solreflimit` parameters and native `data.eq_active` toggles for latch/sear release
   instead of stiff explicit `qfrc_applied` springs on sub-gram linkage parts.

## Modeling Guidance

Read `references/switchgear-mechanisms.md` for closed-loop four-bar initialization,
armature conditioning of miniature sub-gram links, hard-stop `solreflimit` calibration,
and rigid-flexible FEA stress overlay workflows.
