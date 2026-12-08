# Repair Rans Turbulence Positive Startup Fields

## Purpose
Repair RANS smoke-startup FPE where turbulence fields are initialized with zero
or near-zero internal values even though the same field already has positive
inlet or freestream boundary values.

This is an initial-field consistency skill. It does not invent turbulence
quantities. It copies an existing positive value from `0/<field>` boundary data
into that same field's `internalField`.

## Typical Symptoms
- Solver log shows `bounding k`, `bounding epsilon`, `bounding omega`, or
  turbulence-model bounding before FPE.
- FPE stack includes `Foam::divide` or `incompressibleTurbulenceModels`.
- `0/k`, `0/epsilon`, `0/omega`, or `0/nuTilda` has `internalField uniform 0`
  or a tiny placeholder value.
- The same field has a positive `fixedValue`, `freestreamValue`, `inletValue`,
  or `uniformValue` on an inlet or farfield patch.
- Static validation may pass if the field is positive but physically tiny, so
  runtime evidence is required.

## Diagnostic Checklist
1. Run or consult `inspect_initial_fields` and the failed solver log.
2. Confirm the failure is turbulence-model startup arithmetic, not pressure
   continuity runaway or transport linear-solver stall.
3. For each implicated turbulence field, find an existing positive same-field
   patch value.
4. Prefer non-wall `fixedValue` or freestream patches over wall-function patches.
5. Copy only that existing same-field value into `internalField`.
6. Re-run `validate_case_static` and a short smoke test.

## Relevant Files
- `0/k`
- `0/epsilon`
- `0/omega`
- `0/nuTilda`
- `constant/turbulenceProperties`
- solver log

## Allowed Modification Scope
May change `internalField` for implicated turbulence fields by copying an
already-present positive boundary value from the same field file. It may not
change boundary values, turbulence model selection, mesh files, or transport
properties.

## Forbidden Actions
- Do not invent new turbulence magnitudes.
- Do not copy values between different fields.
- Do not use a zero-valued outlet or backflow value as the source.
- Do not use this skill for pressure-primary runaway.
- Do not change physical boundary conditions or wall-function types.

## MCP Tool Guidance
- Use `set_internal_field_from_boundary_value` for each implicated field.
- Use `inspect_initial_fields` to identify source patch and value key.
- Use `validate_case_static` after the copy.
- Use `run_openfoam_solver` only for a short smoke recheck.

## Repair Plan Requirements
- Record the failing turbulence fields and the runtime evidence.
- Record the source patch and value key for every internalField change.
- Explain why the copy is bounded: same field, existing positive value, no new
  physical quantity.
- If the next failure becomes pressure or transport-primary, reroute to the
  corresponding numerical skill.

## Validation Requirements
- `validate_case_static` should pass after patching.
- A short smoke run should pass or move past the previous turbulence divide FPE.
- The after-log should be compared for turbulence bounding and fatal stack.

## Evidence And Limits
This skill is for startup robustness, not final turbulence calibration. It is
safe only when same-field positive boundary evidence already exists.
