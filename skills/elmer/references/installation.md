# Install a local Elmer runtime

The installer copies an existing **Linux Elmer installation** (`bin`,
`lib/elmersolver`, `share/elmersolver`) into a managed runtime, installs pinned
Python mesh/analysis packages, and records binaries, solver modules, and
resolved non-system libraries while leaving the source directory untouched.

The exercised upstream build is Elmer 26.2.1, source revision
`a19504ac53ec222e3355e182b08f2ff280c2203a`, with MPI and Hypre enabled; computation
has been exercised with a single process locally. The source is available from
[CSC's Elmer repository](https://github.com/ElmerCSC/elmerfem).
The installation control exercises a steady 2D heat problem. Gmsh's wheel needs the host GLU
library even for headless meshing. Dependencies installed outside standard host
library paths must be resolvable in `LD_LIBRARY_PATH` during installation.

```bash
SIMJECTURE_BOOTSTRAP_PYTHON=/path/to/python3.12 \
  simjecture install elmer --source /path/to/elmer-install
simjecture doctor --profile elmer
```

The tool library uses agent-assisted setup because the installer requires a
prebuilt Elmer directory. Python 3.12+ is required for the pinned scientific
packages. The packaged Python carries its own standard library for isolated
execution while linking against host system libraries. Preserve upstream
license texts from the source Elmer installation.

Standalone invocation from a source checkout:

```bash
export SIMJECTURE_ELMER_HOME="$PWD/.runtime/elmer-0.1/elmer"
export LD_LIBRARY_PATH="$SIMJECTURE_ELMER_HOME/deps"
.runtime/elmer-0.1/bin/python \
  .runtime/elmer-0.1/share/elmer.py solver /path/to/case -- case.sif
```

The optional `share/elmer_em.py wire-demo /tmp/rlc-control --rlc` checks
coupled RLC equations against an independent backward-Euler reference solution.
