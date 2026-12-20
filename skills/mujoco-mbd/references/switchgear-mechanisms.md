# Switchgear & Linkage Mechanism Modeling in MuJoCo

Miniature electromechanical mechanisms (MCB, MCCB, ACB, relays, contactors) combine
sub-gram linkages ($m \sim 0.1\text{–}3\text{ g}$, $I_{zz} \sim 10^{-8}\text{–}10^{-6}\text{ kg}\cdot\text{m}^2$)
with stiff over-center springs, hard housing stops, and sudden latch sear releases.

## 1. Closed-Loop Linkages Without Assembly Drift

- Define one chain from the handle pivot through the U-link (`<body name="u_link">`) and
  a second chain from the contact carrier through the floating latch lever.
- Close the loop with `<connect body1="u_link" body2="latch_lever" anchor="L_AD 0 0" solref="0.0008 1"/>`.
- Solve the circle-circle intersection analytically to set `qpos` at `t = 0` so the
  initial site gap is `< 1e-6 m`; monitor `||site_uD - site_lD||` at every step.

## 2. Implicit Latch Sear Release (`Trip-Free` Mechanisms)

- Never hold a sub-gram latch closed with a huge explicit penalty torque in `qfrc_applied`
  (explicit CFL blows up when $\sqrt{k / I_{zz}}\,\Delta t \gtrsim 1$).
- Instead, lock `j_latch` with an implicit `<equality><joint name="eq_sear_lock" joint1="j_latch" polycoef="0 0 0 0 0" solref="0.0008 1"/>`
  and flip `data.eq_active[eq_sear_id] = 0` when the trip lever clears its sear angle.

## 3. Hard Mechanical Stops & Over-Center Self-Locking

- MuJoCo's default joint-limit `solreflimit="0.02 1"` is too soft for molded PA66-GF30
  housing stops and solenoid pole faces under high toggle or electromagnetic loads.
- Set `solreflimit="0.0004 1" solimplimit="0.95 0.99 0.0005"` on handle, carrier, and
  solenoid plunger stops, and add a small joint `armature="2e-7"` on sub-gram rotational
  links (leaving linear solenoid plungers at `armature="0"` for accurate trip latency).

## 4. Rigid-Flexible Coupling with `cad-fem-1.0`

- Solve 3D linear elasticity FEA on compliant polymer clips (`cad-fem-1.0`) to extract
  exact beam stiffness $k_{\text{clip}}$ (N/mm) and peak von Mises stress per unit cam
  deflection, then apply the conservative cam torque $-\frac{d}{d\theta}(\frac{1}{2} k \delta^2)$
  in MuJoCo and project the live deformed 3D stress field during post-processing.
