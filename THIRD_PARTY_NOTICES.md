# Third-party notices

The Cylinder Warp-LBM solver, scripts and validation records under
`src/conjecture_solver/vendor/cylinder_lbm` were contributed by
[Zifei Meng](https://github.com/ZifeiMengSPH) under Apache-2.0. Its LICENSE, NOTICE
and source provenance are preserved in that directory. Simjecture supplies the
installer and execution adapter. NVIDIA Warp is a separately installed dependency;
its package includes its own license and notices.

Simjecture depends on separately distributed open-source
packages, including HTTPX, NumPy, Pydantic, and SciPy. Their licenses are
reported by the installed Python distributions and are not replaced by this
repository's Apache-2.0 license.

WarpX is an optional external simulation capability. The repository contains
integration guidance and independently authored launch and diagnostic code; it
does not relicense WarpX, its binaries, or its dependencies. Consult the WarpX
distribution for its license and required notices.

FLASH is an optional, separately obtained simulation capability. FLASH is not
distributed by this repository. Its upstream terms restrict redistribution and
describe separate commercial-use requirements. Operators must obtain FLASH
from the [official code-request page](https://flash.rochester.edu/site/flashcode/coderequest.html),
review the current license, and keep acquired source, modified source, and built
binaries outside this source distribution. Simjecture's `flash-mhd` skill and
capability metadata do not relicense FLASH.

Optional equation-of-state and opacity packages (atoMEC, Singularity-EOS,
M-ANEOS, Frankfurt FEOS, and Optab) are obtained under their upstream licenses. The
operator-triggered installer may clone and build pinned revisions into a
Git-ignored runtime; this repository still does not relicense those packages or
commit their source, binaries, or atomic databases. Consult each upstream
distribution for its license and required notices.

Frankfurt FEOS 16.7 is GPL-3.0-or-later, available from the
[author-published source archive](https://data.mendeley.com/datasets/6vjsv6v48p/1).
Its source, interpolation data, material database and license remain in the
external runtime. The installer links the query adapter against that library;
the resulting executable is subject to FEOS's GPL terms. No upstream FEOS
source or generated material tables are vendored in this repository.

The material EOS builder also links an independently authored raw Thomas–Fermi
adapter to external FEOS code; the resulting shared library remains subject to
FEOS's upstream terms. Its tin reconstruction is independently implemented from
the cited published equations, with sources and calibration changes recorded in
the model profile. No paper PDF, FLASH source or generated EOS tables are bundled.

Model providers, literature services, and externally supplied guided
commissioning packages are services or inputs rather than sublicensed parts of
this source distribution. Run artifacts must retain the provenance and license
information supplied by their generators.

The optional ITER ecosystem pack downloads CHERAB, Raysect, CHERAB-IMAS,
CHERAB-ITER, IMAS-Python, IMAS-Validator and their dependencies under their
respective upstream licenses. Solver guides refer to separately distributed
JOREK, SOLPS-ITER/EIRENE and DINA-PS. Their component code, data, citation and
redistribution terms remain upstream terms; Simjecture does not relicense them
or imply ITER endorsement. The diagnostic demo is independently authored using
public APIs; its CHERAB bremsstrahlung API reference is credited in the script.

The shared Simjecture logo wordmark is outlined from Open Sans Semibold. Its
attribution and Apache 2.0 license are retained beside the distributed artwork in
[src/conjecture_solver/web/static/brand/OPEN-SANS-NOTICE.txt](src/conjecture_solver/web/static/brand/OPEN-SANS-NOTICE.txt)
and [APACHE-2.0.txt](src/conjecture_solver/web/static/brand/APACHE-2.0.txt).
No font binaries or external font dependencies are included.

The local web interface vendors six pinned frontend libraries under
`src/conjecture_solver/web/static/vendor/` so the browser workspace runs offline
without a runtime Node.js or CDN dependency. Each upstream license text is
retained beside the distributed files:

- Marked (`marked`) 18.0.10 (`marked-18.0.10.umd.js`), MIT (`LICENSE.marked.txt`).
- DOMPurify (`dompurify`) 3.4.14 (`dompurify-3.4.14.min.js`), Apache-2.0 (`LICENSE.dompurify.txt`).
- KaTeX (`katex`) 0.18.4 (`katex-0.18.4.min.js`, `katex-auto-render-0.18.4.min.js`), MIT (`LICENSE.katex.txt`).
- Dagre (`dagre`) 2.0.0 (`dagre-2.0.0.min.js`), MIT (`LICENSE.dagre.txt`).
- Web Awesome (`@awesome.me/webawesome`) 3.14.0 (`webawesome-3.14.0/`), MIT (`webawesome-3.14.0/LICENSE.md`).
- Highlight.js (`highlight.js`) 11.11.1 (`highlight-11.11.1.min.js`, `highlight-github-dark.css`), BSD-3-Clause (`highlight-LICENSE`).
