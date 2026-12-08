## Purpose
For startup numerical failures, inspect initial fields and only adjust internalField or boundaryField when there is direct evidence from the same field, reference case, or diagnostic tool.
This is guidance for deciding whether an initial-field repair is justified; it is not a general recipe for scaling down unstable initial values.

## Typical Symptoms
- failure on first time step
- field bounding immediately after startup
- zero internalField with nonzero imposed inlet or reference evidence
- diagnostic recommends set_internal_field_from_boundary_value
- validate_case_static reports `missing_model_required_initial_fields`
- validate_case_static reports `turbulence_initial_field_nonpositive`

## Diagnostic Checklist
1. Read the failing 0 field.
2. Check dimensions and patch values.
3. Look for same-field nonzero inlet or reference evidence.
4. Check whether the field magnitude is specified by the user requirement or case description.
5. Prefer set_internal_field_from_boundary_value when its preconditions hold and the value is not protected by the requirement/description.
6. For a missing 0 field, first look for the same field in the selected reference/source case, 0.orig/0.org, or same-case time directories before creating a new field.
7. If validation reports model-required missing fields, resolve the complete missing set in one pass where possible, but still preserve evidence for each field value.
8. For an internalField syntax error, preserve the value and add only the required uniform/nonuniform keyword.
9. For a dimension mismatch, patch only the named dimensions entry after checking same-field reference/current-case evidence. Pressure-like fields must not be assigned a generic pressure dimension from the field name alone.
10. Validate before rerun.

## Relevant Files
- 0/U
- 0/p
- 0/p_rgh
- 0/T
- 0/k
- 0/epsilon
- 0/omega
- 0/alpha*

## Allowed Modification Scope
May patch internalField or a concrete boundary patch only with direct evidence. No broad field rewriting.

## Forbidden Actions
- Do not invent velocity, pressure, temperature, turbulence, or phase values.
- Do not change an initial field magnitude that is stated in the requirement or case description unless the user explicitly permits that change.
- Do not use values from a different field or incompatible dimensions.
- Do not apply to all 0/* fields at once.
- Do not treat a numerical divergence alone as evidence that the stated initial value is wrong.
- Do not blindly convert all p or p_rgh fields to one pressure dimension; pressure dimensions vary by solver family and formulation.
- Do not rewrite a full field file merely to add uniform/nonuniform to internalField.

## MCP Tool Guidance
- Use read_openfoam_file before patching.
- Use find_reference_field_file and copy_field_file_from_reference for missing same-field evidence, then reconcile_boundary_fields.
- Use set_internal_field_from_boundary_value only for direct same-field evidence.
- Use normalize_turbulence_positive_initial_fields only when validate_case_static explicitly reports `turbulence_initial_field_nonpositive`; do not use it as a general turbulence tuning tool.
- Use patch_boundary_field for a concrete patch when the required boundary condition is known.
- Use patch_dictionary_entry for internalField syntax and dimensions-only repairs.

## Repair/Setup Plan Requirements
- Name the evidence source for each changed value.
- If the value comes from the requirement or case description, preserve it and choose another repair direction unless the problem is a missing file, invalid dimensions, malformed syntax, or boundary/internal mechanical inconsistency.
- Patch one field family at a time.
- For RAS denominator fields, a small positive floor is a startup-contract repair only when the current value is non-positive and no user-specified magnitude is being overwritten.
- For dimensions-only repairs, name the file and entry that produced the mismatch and the evidence source for the replacement dimensions.

## Validation Requirements
- validate_case_static should pass; the next solver run should improve startup progress or remove the initial-field failure.

## Evidence And Limits
This skill is deliberately conservative. It helps avoid guessing physical initial values to quiet a numerical failure.
