# Repair Rhosimplefoam Transonic Asymmetric Startup

## Purpose
Repair early smoke-run failures in transonic `rhoSimpleFoam` cases where
pressure/velocity startup runaway produces pressureControl excursions,
continuity stress, asymmetric pressure-solver errors, or thermophysical FPE.

This is a solver-family startup skill. It improves bounded smoke executability;
it does not claim final physical convergence.

## Typical Symptoms
- `SIMPLE { transonic true; }`
- `rhoSimpleFoam` fails in the first few iterations or time directories
- `pressureControl: p max` or `p min` grows far beyond physical scale
- `time step continuity errors` grows quickly
- `GAMG: Solving for p` is followed by FPE or runaway residuals
- OpenFOAM rejects PCG/DIC as an asymmetric solver/preconditioner
- thermo stack mentions `libfluidThermophysicalModels` or `sigFpe`

## Diagnostic Checklist
1. Run or consult `validate_case_static` before numerical stabilization.
2. Inspect `system/fvSolution` and confirm `rhoSimpleFoam` plus `transonic true`.
3. Inspect the failing log with `analyze_solver_log` or
   `summarize_residual_instability`; identify whether pressure runaway appears
   before the thermo FPE.
4. Inspect `0/e`, `0/T`, and thermophysicalProperties. If static validation
   reports non-positive or inconsistent sensible internal energy, repair that
   first with the dedicated positive thermo tool.
5. If pressure matrix evidence is asymmetric, switch pressure-like solvers to
   an asymmetric fallback before changing physical boundary values.
6. If the log shows early pressure/velocity runaway, add a temporary
   `limitVelocity` startup guard in `constant/fvOptions`.
7. If convective pressure/energy transport remains non-bounded, apply bounded
   compressible/upwind schemes for the implicated entries.
8. Use p/rho/U/e/nuTilda relaxation only as a secondary bounded fallback when
   the above targeted repairs do not give a stable smoke run.

## Relevant Files
- `system/fvSolution`
- `system/fvSchemes`
- `constant/fvOptions`
- `constant/thermophysicalProperties`
- `0/U`
- `0/p`
- `0/T`
- `0/e`
- `0/nuTilda`

## Allowed Modification Scope
May patch numerical startup controls in `system/fvSolution`,
`system/fvSchemes`, and `constant/fvOptions`. May repair non-positive thermo
startup energy only with deterministic evidence from existing thermo fields and
properties.

Do not change physical boundary values, turbulence model, mesh, or reference
case selection as part of this skill.

## Forbidden Actions
- Do not copy ATB or other holdout-case settings as reference evidence.
- Do not use PCG/DIC when runtime evidence says the pressure matrix is asymmetric.
- Do not change turbulence model solely because `nuTilda` is bounded.
- Do not treat tiny relaxation factors as the primary fix when the evidence
  points to startup velocity spikes.
- Do not change user- or description-specified freestream, pressure,
  temperature, or turbulence magnitudes to hide divergence.
- Do not treat a 10-step smoke pass as physical convergence.

## MCP Tool Guidance
- Use `initialize_positive_thermo_internal_energy` only for non-positive `0/e`
  or deterministic positive thermo startup repair.
- Use `set_pressure_solver_fallback` with `matrix_type=asymmetric` for
  pressure-like blocks when asymmetric-matrix evidence appears.
- Use `set_limit_velocity_startup_guard` to add or reuse an active
  `limitVelocity` guard. This should write only `constant/fvOptions`.
- Use `set_limited_nonorthogonal_schemes` with compressible/upwind options for
  pressure/energy convection stress.
- Use `set_field_relaxation_factors` only as a secondary fallback, and only for
  the field family implicated by the log.

## Repair Plan Requirements
- Record the first observed fatal/warning signal, the judgment made from it,
  and the single bounded adjustment chosen for the next attempt.
- Prefer non-physical numerical guards before changing physical values when the
  user description states the freestream or thermo conditions.
- Preserve a repair that clearly increases solver progress unless later evidence
  shows it caused regression.
- If a guard makes the smoke run pass, inspect field extrema and continuity
  separately before calling the result physically acceptable.

## Validation Requirements
- `validate_case_static` should not introduce new fatal findings.
- A short `rhoSimpleFoam` smoke run should reach `End` without FPE.
- Remaining numerical health should be summarized: pressure range, continuity
  errors, velocity limiting events, and whether `limitVelocity` is still active
  after startup.

## Evidence And Limits
This skill is specialized for compressible transonic `rhoSimpleFoam` startup
stress. It should not be retrieved for low-speed incompressible `simpleFoam`,
ordinary static missing-entry repairs, or final accuracy/convergence studies.
