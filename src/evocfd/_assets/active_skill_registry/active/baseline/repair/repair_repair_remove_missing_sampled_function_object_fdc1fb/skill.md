## Purpose
Resolve the fatal error `function_object_sampled_object_missing` that occurs when a sampled function object in system/controlDict (or its included files) references STL surface files that do not exist in the case directory. The repair removes the offending function object block from the include chain, allowing the solver to start when surface sampling is not required.

## Typical Symptoms
- Fatal error at startup: `Could not locate subregion "sampled.plane-0.25"` or similar.
- `Failed lookup of sampled.plane-0.25 (objectRegistry functionObjectObjects)`.
- The error is reported by the functionObject system.

## Diagnostic Checklist
1. Use `inspect_control_dict_functions` to list all function objects and identify which one references missing STL surfaces.
2. Confirm that the missing surface files are indeed not needed for the current workflow.
3. Note the exact source file and block name of the problematic function object (e.g., `system/fieldTransfer` block `sampled`).
4. Ensure that removing this block will not break other function objects that depend on it (e.g., fluxSummary or avg/sum-tracer0 that reference the sampled planes). These dependent function objects may also need to be removed or disabled if they rely on the missing surfaces.

## Relevant Files
- system/controlDict (and its included files: system/sampling, system/fieldTransfer, etc.)

## Allowed Modification Scope
- Remove the specific function object block that contains the missing surface references using `remove_dictionary_block`.
- If dependent function objects (e.g., fluxSummary, avg-tracer0, sum-tracer0) reference the missing surfaces, they should also be removed to avoid further errors.
- Do not modify any other files.

## Forbidden Actions
- Do not delete the entire `functions` block in controlDict unless the case has no other function objects.
- Do not edit the mesh, boundary conditions, or physical properties.

## MCP Tool Guidance
- `inspect_control_dict_functions`: Retrieve the function object inventory and identify missing surface assets.
- `remove_dictionary_block`: Use the exact `relative_path` and `block_name` to remove the function object block. For example: `remove_dictionary_block(case_path, "system/fieldTransfer", "sampled")`.
- After removal, run `validate_case_static` to confirm no remaining errors.

## Repair/Setup Plan Requirements
1. Call `inspect_control_dict_functions` to get the list of missing sampled surface assets and the source file.
2. For each missing surface, identify the function object block that defines it. If multiple function objects reference the same missing surfaces, plan to remove all of them.
3. Remove the block(s) using `remove_dictionary_block`.
4. Run `validate_case_static` to verify the error is resolved.

## Validation Requirements
- `validate_case_static` must return no findings related to the original error.
- The solver should start without fatal errors.

## Evidence And Limits
- This skill is applicable when STL files are absent and not required. The removal is permanent and cannot be undone automatically; a backup is created by the tool.
- If the missing surfaces are needed for post-processing, this repair is not appropriate; the user must provide the STL files instead.
- The repair does not guarantee that the solver will converge; only that the startup error is resolved.
