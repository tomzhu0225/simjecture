# Electromechanical MBD and CAD-FEM Capabilities

Simjecture provides two self-contained, `uv`-installable capabilities for mechanical and
electromechanical product modeling (such as miniature circuit breakers, relays, and
articulated actuators):

- **`mujoco-mbd-1.0`** (`simjecture install mujoco-mbd`): 3D multibody dynamics with
  closed-loop linkage constraints (`<connect>`), springs, hard mechanical stops, contact
  impact, and implicit trip-free sear release (`eq_active`) using MuJoCo.
- **`cad-fem-1.0`** (`simjecture install cad-fem`): Parametric OpenCASCADE 3D CAD
  (`build123d`) with ISO-10303 STEP/STL exchange, Gmsh 3D tetrahedral meshing, and 3D
  structural elasticity, electro-thermal Joule heating, and magnetostatic FEA using
  `scikit-fem`.

## Installation and Verification

```bash
simjecture install mujoco-mbd
simjecture doctor --profile mujoco-mbd

simjecture install cad-fem
simjecture doctor --profile cad-fem
```

Both profiles run analytical physics preflight checks before marking the runtime ready:

- `mujoco-mbd` checks harmonic-oscillator period accuracy, closed-loop parallelogram
  four-bar linkage closure, and implicit sear release snap opening.
- `cad-fem` checks OpenCASCADE STEP volume round-trip conservation, Gmsh 3D tetrahedral
  meshing, 3D cantilever linear elasticity deflection, and coupled 3D Joule-heating
  temperature rise against the closed-form analytical solution.

## Coupled CAD -> FEA -> MBD Workflow

1. Author moving linkage parts in pivot-local frames using `cad-fem-1.0`, verify
   `shape.is_valid`, and export `.step` and `.stl` geometry plus BOM mass/inertia tables.
2. Mesh compliant parts (such as polymer detent clips or contact blades) directly from
   `.step` in Gmsh and solve 3D elasticity and electro-thermal FEA with `scikit-fem`.
3. Import the exact STL meshes, CAD inertias, and FEA-derived spring/detent stiffnesses
   into `mujoco-mbd-1.0` for time-domain closing, contact-bounce, and trip-free opening
   dynamics.
