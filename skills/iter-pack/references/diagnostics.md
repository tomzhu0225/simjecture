# Diagnostics and data

## Install and repeat the demo

From a Simjecture deployment checkout:

```sh
simjecture install iter-pack
simjecture doctor --profile iter-pack
```

The GUI provides **Research tools → ITER pack · diagnostics & data → Install**.
The readiness check runs in the configured execution backend and saves plots and
JSON under `.runtime/deployment/preflights/iter-pack-1.0/`. Use the **Run demo**
button to re-run it; any configured agent can then prepare studies.

Prerequisites: Linux, git, and a C compiler for the two pinned CHERAB extensions.
System Python 3.11/3.12 with venv/pip is used when available; otherwise the
existing Micromamba bootstrap provisions a project-local Python 3.12. No root, GPU, cluster scheduler or ITER account
is required for the offline demo. The separate runtime is
`.runtime/iter-pack-1.0`; never install these older numerical dependencies into
Simjecture's own Python environment. Existing unmanaged directories are preserved.
An interrupted managed install may be retried; `--repair` repairs a managed prefix.

CHERAB 1.5.0 requires Raysect 0.8.1.post1 and NumPy 1.x. Do not independently upgrade
Raysect to 0.9. Pinned direct dependencies and source revisions are in
`../scripts/requirements.txt` relative to the skill root's references directory.
The build record and installed-requirements file record the resolved environment.

To run manually on the host, change to a fresh output directory and execute:

```sh
/path/to/.runtime/iter-pack-1.0/bin/python /path/to/skills/iter-pack/examples/diagnostics_demo.py
```

## Interfaces and usage notes

- CHERAB models distributions, emitting plasma, atomic models, and observers;
  Raysect traces rays through geometry. Building a synthetic camera signal
  requires spatial interpolation, emission physics, and optics in addition to
  density and temperature arrays.
- The offline continuum example uses CHERAB's free-free model. Line radiation,
  charge exchange, and other ADAS-dependent models require the matching atomic
  data files staged locally before running offline.
- `imas.IDSFactory('3.39.0')` builds DD3 structures; open **both** writer and
  reader with `imas.DBEntry(..., dd_version='3.39.0')`, since DD4 defaults do
  not automatically convert DD3 data.
- CHERAB-IMAS bolometer geometry requires DD4.1+. `datasets.bolometer_moc()`
  generates upstream mock data offline (three five-channel cameras via
  `load_bolometers(path, parent=world)`) rather than full ITER hardware geometry.
- CHERAB-ITER's compiled JOREK geometry function `py_fourier_mode` accepts
  **degrees** rather than radians. Its upstream database examples default to
  `/work/imas/shared/...` or UDA; point scripts to locally available datasets.
- `imas-validator` checks IMAS schema structure with configurable rule sets
  tailored to your target IDS.
- For Monte Carlo camera and tomography workflows, vary ray sample counts,
  report sampling uncertainty, and record the observation matrix and
  regularization settings.

## Upstream material

- https://www.cherab.info/ (models, observers, demonstrations)
- https://www.raysect.org/ (optics, ray tracing, multicore execution)
- https://github.com/cherab/imas (public sample datasets and adapters)
- https://github.com/cherab/iter (ITER-specific source and demos)
- https://github.com/iterorganization/IMAS-Python
- https://github.com/iterorganization/IMAS-Validator

CHERAB-IMAS provides public sample datasets (`datasets.iter_solps()`,
`iter_jorek()`, and `iter_jintrac()`) fetched from Zenodo and cached locally
(check archive sizes and provenance before downloading). Work with these tools
directly through their upstream Python APIs, docstrings, and examples.
