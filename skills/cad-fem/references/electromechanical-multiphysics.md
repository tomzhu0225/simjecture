# Electromechanical CAD & Multiphysics FEA Notes

## 1. OpenCASCADE B-Rep Hygiene (`build123d` -> `gmsh`)

- Always verify `bool(shape.is_valid)` and `shape.volume > 0` before exporting STEP.
- Avoid sharp 3D non-planar miter sweeps (which can self-intersect in OpenCASCADE);
  compose 3D bent wire links from rounded segments/elbows or planar filleted sweeps.
- Ensure attached features (e.g., calibration screws on bimetal strips) physically overlap
  their parent solid by at least `0.2 mm` so Gmsh generates a single connected volume mesh.

## 2. Vector Elasticity DOF Ordering (`scikit-fem`)

- Never hardcode `3 * node + comp` when applying boundary conditions to `ElementVector`.
- Query `nodal_dofs = basis.nodal_dofs` (shape `(3, n_nodes)`) to index exact vector DOFs.
- For compliant polymer clips (e.g., POM-C handle detents), apply distributed radial
  contact loads rather than clamping all 3 displacement components on the contact patch,
  which introduces spurious local stress concentrations.

## 3. Coupled Electro-Thermal & Nonlinear Magnetostatics

- For steady Joule heating, solve $-\nabla\cdot(\sigma\nabla V)=0$ first, evaluate
  element-wise $q_J = \sigma |\nabla V|^2$, add Holm constriction interfacial heat
  $P_c = I^2 R_c(F_N)$ at contact pads, and solve $-\nabla\cdot(k\nabla T)=q_J$ with
  exterior natural-convection Robin facets.
- For axisymmetric solenoid trip units, solve $-\nabla\cdot(\frac{1}{\mu(B) r}\nabla\psi) = J_\phi$
  with under-relaxed Picard updates on the steel $B(H)$ curve and integrate the Maxwell
  stress tensor across the air gap for axial pull force $F(g, I)$.
