# WarpX photon radiation

WarpX 26.12 supports collisional bremsstrahlung photon production (including
`picmi.BremsstrahlungCollisions` in PICMI) and inverse bremsstrahlung absorption
(separate from quantum synchrotron emission, which requires a QED build such as
`warpx-cpu-26.12`, not the `QED=OFF` CUDA runtime). Inspect the installed
build metadata and source for enabled physics modules.

## Running standalone radiation binaries (hosted workspaces)

In a hosted workspace, call `list_native_tools` to locate the binary and source
tree, inspect `Examples/Tests/collision/`, author your input deck, and run the
binary via `run_command(kind="simulation")` (with postprocessing as
`kind="command"`). Create output directories and declare files to retain across
commands.

## Energy accounting and controlled comparisons

- Keep species distributions, random seed, density, grid, and timestep fixed
  when comparing runs with a collision operator toggled on vs. off.
- Track photon creation, absorption, retained photon energy, and escaped
  boundary energy separately (check `ParticleEnergy` headers carefully: total
  columns already include per-species totals, while mean-energy columns are
  separate). In 1D, record transverse-area normalization explicitly.
- Verify electron + ion + photon energy conservation on a small periodic
  collision-only test (without evolving Maxwell fields) before running coupled
  electromagnetic cases.

## Available Seltzer–Berger tables

Stock WarpX bremsstrahlung ships Seltzer–Berger tables for **Z = 1, 2, 5, and 6**
(H, He, B, C) over electron energies from **1 keV to 2 MeV**. Other elements
(such as aluminum, Z = 13) and energies outside 1 keV–2 MeV are not tabulated
in the stock build—do not substitute another element's table or extrapolate
silently; build a custom binary with validated material tables when another
species is required.

References: [WarpX collision and QED parameters](https://warpx.readthedocs.io/en/latest/usage/parameters.html),
and `Source/Particles/Collision/BinaryCollision/Bremsstrahlung/` and
`Source/Particles/Collision/InverseBremsstrahlung/` in the WarpX source tree.
