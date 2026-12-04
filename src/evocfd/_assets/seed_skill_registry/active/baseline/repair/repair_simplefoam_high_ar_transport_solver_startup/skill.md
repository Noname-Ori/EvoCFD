# Repair Simplefoam High Ar Transport Solver Startup

## Purpose
Repair `simpleFoam` RANS smoke-startup failures where non-pressure transport
fields such as `U`, `k`, `epsilon`, or `omega` stall, hit high iteration counts,
or trigger FPE while pressure continuity is not the first catastrophic signal.

This skill is for incompressible steady transport-equation startup stress, often
seen on difficult meshes. It is not a pressure-runaway or compressible thermo
skill.

## Typical Symptoms
- `simpleFoam` with RAS fields in `0/`
- `smoothSolver: Solving for Ux`, `k`, `epsilon`, or `omega` stalls
- non-pressure transport solver reaches high iteration count or FPE
- turbulence fields are repeatedly bounded
- pressure continuity is controlled or is not the earliest runaway signal
- mesh has high aspect ratio or non-orthogonal stress

## Diagnostic Checklist
1. Run or consult `validate_case_static` before numerical stabilization.
2. Inspect the solver log and identify the first failing equation family.
3. Confirm the implicated fields actually exist in `0/`.
4. Inspect `system/fvSolution` for current solver blocks and relaxation factors.
5. If solver blocks use fragile `smoothSolver` settings for existing transport
   fields, apply a transport solver fallback only for those fields.
6. If transport residuals still stall, lower equation relaxation factors for the
   implicated transport fields.
7. If turbulence bounding appears together with loose schemes, route to the base
   bounded-scheme skill instead of broadening this skill.

## Relevant Files
- `system/fvSolution`
- `system/fvSchemes`
- `0/U`
- `0/k`
- `0/epsilon`
- `0/omega`
- `0/nuTilda`

## Allowed Modification Scope
May patch non-pressure transport solver controls and field-specific relaxation
in `system/fvSolution`. It should not change pressure solver blocks, physical
boundary values, mesh files, or turbulence model selection.

## Forbidden Actions
- Do not replace pressure solver blocks with this skill.
- Do not blanket-replace all `smoothSolver` blocks.
- Do not add solver regex tokens for absent turbulence fields such as `R`.
- Do not change initial turbulence or velocity magnitudes that are stated in
  the requirement or case description.
- Do not apply this skill to `rhoSimpleFoam` or compressible thermo FPE.

## MCP Tool Guidance
- Use `set_transport_solver_fallback` only for existing non-pressure transport
  fields implicated by the log.
- Use `set_field_relaxation_factors` for `U`, `k`, `epsilon`, `omega`, or
  `nuTilda` only after solver stress evidence appears.
- Use `analyze_solver_log` to compare whether the repair improved iteration
  progress or simply changed the fatal line.
- Use `validate_case_static` after each bounded edit.

## Repair Plan Requirements
- Record the first failing field family and why pressure was not considered the
  primary runaway.
- Keep the repair field-specific: U transport, turbulence transport, or both.
- Preserve case-described physical initial and boundary values.
- If the next failure becomes pressure continuity runaway, stop using this skill
  and reroute to pressure/relaxation/bounded-scheme triage.

## Validation Requirements
- `validate_case_static` should pass after patching.
- A short `simpleFoam` smoke run should reach `End` or make clear progress
  without the same transport-solver stall/FPE.
- Log summary should compare high-iteration counts, residual behavior, and
  bounding warnings before and after the edit.

## Evidence And Limits
This skill is intentionally narrower than generic numerical divergence triage.
It handles non-pressure transport startup stress in incompressible steady RANS
cases, not every `simpleFoam` divergence.
