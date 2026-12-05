# Coupling atomic data to plasma models

- **Record plasma initialization assumptions.** When starting directly from a
  plasma state rather than solid/neutral matter, document the initial profile
  and ensure the EOS, transport, charge evolution, emission, and absorption use
  compatible energy conventions.
- **Benchmark against small literature cases first.** Start with a minimal
  published test case to check configuration/transition counts and charge
  balance before expanding the state space or configuration set.
- **Check spectral convergence for high-Z ions.** Relativistic splitting and
  configuration interaction can shift spectral wings even when statistical
  arrays match main peaks. Verify wing convergence before taking inverse-opacity
  averages such as Rosseland means.
- **Verify charge-window and configuration completeness.** Report population
  fractions at both ends of the charge-state window, expand the window until
  boundary fractions are negligible, and test adding higher shells,
  autoionizing states, and dense-plasma corrections.
- **Reconcile electron density when comparing models.** Average-atom mean
  ionization can match across models that differ substantially in resolved
  charge-state distributions and spectral opacity. At fixed mass density and
  temperature, recompute each model's electron density consistently.
- **Check LTE versus non-LTE timescales.** Compare kinetic relaxation,
  hydrodynamic, and radiative cooling times, and account for optical depth and
  radiation trapping before choosing between an optically thin rate model and
  an LTE table.
- **Avoid double-counting binding energy.** Track electronic, ionic, and
  bound-state energy references across modules. Adding a separate ionization
  energy source to an equilibrium EOS can double-count binding energy, while an
  electron-only EOS paired with kinetic ions requires nonideal ionic terms
  where relevant.

Primary method reference: M. Poirier (2018),
<https://doi.org/10.1002/ctpp.201700070>.
