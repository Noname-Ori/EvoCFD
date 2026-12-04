# Base RANS Smoke Startup Divergence Guidance V1

## Purpose
Guide repair of low-speed incompressible `simpleFoam` RANS smoke cases that pass static validation but fail at startup with FPE, turbulence bounding, exploding continuity errors, or first-step residual blow-up.

## Typical Symptoms
- `SIGFPE` or floating point exception after entering the time loop.
- `bounding k`, `bounding epsilon`, or `bounding omega` soon after startup.
- Continuity errors explode by many orders of magnitude.
- Momentum or turbulence equations reach maximum iterations immediately.
- The case uses a high-aspect-ratio wall-bounded mesh, such as a flat plate, boundary layer, hump, or separated flow smoke case.

## Diagnostic Checklist
1. Call `summarize_residual_instability` and inspect `repair_hypotheses`; then identify the first field family that fails: momentum, pressure, or turbulence.
2. Run or consult `validate_case_static`; apply deterministic static tools first when a concrete finding exists.
3. Read `0/U`, `0/k`, `0/epsilon` or `0/omega`, `0/nut`, `system/fvSchemes`, and `system/fvSolution`.
4. If `0/U internalField` is zero while inlet/freestream patches impose a nonzero velocity, treat it as a hypothesis, not a rule. Change it only when the log points to first-step momentum startup failure, no trusted reference or earlier successful run protects the zero field, and same-field boundary evidence supports the replacement.
5. If turbulence fields are guessed and the first failure includes turbulence bounding or wall-function stress, replace arbitrary extremes with a modest smoke estimate derived from explicit `Uref`, `nu`, turbulence intensity, and length scale when those values are available.
6. Keep `k` and `epsilon` or `omega` internally consistent; do not independently shrink one denominator field without considering the model relation.
7. Check outlet/back-pressure and freestream/tangency patch roles. Use reverse-flow-safe velocity at pressure outlets and slip-like velocity only for non-wall tangency patches.
8. If fields and patch roles are plausible but the case still diverges, apply one conservative numerical stabilization direction: lower SIMPLE relaxation, bounded/upwind turbulence transport, or limited non-orthogonal schemes. Do not stack all changes at once.
9. If a wall-bounded external aerodynamic case repeatedly fails with kEpsilon epsilon blow-up after structural checks and conservative numerics, consider SpalartAllmaras or kOmegaSST as an LLM-guided model-family decision. A model change must update the full field/numerics/wall-distance contract and must not be treated as a deterministic repair.

## Relevant Files
- solver log
- `0/U`
- `0/p`
- `0/k`
- `0/epsilon`
- `0/omega`
- `0/nut`
- `constant/turbulenceProperties`
- `constant/transportProperties`
- `system/fvSchemes`
- `system/fvSolution`

## Allowed Modification Scope
Write-capable edits are allowed only after runtime evidence. Patch one repair direction at a time and name the evidence source.

## Forbidden Actions
- Do not override explicit user or trusted-reference validation values without permission.
- Do not apply to compressible, multiphase, reacting, or shock-dominated cases.
- Do not change solver identity.
- Do not hardcode a flat-plate, hump, or TMR-specific value as a global constant.
- Do not repeat a stabilization that made no progress.
- Do not force `U internalField` to the inlet value during setup or repair when a trusted reference, prior successful smoke run, or user requirement supports the current initial field.

## MCP Tool Guidance
- Use `summarize_residual_instability` first to extract pressure solver stress, turbulence bounding, continuity explosion, and unclassified FPE hypotheses.
- Use `analyze_solver_log` to identify first failure and compare progress.
- Use `inspect_initial_fields` and `inspect_numerical_settings` before changing field magnitudes or numerical controls.
- Use `read_openfoam_file` or `inspect_openfoam_dict` before editing fields or numerics.
- Use `set_internal_field_from_boundary_value` only when same-field inlet/freestream evidence supports the value and the current run evidence shows the internal-field mismatch is the likely cause.
- Use `patch_dictionary_entry` or `patch_boundary_field` only for a named field and patch.
- Use `set_simple_numerical_stabilization` or `set_limited_nonorthogonal_schemes` only after initial-field and patch-role checks.
- Run `validate_case_static` after any edit.

## Repair/Setup Plan Requirements
- State whether the primary hypothesis is U mismatch, turbulence-scale mismatch, patch-role mismatch, numerical stiffness, or model-family mismatch.
- If the hypothesis is model-family mismatch, state why kEpsilon is unsuitable for this specific smoke case and what full contract changes are required.
- Change only one hypothesis family per repair attempt.
- Preserve any edit that increases solver progress unless the next log proves it caused regression.
- Report whether success is smoke executability or physical validation.

## Validation Requirements
- Static validation remains clean.
- The next smoke run should reach further time, remove the primary FPE signature, reduce bounding severity, or reach `End`.
- If the same failure remains, reclassify using the new log before applying another repair.

## Evidence And Limits
This is a guidance skill. It improves decisions after numerical symptoms; it is not a deterministic rule for exact turbulence or boundary values.
