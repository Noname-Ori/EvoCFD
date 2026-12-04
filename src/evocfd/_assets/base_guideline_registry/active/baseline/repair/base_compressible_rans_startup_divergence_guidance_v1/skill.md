# Base Compressible RANS Startup Divergence Guidance V1

## Purpose
Guide repair of compressible or transonic/high-speed RANS smoke cases that pass static validation but fail after startup with pressure overshoot, thermophysical inversion, turbulence bounding, Courant blow-up, or floating-point exception.

## Typical Symptoms
- `rhoSimpleFoam`, `rhoPimpleFoam`, `rhoCentralFoam`, `sonicFoam`, or related compressible solver enters the time loop then fails.
- `pressureControl: p max` becomes many orders larger than freestream/back pressure, or `p min` becomes negative.
- `bounding epsilon`, `bounding k`, `bounding omega`, or `bounding nut` appears before FPE.
- `Negative initial temperature`, thermophysical inversion, NaN/Inf, or Courant number blow-up appears.
- The case is an airfoil, nozzle, shock/boundary-layer interaction, bump, hump, or other high-speed external/internal aerodynamic smoke run.
- Transonic or shock-dominated steady RANS fails in the first few SIMPLE iterations even after static validation is clean.

## Diagnostic Checklist
1. Call `summarize_residual_instability` on the failing solver log and use its `repair_hypotheses` as the repair order.
2. Run or consult `validate_case_static`; apply deterministic structural or thermophysical contract tools first.
3. Inspect `0/U`, `0/p`, `0/T`, `0/e` or `0/h`, `0/rho` if present, turbulence fields, `constant/thermophysicalProperties`, `system/fvSchemes`, and `system/fvSolution`.
4. If Courant number is high, lower smoke-run controls with `set_solver_smoke_controls` before changing physical fields.
5. If pressure overshoots or becomes negative in a `rho*` solver, audit absolute pressure units, outlet/back-pressure, freestream pressure, pressure reference controls, and T/e/h consistency before applying generic relaxation.
6. For transonic `rhoSimpleFoam`/SIMPLE cases, verify `SIMPLE/transonic yes` or `true` when the user intent or extracted Mach number is transonic. If missing or false, patch only that entry and revalidate.
7. For shock-dominated or high-speed external aerodynamics, prefer a conservative smoke startup before changing physical magnitudes: bounded/upwind pressure, velocity, energy, and turbulence convection schemes; conservative pressure-limit factors; and lower SIMPLE relaxation. Do not replace the whole file.
8. Check inlet/outlet/farfield roles against the physical description and trusted reference evidence. A named inlet with specified freestream velocity is usually a fixed velocity/temperature/turbulence inlet; farfield or outlet patches usually carry freestream or pressure-outlet behavior. Patch boundary fields only when the role evidence is explicit.
9. If turbulence fields bound negative, check whether k/epsilon/omega/nuTilda were guessed. If the description gives Uref, turbulence intensity, viscosity, and length scale, derive one coherent turbulence scale; otherwise prefer bounded schemes and SIMPLE relaxation before changing magnitudes.
10. For shock-dominated or separated external aerodynamics, do not assume kEpsilon is the safest smoke model. If kEpsilon repeatedly causes epsilon blow-up after structural and numerical checks, consider a complete switch to SpalartAllmaras or kOmegaSST only as an LLM-guided model decision with a full field/numerics contract update.
11. Change one hypothesis family per attempt, rerun static validation, then run a smoke test and compare progress.

## Relevant Files
- solver log
- `0/U`
- `0/p`
- `0/T`
- `0/e`
- `0/h`
- `0/rho`
- `0/k`
- `0/epsilon`
- `0/omega`
- `0/nut`
- `constant/thermophysicalProperties`
- `constant/turbulenceProperties`
- `system/fvSchemes`
- `system/fvSolution`
- `system/controlDict`

## Allowed Modification Scope
Write-capable edits are allowed only after runtime evidence or a fatal static finding. Prefer mechanical solver controls and deterministic thermophysical repairs before changing physical initial values. Model changes are allowed only as an explicitly reasoned physical/modeling choice, not as a deterministic repair.

## Forbidden Actions
- Do not treat zero pressure as safe in thermophysical compressible solvers; compressible pressure fields are usually absolute pressure unless the solver/field contract proves otherwise.
- Do not invent freestream pressure, temperature, Mach number, turbulence intensity, or length scale when the description or reference evidence does not provide them.
- Do not convert a turbulent validation case to laminar as the final repair when the description requires RANS physics.
- Do not switch turbulence model without updating required fields, boundary conditions, fvSchemes, fvSolution, wall-distance requirements, and dimensions.
- Do not stack timestep, relaxation, scheme, initial-field, and model changes in one opaque attempt.
- Do not apply this skill to low-speed incompressible `simpleFoam` startup divergence; use the incompressible RANS startup divergence skill instead.

## MCP Tool Guidance
- Use `summarize_residual_instability` first; follow its highest-priority `repair_hypotheses`.
- Use `validate_case_static` after every edit.
- Use `inspect_initial_fields`, `inspect_boundary_condition_health`, and `inspect_numerical_settings` before changing field magnitudes.
- Use `reconcile_perfect_gas_energy_temperature` only when static validation reports a deterministic T/e mismatch.
- Use `patch_dictionary_entry` for a single solver-control entry such as `SIMPLE/transonic` when the transonic intent is explicit.
- Use `set_solver_smoke_controls` when Courant number or transient compressible startup evidence is dominant.
- Use `set_simple_numerical_stabilization` for steady `rhoSimpleFoam` pressure/velocity coupling stress after pressure/thermo/boundary audit.
- Use `set_limited_nonorthogonal_schemes` with turbulence upwind only when turbulence bounding persists and field scales are plausible.
- Use `normalize_turbulence_positive_initial_fields` only for non-positive denominator fields reported by static validation; it is not a turbulence-scale tuning tool.
- Use `normalize_turbulence_transport_numerics` when static validation reports missing model transport schemes or solver entries.
- Use `patch_boundary_field` only for narrow boundary-role corrections supported by the user text, mesh patch names, or a matching trusted reference.

## Repair Plan Requirements
- Name the primary hypothesis: Courant/timestep, pressure/thermo overshoot, turbulence-scale inconsistency, boundary pressure/velocity role, linear-solver stress, or model-family mismatch.
- State which evidence supports the hypothesis.
- Patch exactly one repair family per attempt.
- Preserve edits that increase simulation time reached or remove the primary fatal signature unless a later log proves regression.

## Validation Requirements
- Static validation remains clean.
- The next smoke run should reach further time, reduce pressure overshoot, remove negative turbulence bounding, reduce Courant number, or reach `End`.
- If the same failure remains, re-run `summarize_residual_instability` and reclassify before another edit.

## Evidence And Limits
This is a guidance skill. It improves repair choices for compressible RANS startup divergence, but it does not define deterministic physical constants or a universal turbulence model.
