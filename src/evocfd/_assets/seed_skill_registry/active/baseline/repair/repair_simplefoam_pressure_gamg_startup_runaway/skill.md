# Repair Simplefoam Pressure Gamg Startup Runaway

## Purpose
Repair `simpleFoam` smoke-startup failures where pressure continuity and the
pressure `GAMG` solve are the first catastrophic numerical signal.

This skill is for incompressible steady RANS pressure-primary runaway. It is
separate from transport-field startup repair: if `p` continuity explodes before
`U`, `k`, `epsilon`, `omega`, or `nuTilda` become the primary failure, stabilize
the pressure solve first.

## Typical Symptoms
- `simpleFoam` is the active solver.
- `GAMG: Solving for p` reaches very high iteration count, often 1000.
- continuity errors jump to extremely large values before the fatal signal.
- FPE stack appears after the pressure solve or pressure residual blow-up.
- `system/fvSolution` still uses pressure `GAMG` for `p` or a pressure regex.
- Transport fields may exist, but they are not the first runaway family.

## Diagnostic Checklist
1. Run or consult `validate_case_static` before numerical stabilization.
2. Identify the first failing equation family from the solver log.
3. Confirm pressure-primary evidence: `p` high iterations, pressure solver
   stress, huge continuity error, or pressure linear-solver FPE stack.
4. Inspect `system/fvSolution/solvers` and patch only existing pressure `GAMG`
   blocks.
5. Use the symmetric pressure fallback for `simpleFoam`: `PCG` with `DIC`.
6. If pressure fallback alone is insufficient, add bounded SIMPLE startup
   damping and limited non-orthogonal schemes.
7. Re-run a short smoke test and compare pressure iterations and continuity
   errors before and after the repair.

## Relevant Files
- `system/fvSolution`
- `system/fvSchemes`
- `logs/simpleFoam*.log`
- `0/p`
- `0/U`

## Allowed Modification Scope
May patch pressure solver controls in `system/fvSolution`, bounded SIMPLE
startup controls, and limited non-orthogonal schemes. It should not change mesh
files, physical boundary values, turbulence model selection, or compressible
thermophysical files.

## Forbidden Actions
- Do not apply this skill to `rhoSimpleFoam` or transonic compressible startup.
- Do not use asymmetric pressure fallback for ordinary `simpleFoam` pressure.
- Do not replace non-pressure transport solver blocks unless the next observed
  failure is transport-primary.
- Do not tune physical inlet, wall, or farfield values to make the case pass.
- Do not copy settings from non-tutorial holdout cases.

## MCP Tool Guidance
- Use `set_pressure_solver_fallback` with `matrix_type: symmetric` for pressure
  `GAMG` blocks.
- Use `set_simple_numerical_stabilization` when pressure continuity remains
  unstable after static validation.
- Use `set_limited_nonorthogonal_schemes` when mesh-quality evidence or
  pressure residual stress suggests bounded convection/non-orthogonal startup
  protection.
- Use `analyze_solver_log` to verify whether continuity and pressure iterations
  improved.

## Repair Plan Requirements
- Record why pressure was considered the primary failure.
- Record the pressure solver blocks changed and the before/after solver choices.
- Keep transport-field changes out of the first pressure-primary repair.
- Preserve physical initial and boundary values unless a separate static
  validation finding requires a bounded correction.

## Validation Requirements
- `validate_case_static` should pass after patching.
- A short `simpleFoam` smoke run should reach `End` or progress without the same
  pressure `GAMG` continuity runaway.
- If the next failure changes to transport-primary, stop this skill and reroute
  to the transport startup skill.

## Evidence And Limits
The mechanism is numerical linear-solver robustness and bounded startup damping,
not a physical-model retune. This skill is intended for smoke-run stabilization
and should not be treated as final accuracy guidance.
