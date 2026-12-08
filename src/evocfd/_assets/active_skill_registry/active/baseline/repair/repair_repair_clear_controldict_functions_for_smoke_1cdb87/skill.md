## Purpose

This skill resolves a fatal solver error caused by function objects that reference sample points or cell zones not present in the current mesh. The remedy is to clear the entire `functions` block in `system/controlDict`, allowing the solver to execute the smoke test. Post-processing function objects are disabled and must be re-added later after verifying mesh coverage.

## Typical Symptoms

- Solver log contains `FOAM FATAL ERROR: Sample cell could not be found at position`
- The error occurs during function object initialization (e.g., `Sample`, `cloudSet`, `binField`)
- The solver aborts before completing the first time step
- The mesh may not include the sample points or cell zones defined in the function objects

## Diagnostic Checklist

1. Run `analyze_solver_log` to confirm the error signature `function_object_sample_cell_missing`.
2. Verify the log contains the pattern `Sample cell could not be found at position`.
3. Check that the case is currently in an initial setup or smoke test phase (no prior successful runs with post-processing).
4. Ensure the user has not explicitly requested the function objects for validation.

## Relevant Files

- `system/controlDict`

## Allowed Modification Scope

- Clear the entire `functions` block using `patch_dictionary_block` with `block_name = "functions"` and `block_body = ""` (empty string).

## Forbidden Actions

- Do not attempt to selectively remove only the offending function object; clearing the entire block is safer to avoid leftover dependencies.
- Do not re-add function objects without first verifying that the mesh covers the required sample points or cell zones.

## MCP Tool Guidance

- `patch_dictionary_block`: Use to empty the `functions` block.
- `validate_case_static`: Run after the change to confirm no new static issues.
- `analyze_solver_log`: Re-run after solver execution to confirm the error is resolved.

## Repair/Setup Plan Requirements

1. Read the solver log to confirm the error.
2. If the case is in initial setup, clear the `functions` block.
3. Run `validate_case_static`.
4. Re-run the solver and check the log for absence of the fatal error.
5. Warn the user that all function objects are disabled and post-processing will be unavailable until they are re-added after mesh verification.

## Validation Requirements

- `validate_case_static` must pass with no errors.
- Solver must start and complete at least the first time step without fatal errors.
- The log must not contain `Sample cell could not be found`.

## Evidence And Limits

This skill is based on a successful repair of a `simpleFoam` case where the `functions` block contained multiple function objects (`forceCoeffs`, `fieldAverage`, `referencePressure`, `runTimeControls`, `binField`, `cloudSet`) that failed due to missing sample points and cell zones. The repair cleared the entire block, and the solver completed the smoke test. The skill is safe only when the case is in an initial setup phase and the user has not requested specific function objects. It is not suitable for production runs where post-processing is required.

## Merged Candidate Evidence

Source proposal: `proposal-repair_function_object_sample_cell_missing_d609a3-296ffc2b`

# Repair Function Object Sample Cell Missing D609A3

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available

## Merged Candidate Evidence

Source proposal: `proposal-repair_function_object_sample_cell_missing_106953-2953cac2`

# Repair Function Object Sample Cell Missing 106953

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available

## Merged Candidate Evidence

Source proposal: `proposal-repair_function_object_sample_cell_missing_f502a3-90bb10be`

# Repair Function Object Sample Cell Missing F502A3

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available

## Merged Candidate Evidence

Source proposal: `proposal-repair_function_object_sample_cell_missing_f04aa3-5e3a9bdd`

# Repair Function Object Sample Cell Missing F04Aa3

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available

## Merged Candidate Evidence

Source proposal: `proposal-repair_function_object_sample_cell_missing_d8a5dd-ddfce444`

# Repair Function Object Sample Cell Missing D8A5Dd

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available

## Merged Candidate Evidence

Source proposal: `proposal-repair_function_object_sample_cell_missing_65142e-1c112cb0`

# Repair Function Object Sample Cell Missing 65142E

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available

## Merged Candidate Evidence

Source proposal: `proposal-repair_function_object_sample_cell_missing_dbbc03-c9de565c`

# Repair Function Object Sample Cell Missing Dbbc03

## Purpose
Reuse a validated repair segment for a similar OpenFOAM failure.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- do not edit protected mesh files
- do not apply without matching current failure evidence

## Validation Requirements
- apply generated MCP repair actions
- validate_case_static returns success
- run_openfoam_solver returns success when execution is available
