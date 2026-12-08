# Base Remove ControlDict Functions Macro V1

## Purpose
Disable optional `system/controlDict/functions` post-processing when it crashes or obscures main solver validation.

## Typical Symptoms
- The solver reaches `End`, then aborts during functionObject execution or teardown.
- Logs mention `functionObject`, `postProcessing`, `regionSizeDistribution`, `fieldAverage`, `malloc_consolidate`, `double free`, or corrupted heap state after the main solve has completed.
- Static validation reports optional sampled functionObject assets are missing and the experiment does not require sampled outputs.

## Diagnostic Checklist
- Confirm the current task is solver execution, smoke validation, or regression testing, not post-processing output generation.
- Confirm `system/controlDict` contains a `functions` block.
- Use `inspect_control_dict_functions` before mutation so the removed post-processing objects are recorded.
- Prefer this broad removal only when all functionObjects are optional for the current experiment. For one missing sampled object with useful remaining functions, use a narrower removal instead.

## Allowed Modification Scope
- Remove only the `functions` block in `system/controlDict`, or direct functionObjects selected through the tool arguments.
- Preserve the rest of `controlDict`.
- Leave include files, `postProcessing/`, mesh files, fields, schemes, and solution controls untouched.

## Forbidden Actions
- Do not apply when post-processing outputs are the requested deliverable.
- Do not delete function include files or generated post-processing data.
- Do not change physical fields, mesh files, `fvSchemes`, `fvSolution`, or solver choices.
- Do not invent replacement post-processing objects.

## MCP Tool Guidance
1. Call `inspect_control_dict_functions` with the case path.
2. Call `remove_control_dict_functions` with only `case_path` to remove the full `functions` block. Use `function_names` or `preserve_names` only when the evidence requires a narrower action.
3. Call `validate_case_static`.
4. Re-run the solver with functionObjects disabled or removed and require progress to `End` or a later independent failure.

## Validation Requirements
- `system/controlDict.bak` exists.
- The `functions` block, or the selected functionObjects, are absent after mutation.
- Static validation does not introduce dictionary syntax errors.
- Subsequent solver execution no longer fails in the removed functionObject path.

## Evidence And Limits
This is a structural bypass for optional post-processing. It is general across solvers because OpenFOAM functionObjects live in `controlDict` and are not part of the main discretized equations. It is not valid when the functionObject output itself is the experiment target.
