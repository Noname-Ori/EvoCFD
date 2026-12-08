## Purpose

Repair a fatal OpenFOAM solver error caused by function objects in system/controlDict that reference missing sampled surfaces (e.g., sampled.plane). The error typically occurs when includes like #include "sampling" or #include "surfaceFieldValue.cfg" refer to sampled objects that were never generated.

## Typical Symptoms

- Solver log contains warnings: "Could not locate subRegion sampled.plane-..."
- A fatal error appears: "failed lookup of sampled.plane-... (objectRegistry functionObjectObjects)"
- The error type is function_object_sampled_object_missing.

## Diagnostic Checklist

1. Use analyze_solver_log to confirm the error type and identify the missing sampled objects (e.g., sampled.plane-0.25, sampled.plane-0.45).
2. Inspect system/controlDict functions block with inspect_openfoam_dict or read_openfoam_file.
3. Identify which includes (#include "sampling", #include "surfaceFieldValue.cfg", etc.) reference the missing objects.
4. Determine whether those function objects are essential. If sampling is not required for the simulation, they can be safely disabled.

## Relevant Files

- system/controlDict

## Allowed Modification Scope

- Remove or comment out only the includes that directly cause the error.
- If the entire functions block is problematic and no other function objects are needed, a minimal safe block containing only #include "abort" and #include "scalarTransport" may be used with user confirmation.
- Do not modify unrelated entries.

## Forbidden Actions

- Do not delete function objects that are not involved in the error.
- Do not blindly replace the entire functions block without inspecting the case's needs and obtaining user confirmation when other function objects exist.

## MCP Tool Guidance

- Use inspect_openfoam_dict to examine the functions block.
- Use remove_dictionary_block to delete specific named includes if they are individual blocks.
- Use patch_dictionary_block to replace the functions block with a minimal safe set only when the user confirms that sampling is unnecessary.
- Always run validate_case_static after modifications.

## Repair/Setup Plan Requirements

No fixed plan; the agent must read the error log, inspect controlDict, and decide which includes to disable. The repair should be minimal.

## Validation Requirements

- After repair, run validate_case_static to verify no syntax errors.
- Run the solver and check that the fatal error no longer appears.

## Evidence And Limits

Derived from a successful repair of a rhoSimpleFoam 2D coflowing jet case. The original functions block included many sampling-related includes; the error was resolved by keeping only #include "abort" and #include "scalarTransport". This approach works when sampling is not essential. If sampling is required, the missing sampled objects must be correctly defined instead of disabled.

## Merged Candidate Evidence

Source proposal: `proposal-repair_function_object_sampled_object_missing_dfefae-08d6c884`

# Repair Function Object Sampled Object Missing Dfefae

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

Source proposal: `proposal-repair_repair_remove_missing_sampled_surfaces_d0d419-8df1ec06`

## Purpose
Resolve the `function_object_sampled_object_missing` static validation error by removing the sampled function objects that reference non-existent surface files.

## Typical Symptoms
- `validate_case_static` fails with findings of type `function_object_sampled_object_missing`.
- The diagnostic lists one or more sampled objects (e.g., `sampled.plane-0.25`, `sampled.plane-0.45`) and notes that the corresponding `.stl` surface files are missing.
- The solver will not start because the case fails static validation.

## Diagnostic Checklist
1. Run `validate_case_static` to obtain the list of missing surface assets.
2. Use `inspect_openfoam_dict` on `system/controlDict` and examine the `functions` block.
3. Identify the sub-blocks named after the missing sampled objects (e.g., `sampled.plane-0.25`).
4. Verify that the surface files are indeed absent and that the sampled data is not required for the simulation objectives.

## Relevant Files
- `system/controlDict` (the `functions` block)

## Allowed Modification Scope
- Remove only the individual sampled function object sub-blocks that are reported as missing surface files.
- All other function objects (e.g., `abort`, `scalarTransport`, `probes`) must be left untouched.

## Forbidden Actions
- Do not remove the entire `functions` block.
- Do not remove function objects that are not listed in the missing surface diagnostic.
- Do not create fake `.stl` files unless the user explicitly provides them.

## MCP Tool Guidance
- `inspect_openfoam_dict`: view the current `functions` block to confirm the sub-block names.
- `remove_dictionary_block`: use with `relative_path=system/controlDict` and `block_name=functions/<sampled_object_name>` to remove each problematic sampled object.

## Repair/Setup Plan Requirements
1. For each missing sampled object reported in the validation error, call `remove_dictionary_block` with the corresponding nested block name.
2. After all removals, run `validate_case_static` again to confirm the error is gone.
3. If the error persists, inspect the `functions` block again to ensure no residual include or reference to the removed objects remains.

## Validation Requirements
- `validate_case_static` must pass with no `function_object_sampled_object_missing` findings.
- The solver must be able to start and run without function-object-related errors.

## Evidence And Limits
- This skill is based on a successful repair where the `functions` block was edited to exclude sampled objects that referenced missing `.stl` files.
- The skill is safe only when the missing surface assets are not needed for the simulation; if the sampled data is required, the user must be asked to provide the surface files.
- The skill does not alter any physical field, mesh, or numerical scheme.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_missing_sampled_surface_files_d49f70-d4346a6d`

## Purpose
Resolve a `function_object_sampled_object_missing` error caused by missing surface files (e.g., STL) referenced in `system/controlDict` functions block.

## Typical Symptoms
- `validate_case_static` returns a fatal error: `function_object_sampled_object_missing`.
- The error message indicates that the functions block includes a `sampled` function object whose surface file (e.g., `plane-0.25.stl`) does not exist in the case directory or expected subdirectories.
- The solver cannot start because the missing surface file prevents the function object from being created.

## Diagnostic Checklist
1. Run `validate_case_static` to confirm the error and identify the missing surface files.
2. Inspect `system/controlDict` using `read_openfoam_file` to locate the `functions` block.
3. Identify the `#include` directive that references the sampled function objects with the missing surface files. The error details will list the missing STL files and the sampled object names.
4. Determine whether the sampling data is essential for the user's analysis. If the user requires the sampled output, you must not remove the include; instead, inform the user to provide the missing STL files and skip this repair.
5. If the user agrees that the sampling can be omitted, proceed to remove only the offending `#include` line.

## Relevant Files
- `system/controlDict` (the `functions` block)
- The missing STL files (listed in the validation error)

## Allowed Modification Scope
- Only the `#include` directive that references the missing surface files. Do not modify other function object includes or other parts of the `functions` block.
- If the entire `functions` block consists solely of includes and the problematic one is to be removed, the block may be rewritten with the remaining includes.

## Forbidden Actions
- Do not delete the entire `functions` block if it contains other function object includes that are needed for the simulation.
- Do not remove unrelated function objects (e.g., field monitoring, probes) without the user's explicit confirmation.
- Do not overwrite `system/controlDict` with a hardcoded minimal block unless you have verified that all other function objects are safe to discard.

## MCP Tool Guidance
- `read_openfoam_file`: read the `system/controlDict` file to inspect the current `functions` block content.
- `patch_dictionary_block`: use to replace the `functions` block with a version that omits the problematic `#include` line. Ensure the replacement block body preserves all other includes and dictionary entries.
- `validate_case_static`: run after the modification to verify that the error is resolved.

## Repair/Setup Plan Requirements
1. Read the controlDict file.
2. Extract the exact text of the `functions` block.
3. Remove the `#include` line that references the sampled object with missing surface files. For example, if the error lists `sampled.plane-0.25`, remove the line `#include "sampling"` if that file contains the sampled objects, or if the include is directly in the block, remove that specific `#include` directive.
4. Use `patch_dictionary_block` with the modified block body.
5. Run `validate_case_static` to confirm no `function_object_sampled_object_missing` error.

## Validation Requirements
- `validate_case_static` must pass without any `function_object_sampled_object_missing` findings.
- The solver must be able to start (if run) without function object errors.

## Evidence And Limits
- This skill is based on a successful repair where the `functions` block included a `sampling` include that referenced missing STL files. After removing that include, the case passed static validation and the solver ran successfully.
- The skill is applicable only when the missing surface files are not provided and the user confirms that the sampling output is not required. If the sampled data is needed, the repair must be skipped and the user must be asked to furnish the missing surface files.
- The skill does not guarantee that other function objects will not be affected; the agent must preserve all other includes.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_function_object_sampled_object_missing_re_3439fe-5c3b31ec`

## Purpose

Remove all function objects from the `functions` block in `system/controlDict` that reference missing sampled surface files (e.g., `.stl` files) and replace the block with a minimal, safe set of function objects that are known to exist and do not require external surface assets.

## Typical Symptoms

- `validate_case_static` fails with error type `function_object_sampled_object_missing`.
- The diagnostic message states that `controlDict` functions reference sampled surface objects whose source surface files are missing.
- The log shows specific missing surface files like `plane-0.25.stl`, `plane-0.45.stl`, etc.

## Diagnostic Checklist

1. Run `validate_case_static` to confirm the error.
2. Inspect the `system/controlDict` `functions` block to identify which `#include` lines reference the problematic function objects.
3. Verify that `system/abort` and `system/scalarTransport` function object definition files exist.

## Relevant Files

- `system/controlDict` (the `functions` block)
- `system/abort` (function object definition)
- `system/scalarTransport` (function object definition)

## Allowed Modification Scope

- Only the `functions` block in `system/controlDict` may be replaced.
- The replacement block must contain only `#include` directives for function objects that are present and safe.

## Forbidden Actions

- Do not modify any function object definition files themselves.
- Do not remove or alter other blocks in `system/controlDict` (e.g., `timeControl`, `libs`).
- Do not attempt to create or locate the missing STL files unless explicitly instructed by the user.

## MCP Tool Guidance

- Use `patch_dictionary_block` to replace the entire `functions` block with the safe includes.
- Use `validate_case_static` after the replacement to confirm the error is resolved.

## Repair/Setup Plan Requirements

1. Replace the `functions` block with:
```
#include "abort"
    #include "scalarTransport"
```
2. Re-run `validate_case_static`; it must pass with no findings.

## Validation Requirements

- `validate_case_static` must report no errors.
- The solver must run without function-object-related errors.

## Evidence And Limits

- This repair was demonstrated on a compressible RANS case with `rhoSimpleFoam` where the `functions` block originally included `#include "sampling"` and `#include "samplingDebug"` that referenced missing STL surfaces.
- The skill is destructive: it removes all function objects except `abort` and `scalarTransport`. Therefore, apply only when the missing function objects are not essential for the simulation or when the user agrees to lose them.
- The skill assumes that `system/abort` and `system/scalarTransport` exist and are valid. If they are missing, the skill must not be applied.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_function_object_sampled_object_missing_83549e-3b1d1439`

## Purpose

Repair a controlDict `functions` block that contains one or more `#include` directives or inline function objects referencing sampled surfaces whose STL files are missing. The static validator reports a fatal `function_object_sampled_object_missing` error. This skill removes the problematic references while preserving the rest of the case's function objects.

## Typical Symptoms

- `validate_case_static` fails with finding type `function_object_sampled_object_missing`.
- The finding message states: "controlDict functions reference sampled surface objects whose source surface files are missing".
- The finding evidence lists the sampled objects (e.g., `sampled.plane-0.25`, `sampled.plane-0.45`, `sampled.plane-0.55`) and the missing STL files.
- The solver cannot start because the fatal error prevents case validation.

## Diagnostic Checklist

1. Confirm the error is `function_object_sampled_object_missing` and locate the file `system/controlDict`.
2. Use `inspect_openfoam_dict` or `read_openfoam_file` to examine the `functions` block.
3. Identify which `#include` directives or sub-blocks reference the missing sampled surfaces. The error evidence provides the names of the missing surface files.
4. Determine which includes are safe to keep. Safe includes are those that do not reference any external surface files and are known to be present in the case (e.g., `abort`, `scalarTransport` in the successful trace).
5. If the `functions` block contains only the problematic includes and a known set of safe includes, you may replace the whole block with the safe includes. Otherwise, remove only the problematic sub-blocks or includes while preserving the rest.

## Relevant Files

- `system/controlDict` -- the functions block is the target.

## Allowed Modification Scope

- Only the `functions` block in `system/controlDict` may be modified.
- You may use `patch_dictionary_block` to replace the entire `functions` block with a minimal set of safe includes, or `remove_dictionary_block` to delete specific sub-blocks (e.g., `sampling`, `samplingDebug`).
- Do not alter any other dictionary entries.

## Forbidden Actions

- Do not delete the whole `functions` block; keep at least the safe includes that are required for the simulation (e.g., `abort`, `scalarTransport`).
- Do not modify entries outside the `functions` block.
- Do not add new function objects that might introduce other missing dependencies.

## MCP Tool Guidance

- `inspect_openfoam_dict` or `read_openfoam_file`: read the current `functions` block to identify the problematic includes.
- `patch_dictionary_block`: replace the `functions` block with a cleaned version containing only the safe includes. The block body should be a string like `#include "abort"\n    #include "scalarTransport"` if those are the only safe includes identified. Adjust the list based on the actual safe includes present in the case.
- `remove_dictionary_block`: if the problematic function objects are organised as named sub-blocks (e.g., `sampling`), you may remove them individually.
- `validate_case_static`: after the repair, run to confirm the error is resolved.

## Repair/Setup Plan Requirements

1. Inspect the `functions` block to identify the includes or sub-blocks that reference missing STL files.
2. Determine the safe includes that must remain (e.g., `abort`, `scalarTransport`). If you are uncertain, examine the rest of the case to see which includes appear in the original `system/` directory.
3. Use `patch_dictionary_block` to overwrite the `functions` block with only the safe includes. Ensure the block body is valid OpenFOAM dictionary syntax.
4. Run `validate_case_static`. If the error persists, re-inspect the block for any remaining references to missing surfaces.

## Validation Requirements

- `validate_case_static` must return zero findings related to `function_object_sampled_object_missing`.
- The solver must be able to start without fatal errors; the trace shows that after this repair `rhoSimpleFoam` completed successfully.

## Evidence And Limits

- **Trace evidence**: In a `transonicBump` case with `rhoSimpleFoam`, the `functions` block originally contained `#include "sampling"` and `#include "samplingDebug"` which referenced missing STL files for planes 0.25, 0.45, and 0.55. The repair replaced the entire `functions` block with `#include "abort"` and `#include "scalarTransport"` using `patch_dictionary_block`. Static validation passed, and the solver succeeded.
- **When to skip**: If the user intends to provide the missing STL files and wants to keep the sampled surfaces, do not apply this repair. Instead, ask the user to supply the files.
- **Limitations**: This skill only removes the problematic references; it does not create the missing STL files. If the remaining function objects themselves require missing dependencies, the repair may need further adjustment.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_function_object_sampled_object_missing_6adfd2-0f0f1d21`

## Purpose

Resolve a static validation failure caused by missing STL surface files for sampled plane function objects. The skill replaces the entire `functions` block in `system/controlDict` with a minimal set of safe includes (`abort` and `scalarTransport`) that are known to exist in the case. This bypasses the missing surface error and allows the case to proceed.

## Typical Symptoms

- `validate_case_static` fails with error type `function_object_sampled_object_missing`.
- The diagnostic message indicates that sampled surface objects (e.g. `sampled.plane-0.25`, `sampled.plane-0.45`, `sampled.plane-0.55`) reference missing `.stl` files.
- The case does not actually need the removed probes / diagnostics.

## Diagnostic Checklist

1. Run `validate_case_static` to confirm the error and identify the offending sampled objects.
2. Verify that the case contains `system/abort` and `system/scalarTransport` include files (e.g. via `inspect_case`).
3. Confirm that the user does not require the function objects that would be removed. If other function objects are needed, this skill is not appropriate.
4. If the missing surface files can be provided instead, consider that alternative before applying this skill.

## Relevant Files

- `system/controlDict` - the `functions` block.
- `system/abort` - must exist.
- `system/scalarTransport` - must exist.

## Allowed Modification Scope

- Only the `functions` block in `system/controlDict` may be replaced.
- The replacement block must be exactly `#include "abort"\n    #include "scalarTransport"`.

## Forbidden Actions

- Do not remove function objects that are unrelated to the missing surface files.
- Do not modify any other file or dictionary entry.
- Do not apply this skill if the case requires other function objects.

## MCP Tool Guidance

- Use `patch_dictionary_block` to replace the `functions` block.
- Use `validate_case_static` after the repair to confirm the error is resolved.

## Repair/Setup Plan Requirements

1. `patch_dictionary_block` with `relative_path="system/controlDict"`, `block_name="functions"`, and the block body as specified.
2. `validate_case_static` to verify no further static errors.

## Validation Requirements

- `validate_case_static` must return no findings.
- The solver must be able to start without `function_object_sampled_object_missing` errors.

## Evidence And Limits

- This skill was derived from a successful repair on the ATB steady RANS case where the static validation failed because of missing STL surfaces for sampled planes. The repair replaced the functions block with only the includes `abort` and `scalarTransport`, which were present, and the case passed static validation.
- The skill removes all other function objects, not just the problematic ones. It is only safe when the case does not need those other diagnostics. If the user intends to keep other function objects, this skill must not be applied.
- The skill assumes the presence of `system/abort` and `system/scalarTransport`. If either is missing, the repair will fail.
- The skill is limited to cases where the error is exactly `function_object_sampled_object_missing` and no other missing-file errors coexist.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_sampled_object_missing_5e4d2b-93080ac1`

## Purpose

Repair cases where the `functions` block in `system/controlDict` includes sampled function objects (e.g., `sampled.plane-*`) whose corresponding STL surface files are missing. This error prevents the case from passing static validation and blocking solver execution.

## Typical Symptoms

- `validate_case_static` fails with a `function_object_sampled_object_missing` finding.
- The diagnostic message states: "controlDict functions reference sampled surface objects whose source surface files are missing".
- The evidence lists specific sampled objects (e.g., `sampled.plane-0.25`, `sampled.plane-0.45`, `sampled.plane-0.55`) and that the expected STL files do not exist in any of the standard search paths (`case/`, `system/`, `constant/triSurface/`).

## Diagnostic Checklist

1. Inspect `system/controlDict` with `inspect_openfoam_dict` or `read_openfoam_file` to confirm the presence of a `#include "sampling"` or inline sampled entries inside the `functions` block.
2. Verify with `validate_case_static` that the exact error type is `function_object_sampled_object_missing`.
3. Check the missing surface asset list to ensure no STL files are available and that the user has not provided them.

## Relevant Files

- `system/controlDict` – the functions block is the only target.

## Allowed Modification Scope

- Only the `functions` block in `system/controlDict` may be replaced.
- The replacement block must be a syntactically valid OpenFOAM dictionary that includes only non‑sampled function objects known to be safe (e.g., `#include "abort"` and `#include "scalarTransport"`).

## Forbidden Actions

- Do not delete the entire `system/controlDict` file.
- Do not modify any other blocks or entries outside the `functions` block.
- Do not attempt to create STL files or triSurface geometry unless explicitly requested by the user.

## MCP Tool Guidance

- Use `patch_dictionary_block` to replace the `functions` block with the provided safe includes.
- Immediately after, run `validate_case_static` to confirm the error is resolved and no new failures appear.

## Repair/Setup Plan Requirements

- The repair is implemented as a macro tool plan because the action is deterministic and safe to replay across any case suffering from this exact error.
- The replacement block `#include "abort"\n#include "scalarTransport"` is known to be valid and free of sampling dependencies.

## Validation Requirements

- After applying the repair, `validate_case_static` must return zero fatal findings.
- The solver must be able to start without further `function_object_sampled_object_missing` errors.

## Evidence And Limits

- This skill was derived from a successful repair in the ATB transonic bump case where a reference‑derived `functions` block included sampled planes for which no STL files existed.
- The repair is only appropriate when the missing sampled function objects are not required for the user's intended post‑processing. If the user specifically needs the sampling data, this skill should be skipped.
- The `scalarTransport` function object is included as a placeholder; it is harmless for most solvers but may be removed if the user wishes to minimise the `functions` block further.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_function_object_sampled_object_missing_in_d1096d-d8ae45a3`

## Purpose
Repair a system/controlDict functions block that references sampled surface objects with missing source files by replacing the block with existing include directives.

## Typical Symptoms
- validate_case_static reports `function_object_sampled_object_missing` with a list of sampled objects and missing .stl files.
- The functions block contains named function objects (e.g. sampled) that reference non-existent surface files.

## Diagnostic Checklist
1. Inspect the current functions block with `inspect_openfoam_dict` on `system/controlDict`.
2. Identify the sampled objects that are missing surface files.
3. Check the case directory and system/ subdirectory for existing function-object include files (e.g. `scalarTransport`, `abort`, `probes`).
4. If suitable include files exist, they can replace the entire functions block.

## Relevant Files
- `system/controlDict` (the functions block)
- Any `#include`-able function-object files in the case root or system/ (e.g. `scalarTransport`, `abort`)

## Allowed Modification Scope
- Replace the entire `functions` block with `#include` directives to existing function-object files.
- Alternatively, remove individual problematic function objects using `remove_dictionary_block` if only a subset are problematic and includes are not needed.

## Forbidden Actions
- Do not delete function-object files that are present and valid.
- Do not insert include directives that reference non-existent files.

## MCP Tool Guidance
- Use `inspect_openfoam_dict` to read the current functions block.
- Use `patch_dictionary_block` with `relative_path="system/controlDict"`, `block_name="functions"`, and a block_body containing the appropriate `#include` lines.
- Use `validate_case_static` to verify the repair.

## Repair/Setup Plan Requirements
1. Inspect `system/controlDict` functions block.
2. If missing surface files are found and the case has include files, construct a new block_body like:
   ```
   #include "file1"
   #include "file2"
   ```
   where file1, file2 are existing function-object include files.
3. Call `patch_dictionary_block` to replace the block.
4. Run `validate_case_static`.

## Validation Requirements
- No `function_object_sampled_object_missing` findings in subsequent static validation.
- Solver runs without fatal errors related to function objects.

## Evidence And Limits
- This skill is based on a successful repair in the ATB case where the functions block was replaced with `#include "abort"` and `#include "scalarTransport"`.
- The skill is guidance-only because the specific include files depend on the case; the agent must inspect the case to determine which files exist.
- If no include files are present, the skill should not be applied; instead, the agent may remove the problematic function objects or ask the user.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_controldict_remove_missing_sampling_surfa_099607-37e02ac9`

# Repair Skill: Remove Sampling Function Objects with Missing STL Surfaces

## Purpose
When the system/controlDict functions block contains sampling function objects (e.g., `sampled.plane-*`) that reference STL surface files which are not present in the case, OpenFOAM's static validation fails with a `function_object_sampled_object_missing` error. This skill guides the agent to safely remove only the problematic includes, preserving all other function objects, so that the case can proceed without the sampling output.

## Typical Symptoms
- `validate_case_static` returns a finding with type `function_object_sampled_object_missing`.
- The diagnostic evidence lists missing surface assets such as `plane-0.25.stl`, `plane-0.45.stl`, etc.
- The `system/controlDict` file contains a `functions` block that includes one or more `#include "sampling"` directives (or similar).

## Diagnostic Checklist
1. Use `inspect_openfoam_dict` or `read_openfoam_file` to examine the `functions` block in `system/controlDict`.
2. Identify every `#include` line that refers to a sampling function object (the file name is often `sampling`, `samplingDebug`, or similar).
3. Verify that the STL files listed in the validation error are indeed missing from the case directory (using the paths provided in the diagnostic).
4. Confirm that all other entries in the `functions` block (e.g., `#include "abort"`, `#include "scalarTransport"`) do not depend on the missing STL files and are safe to keep.

## Relevant Files
- `system/controlDict` (the `functions` block)

## Allowed Modification Scope
- Only the `functions` block in `system/controlDict` may be modified.
- The modification must be limited to removing the `#include` lines that directly cause the missing STL error.
- All other function object includes and any additional dictionary entries inside the block must be preserved exactly.

## Forbidden Actions
- Do not remove the entire `functions` block if it contains other valid function objects.
- Do not modify any other parts of `controlDict` or any other file.
- Do not attempt to create or download STL files unless explicitly instructed by the user.

## MCP Tool Guidance
- **Step 1:** Use `inspect_openfoam_dict` with `relative_path = "system/controlDict"` to read the current `functions` block.
- **Step 2:** Parse the block body to identify the `#include` lines that reference the problematic sampling files (e.g., `#include "sampling"`).
- **Step 3:** Construct a new block body that contains all the remaining lines (other `#include` directives, dictionary entries, whitespace) but omits the problematic includes.
- **Step 4:** Use `patch_dictionary_block` to replace the `functions` block:
  - `case_path`: `${case_path}`
  - `relative_path`: `system/controlDict`
  - `block_name`: `functions`
  - `block_body`: the corrected block body (preserve indentation and formatting).
- **Step 5:** Run `validate_case_static` to confirm the repair.

## Repair/Setup Plan Requirements
- The agent must NOT assume that the only remaining function objects are `abort` and `scalarTransport`; always inspect the original block and keep everything except the offending includes.
- If the block contains only the sampling includes and nothing else, the agent may choose to remove the entire `functions` block using `remove_dictionary_block`, but this is a fallback if the user does not need any function objects.

## Validation Requirements
- The `function_object_sampled_object_missing` finding must disappear.
- No new static validation errors may be introduced.
- The solver should be able to start (or at least pass static checks) after the repair.

## Evidence And Limits
- This skill is supported by the trace where the agent replaced the `functions` block with a minimal version (`#include "abort"` and `#include "scalarTransport"`) and the case passed static validation and subsequently the solver.
- The skill is guidance‑only because the exact content of the functions block is case‑specific; a macro plan that writes a fixed block would be unsafe.
- The skill applies regardless of solver, physics, or mesh type; it only depends on the static validation error and the presence of missing STL files.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_remove_missing_sampled_surface_functions_4d94c9-056b83be`

## Purpose

Resolve the `function_object_sampled_object_missing` fatal error that occurs when `system/controlDict` includes function objects (e.g., `sampled`) that reference `.stl` surface files which are not present in the case. The skill provides a step-by-step guidance to safely remove only the offending function objects without replacing the entire `controlDict`.

## Typical Symptoms

- `validate_case_static` reports `function_object_sampled_object_missing` with a list of `missing_surface_assets`.
- The `controlDict` `functions` block contains `#include` directives or named blocks for `sampled` function objects that reference absent `.stl` files.
- The solver cannot start because the function objects cannot be constructed.

## Diagnostic Checklist

1. Examine the `validate_case_static` finding and note the `sampled_objects` and `missing_surface_assets` entries.
2. Inspect the `functions` block of `system/controlDict` using `inspect_openfoam_dict` or `inspect_control_dict_functions`.
3. Identify exactly which entries (blocks or includes) correspond to the missing surfaces.
   - If the block is a named function object (e.g., `sampled.plane-0.25`), the block name is the `sampled_object` from the finding.
   - If the block is an `#include` that contains multiple `sampled` objects, note the include file name.
4. Confirm that the missing surfaces belong to the identified blocks/includes.

## Relevant Files

- `system/controlDict` (the `functions` section)

## Allowed Modification Scope

- Remove or modify only the `functions` block entries that are directly responsible for the missing surface error.
- Use `remove_dictionary_block` with a block path like `functions/sampled.plane-0.25` for named function objects.
- If the problematic objects are brought in via an `#include` statement, you may edit the `functions` block content to remove that include line using `patch_dictionary_block` with the cleaned block body.

## Forbidden Actions

- Do not rewrite the entire `controlDict` file; only touch the `functions` section.
- Do not remove function objects that are not associated with the missing STL files.
- Do not delete or modify any other part of the case.

## MCP Tool Guidance

- `inspect_openfoam_dict` or `inspect_control_dict_functions` to read the current `functions` block.
- `remove_dictionary_block` with `block_name` like `functions/sampled.plane-0.25` to delete a specific function object block.
- `patch_dictionary_block` with `block_name` `functions` and a new block body that omits the offending `#include` or block entries.
- `validate_case_static` to verify the repair.

## Repair/Setup Plan Requirements

1. Using the list of missing `sampled_objects`, locate each one in the `functions` block.
2. For each missing object:
   - If it is a named block directly under `functions`, use `remove_dictionary_block` with `block_name = "functions/" + sampled_object`.
   - If the objects are contained in an `#include` (e.g., `#include "sampling"`), read the current `functions` block content, remove the `#include` line, and write the corrected block back using `patch_dictionary_block`.
3. After removal, run `validate_case_static` to ensure the error is resolved.

## Validation Requirements

- `validate_case_static` must no longer report `function_object_sampled_object_missing`.
- No new fatal errors should be introduced.

## Evidence And Limits

- This skill is based on a successful repair where the `functions` block included an `#include "sampling"` (or similar) that referenced missing STL files. The fix removed that include and left only the `abort` and `scalarTransport` includes.
- The skill is safe to reuse whenever the only missing surfaces are from function objects that can be safely discarded. If the missing STL files are essential for post-processing, the agent should instead attempt to obtain or generate them.
- The skill does not require any field, solver, or mesh-specific knowledge; it applies to any OpenFOAM case that exhibits the `function_object_sampled_object_missing` error.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_function_object_sampled_object_missing_2d_4d723f-04f54f7d`

## Purpose

Repair an OpenFOAM case when `validate_case_static` fails with `function_object_sampled_object_missing` because the `functions` block in `system/controlDict` references sampled surface objects (e.g., `sampled.plane-0.25`, `sampled.plane-0.45`, `sampled.plane-0.55`) whose source STL files are missing.

## Typical Symptoms

- Static validation error: `controlDict functions reference sampled surface objects whose source surface files are missing`.
- The error details list specific sampled objects and missing `.stl` files.
- The `system/controlDict` file contains a `#include "sampling"` line or explicit `sampled` sub-dictionaries that reference non-existent STL surfaces.

## Diagnostic Checklist

1. Use `inspect_control_dict_functions` (or `inspect_openfoam_dict` on `system/controlDict` with `target_entry: functions`) to examine the functions block.
2. Identify the include directive or dictionary block that defines the missing sampled objects.
3. Verify that the STL files are indeed missing from the case directory and its `constant/triSurface` subdirectory.
4. Confirm that removing the problematic include will not break other essential functionality (e.g., ensure that `abort` and `scalarTransport` includes are present and unrelated to the missing surfaces).

## Relevant Files

- `system/controlDict` -- the functions block contains the `#include` that triggers the error.
- `constant/triSurface/` -- expected location of STL files; if the files are truly missing, removal is safe.

## Allowed Modification Scope

- Remove the `#include "sampling"` line from the functions block.
- Alternatively, replace the entire `functions` block with a version that excludes the problematic include, preserving all other function object definitions.

## Forbidden Actions

- Do not delete the entire `functions` block if it contains other necessary function objects (like `abort` or `scalarTransport`).
- Do not attempt to create fake STL files or modify the sampled object dictionaries without the actual surface data.

## MCP Tool Guidance

- Use `inspect_control_dict_functions` to read the current functions block.
- Use `patch_dictionary_block` with `block_name` = `functions` and a `block_body` that is the original block minus the offending `#include "sampling"` line. If the block consists only of the sampling include, use `remove_dictionary_block` instead.
- After modification, run `validate_case_static` to confirm the error is resolved.

## Repair/Setup Plan Requirements

1. Inspect the functions block.
2. Determine the exact line(s) to remove.
3. If the functions block contains multiple includes, construct a new block_body that omits the problematic line.
4. Apply the patch and validate.

## Validation Requirements

- `validate_case_static` must report no fatal findings.
- The solver should start without errors related to missing function objects.

## Evidence And Limits

- This skill is based on a successful repair where the functions block included `abort` and `scalarTransport` in addition to `sampling`. The repair removed the `sampling` include and retained the others.
- The skill is applicable when the missing sampled objects are not required for the intended simulation output. If surface sampling is necessary, the user must provide the STL files instead.
- The repair is safe only if the remaining function objects are correct for the case physics.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_remove_missing_sampled_surface_include_d8b694-55eb06e6`

## Purpose
Repair a case that fails static validation because a sampled function object references missing STL surface files. The fix removes the #include that defines the sampled object from the functions block in system/controlDict, allowing the simulation to proceed without sampling.

## Typical Symptoms
- validate_case_static reports `function_object_sampled_object_missing` with a list of sampled object names and missing STL surface file paths.
- The solver may not start because the function object cannot initialize.

## Diagnostic Checklist
1. Run `validate_case_static` and confirm the error type `function_object_sampled_object_missing`.
2. Read `system/controlDict` with `read_openfoam_file` and inspect the `functions` block.
3. Identify the #include line(s) that define the sampled function objects. The error evidence may include the sampled object names (e.g., `sampled.plane-0.25`) and the function object name (e.g., `sampled`). Look for `#include "sampling"` or similar include files.
4. Verify that removing the include does not affect other essential function objects. The remaining function objects (e.g., `abort`, `scalarTransport`) should remain intact.

## Relevant Files
- `system/controlDict` (functions block)

## Allowed Modification Scope
- Remove the #include line that references the sampled function object from the `functions` block.
- Use `patch_dictionary_block` to replace the `functions` block with the original content minus the offending include line.

## Forbidden Actions
- Do not remove other function object includes unless they are also related to the missing surfaces.
- Do not replace the entire `functions` block with a hardcoded template unless the original block is exactly the known set of includes and the removal is safe.

## MCP Tool Guidance
- Use `read_openfoam_file` to get the current `functions` block content.
- Use `patch_dictionary_block` with `block_name: functions` and `block_body` set to the original content with the offending include line removed.
- After modification, run `validate_case_static` to confirm the fix.

## Repair/Setup Plan Requirements
1. Read `system/controlDict`.
2. Extract the `functions` block content.
3. Identify the #include line that matches the missing sampled function object (e.g., `#include "sampling"`). Use the error evidence to confirm the correspondence.
4. Remove that line, preserving all other includes and the block structure.
5. Write the new `functions` block back using `patch_dictionary_block`.
6. Run `validate_case_static`. If the error persists, check for multiple sampled function objects or incorrectly removed includes.

## Validation Requirements
- `validate_case_static` must pass without the `function_object_sampled_object_missing` error.
- The remaining function objects (e.g., `abort`, `scalarTransport`) should still be present and not cause new errors.

## Evidence And Limits
- This skill is based on a repair where the functions block contained `#include "abort"`, `#include "scalarTransport"`, and `#include "sampling"`. The `#include "sampling"` was removed, resolving the error and allowing the solver to complete successfully.
- The skill is applicable only when the missing STL surfaces are not available and the sampling output is not essential. If the user can provide the STL files or the sampling is required, do not apply this skill.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_remove_missing_sampled_surfaces_bf875a-944b4c37`

## Purpose

Remove sampled function objects from `system/controlDict` that reference STL surface files which are missing from the case, so that static validation passes and the solver can run without fatal errors related to missing surface assets.

## Typical Symptoms

- `validate_case_static` fails with finding type `function_object_sampled_object_missing`.
- The diagnostic message lists one or more `sampled` function objects (e.g., `sampled.plane-0.25`, `sampled.plane-0.45`, `sampled.plane-0.55`) and their missing STL surface files (e.g., `plane-0.25.stl`, `plane-0.45.stl`, `plane-0.55.stl`).
- The case may contain a `#include "sampling"` or an inline `sampled` function object block inside the `functions` dictionary of `system/controlDict`.

## Diagnostic Checklist

1. Read the static validation finding to obtain the list of missing surface assets and the sampled object names.
2. Use `read_openfoam_file` to inspect the `functions` dictionary in `system/controlDict`.
3. Identify the exact `#include` or inline block that contains the problematic sampled function objects.
   - If the functions are included via a file (e.g., `#include "sampling"`), locate that include line.
   - If the functions are defined inline as a named block (e.g., `sampled1 { ... }`), locate the block.
4. Confirm that the sampled objects listed in the finding match those in the include or block.
5. Verify that other function objects (e.g., `abort`, `scalarTransport`) are not missing surface assets and are still required.

## Relevant Files

- `system/controlDict` (specifically the `functions` dictionary)

## Allowed Modification Scope

- Remove only the `#include` or inline block that directly references the missing STL surface files.
- Preserve all other function objects that are not referenced in the missing surface assets diagnostic.
- If the entire `functions` dictionary consists solely of the problematic include and a few known safe includes (e.g., `#include "abort"`, `#include "scalarTransport"`), the agent may replace the `functions` block with the safe includes only, but this must be explicitly justified by the evidence.

## Forbidden Actions

- Do not remove function objects that are not listed in the missing surface assets diagnostic.
- Do not replace the entire `functions` block with a hardcoded minimal set unless the original content is proven to contain only the safe includes and the problematic include.
- Do not edit `system/controlDict` entries outside the `functions` dictionary.

## MCP Tool Guidance

- **`read_openfoam_file`**: read the current `system/controlDict` to extract the `functions` block content.
- **`patch_dictionary_block`**: replace the `functions` block with the cleaned version. The `block_name` argument must be `"functions"` and the `block_body` must be the sanitized content (without the problematic include or block).
- **`validate_case_static`**: used after the repair to confirm the error is resolved.

## Repair/Setup Plan Requirements

1. Parse the diagnostic from the static validation failure to collect the names of the missing surface assets and the associated sampled function objects.
2. Read `system/controlDict` to obtain the full `functions` dictionary.
3. If the sampled objects are in a separate file included via `#include`, remove that include line.
4. If the sampled objects are defined inline as a named block, remove that block.
5. Construct the new `functions` block body without the offending content.
6. Apply the change with `patch_dictionary_block`.
7. Run `validate_case_static` to verify the fix.

## Validation Requirements

- After the repair, `validate_case_static` must no longer report `function_object_sampled_object_missing`.
- The solver must be able to start and run without errors related to missing surface files.

## Evidence And Limits

- This skill is derived from a successful repair of a transonic bump case where `system/controlDict` contained a `#include "sampling"` referencing three missing STL files. The repair removed the `#include "sampling"` line, leaving the `#include "abort"` and `#include "scalarTransport"` intact, and the solver subsequently ran to completion.
- The skill is applicable only when the missing surfaces are truly unavailable and the sampled function objects are not required for the simulation results.
- If the user later provides the missing STL files, the sampled function objects can be restored; this skill does not permanently delete the function objects, only removes them from the active `functions` block.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_remove_sampled_block_missing_stl_dc4891-446bae5f`

## Purpose

Remove the `sampled` function object block from `system/fieldTransfer` when the solver fails because the required STL surface files (e.g., `plane-0.25.stl`, `plane-0.45.stl`, `plane-0.55.stl`) are missing. This disables the sampling function objects and allows the solver to proceed.

## Typical Symptoms

- `validate_case_static` returns a finding of type `function_object_sampled_object_missing`.
- The solver log contains lines like:
  - `Could not locate subregion "sampled.plane-0.25"`
  - `Failed lookup of sampled.plane-0.25 (objectRegistry functionObjects)`
- The `system/controlDict` `functions` block includes `#include "sampling"` or `#include "fieldTransfer"` which references the `sampled` block.

## Diagnostic Checklist

1. Run `validate_case_static` and confirm the finding.
2. Check that `system/fieldTransfer` exists and contains a `sampled` block.
3. Verify that the referenced STL surface files are indeed missing from the case directory.

## Relevant Files

- `system/fieldTransfer` (the file containing the `sampled` block)
- `system/controlDict` (the `functions` block that includes the sampled function objects)

## Allowed Modification Scope

- Remove the `sampled` block from `system/fieldTransfer` using `remove_dictionary_block`.
- Do not modify any other function object blocks or the `functions` include in `system/controlDict` unless the block removal alone is insufficient.

## Forbidden Actions

- Do not blindly edit the `functions` block in `system/controlDict` to remove the `#include` line; that can break other function objects.
- Do not create or fabricate fake STL files.

## MCP Tool Guidance

- `remove_dictionary_block` with `relative_path: system/fieldTransfer` and `block_name: sampled`.
- `validate_case_static` after the removal to ensure the error is resolved.

## Repair/Setup Plan Requirements

1. Execute `remove_dictionary_block` to delete the `sampled` block.
2. Run `validate_case_static` to confirm the case is clean.

## Validation Requirements

- After repair, `validate_case_static` must return zero findings.

## Evidence And Limits

- This skill is based on a successful repair for `rhoSimpleFoam` where the `sampled` block referenced three missing STL planes. The same error can occur for any solver using function objects with missing STL surfaces.
- The repair is only safe if the user does not require the sampled data for post-processing. If sampling is essential, the user must provide the STL files or modify the sampling configuration.
- The action is irreversible (backup is created automatically) but can be reverted by restoring the backup file.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_remove_missing_sampled_surface_function_o_59b635-0b8678ab`

## Purpose
Resolve the `function_object_sampled_object_missing` static validation error by removing the function object that references missing STL surface files. This error occurs when the `system/controlDict` functions block includes a `sampled` function object whose source surface STL files are not present in the case directory.

## Typical Symptoms
- Static validation reports: "controlDict functions reference sampled surface objects whose source surface files are missing".
- The diagnostics include a list of missing STL files (e.g., `plane-0.25.stl`, `plane-0.45.stl`, `plane-0.55.stl`).
- The case may have been copied from a template that included sampling planes meant for post-processing, but the associated STL files were not provided.

## Diagnostic Checklist
1. Review the static validation output to identify the exact error type `function_object_sampled_object_missing`.
2. Note the sampled object names and missing STL files listed in the diagnostics.
3. Use `inspect_control_dict_functions` (or `read_openfoam_file` on `system/controlDict`) to examine the `functions` block.
4. Locate the `#include` directive or direct block that defines the offending `sampled` function object. The include path may be `$FOAM_CASE/system/fieldTransfer` or similar.
5. Confirm that the function object is not essential for the simulation (e.g., it is only for post-processing) and that the required STL files cannot be provided.

## Relevant Files
- `system/controlDict` (functions block)
- `system/fieldTransfer` (if the sampled function object is defined in a separate file)
- The STL files referenced (e.g., `plane-0.25.stl`, etc.) are missing.

## Allowed Modification Scope
- Remove the specific `sampled` function object block or its `#include` directive, **not** the entire `functions` block.
- Use `remove_dictionary_block` to delete the block from `system/fieldTransfer` or the `functions` block in `system/controlDict`.
- If the function object is defined via an `#include`, you may remove the `#include` line from the `functions` block (using `patch_dictionary_block` to replace the whole `functions` block is **not allowed** unless you can guarantee no other function objects are lost).

## Forbidden Actions
- Do not replace the entire `functions` block with a hardcoded set of includes, as this may discard other function objects required by the user.
- Do not delete function objects that are not causing the error.
- Do not attempt to create or locate the missing STL files unless explicitly instructed by the user.

## MCP Tool Guidance
- `inspect_control_dict_functions` or `read_openfoam_file` to inspect the block.
- `remove_dictionary_block` to delete the offending block.
- `validate_case_static` to verify the fix.

## Repair/Setup Plan Requirements
1. Identify the block name and file path of the sampled function object.
2. Execute `remove_dictionary_block` with the appropriate `relative_path` and `block_name`.
3. Run `validate_case_static` to confirm the error is resolved.

## Validation Requirements
- No remaining `function_object_sampled_object_missing` findings in static validation.
- The solver must be able to start (static validation pass).

## Evidence And Limits
- This skill is based on a successful repair of an ASJ case where three sampled planes were removed.
- The skill is applicable only when the missing STL files are not available and the sampled function object is not mission-critical.
- If the user intends to provide the STL files later, skip this repair and ask for the files.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_remove_sampled_include_missing_stl_5d1687-4ce44a68`

# Repair Skill: Remove Sampled Function Object Include When STL Files Are Missing

## Purpose

Resolve the fatal `function_object_sampled_object_missing` error by removing the `#include` directive from the `functions` block in `system/controlDict` that references a sampled function object whose surface STL files are not present. This allows the solver to proceed without sampling, which is safe when the sampled output is not required by the user.

## Typical Symptoms

- `validate_case_static` reports `function_object_sampled_object_missing`.
- Solver log contains patterns like `could not locate subregion "sampled.plane-X"` or `failed lookup of sampled.plane-X`.
- The `system/controlDict` file includes a `#include` for a sampling configuration (e.g., `#include "sampling"` or `#include "fieldTransfer"`), and the referenced STL files do not exist in the case directory.

## Diagnostic Checklist

1. Run `validate_case_static` – if it returns a `function_object_sampled_object_missing` finding, note the exact missing sampled object names (e.g., `sampled.plane-0.25`).
2. Use `inspect_openfoam_dict` to read the `functions` block in `system/controlDict`.
3. Identify the `#include` line that corresponds to the missing sampled object. The include may be named `sampling`, `fieldTransfer`, or another user-defined name.
4. Confirm that the user does not require the sampled output for post-processing. If the output is needed, skip this skill and attempt to locate or provide the missing STL files.

## Relevant Files

- `system/controlDict` (specifically the `functions` block)
- The include file referenced (e.g., `system/sampling` or `system/fieldTransfer`) – this file may contain the definition of the missing sampled surface, but the skill only needs to remove the `#include` line.

## Allowed Modification Scope

- Remove exactly one `#include` line from the `functions` block that references the failing sampled object.
- Preserve all other `#include` lines and function objects in the `functions` block.

## Forbidden Actions

- Do not delete or modify any other file or dictionary block.
- Do not replace the entire `functions` block with a hardcoded list of includes; always inspect the existing block first.
- Do not create dummy STL files unless the user explicitly requests sampling.

## MCP Tool Guidance

- `inspect_openfoam_dict` (with `relative_path = "system/controlDict"`): obtain the exact content of the `functions` block.
- `patch_dictionary_block`: replace the `functions` block with the original content minus the offending `#include` line. The new block body must preserve the exact formatting of the remaining includes.
- `validate_case_static`: verify that the error is gone and no new static issues are introduced.

## Repair/Setup Plan Requirements

1. Read the `functions` block using `inspect_openfoam_dict`.
2. Construct a new block body that omits the problematic `#include` line.
3. Apply the change with `patch_dictionary_block`.
4. Run `validate_case_static`.
5. If the user later decides to enable sampling, the `#include` can be restored and the missing STL files must be provided.

## Validation Requirements

- `validate_case_static` must return zero findings related to `function_object_sampled_object_missing`.
- The solver must start and complete without the earlier fatal error.

## Evidence And Limits

- This skill was validated on a steady compressible turbulent RANS case (2D coflowing jet, solver `rhoSimpleFoam`).
- The repair removed a `#include "sampling"` that was causing fatal lookup errors for three missing STL files (`sampled.plane-0.25`, `sampled.plane-0.45`, `sampled.plane-0.55`).
- The skill is applicable to any OpenFOAM case where a `functions` block includes a sampled object that cannot be resolved due to missing STL surfaces, and the user does not need the sampling output.
- If the user intends to use the sampling, this skill must not be applied; instead, the missing STL files must be supplied.
- The skill does not depend on the solver, physics, mesh type, or field configuration.

## Merged Candidate Evidence

Source proposal: `proposal-repair_function_object_sampled_object_missing_0a0773-535af490`

# Repair Function Object Sampled Object Missing 0A0773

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

Source proposal: `proposal-repair_repair_remove_missing_sampled_function_object_5be36b-737123b8`

## Purpose

Repair OpenFOAM cases where the `validate_case_static` check reports a fatal `function_object_sampled_object_missing` error. This error occurs when the `functions` block in `system/controlDict` (or an included file) references a sampled function object whose source STL surface files are missing. The repair safely removes the offending function object block, leaving other function objects intact.

## Typical Symptoms

- `validate_case_static` fails with a finding of type `function_object_sampled_object_missing`.
- The error message contains `controlDict functions reference sampled surface objects whose source surface files are missing`.
- The solver log (if attempted) shows `could not locate subregion "sampled.plane-0.XX"` and `failed lookup of sampled.plane-0.XX`.
- The error evidence lists multiple missing STL files (e.g., `plane-0.25.stl`, `plane-0.45.stl`, `plane-0.55.stl`) and provides a recommended removal block.

## Diagnostic Checklist

1. Run `validate_case_static` on the case.
2. Examine the finding's `evidence.recommended_removal_actions`. It should contain one or more actions with `relative_path` and `block_name`.
3. Verify that the block to be removed is indeed the sampled function object and that no other function objects depend on it.
4. Confirm that the missing STL files are not available and that the sampled surfaces are not required for the current simulation.

## Relevant Files

- `system/controlDict` (contains the `functions` include)
- `system/fieldTransfer` (or the included file that defines the sampled function object)
- The missing STL files may be expected in the case root, `system/`, or `constant/triSurface/`.

## Allowed Modification Scope

Only remove the dictionary block identified by the error's recommended removal action. Use `remove_dictionary_block` with the exact `relative_path` and `block_name` from the error evidence. Do not modify any other files or blocks.

## Forbidden Actions

- Do not remove the entire `functions` block in `system/controlDict`.
- Do not remove other function objects such as `abort` or `scalarTransport`.
- Do not attempt to create or copy STL files unless the user explicitly provides them.

## MCP Tool Guidance

- Use `remove_dictionary_block` to remove the offending block. Example call: `remove_dictionary_block(case_path="${case_path}", relative_path="system/fieldTransfer", block_name="sampled")`.
- After removal, run `validate_case_static` to confirm the case is clean.
- If the error persists, inspect the remaining functions with `inspect_control_dict_functions` or `inspect_openfoam_dict`.

## Repair/Setup Plan Requirements

1. Parse the `validate_case_static` failure to extract the first `recommended_removal_action`.
2. Call `remove_dictionary_block` with the extracted `relative_path` and `block_name`.
3. Call `validate_case_static` again.
4. If the case passes, end the repair; if new errors appear, abort and report.

## Validation Requirements

After removal, the case must pass `validate_case_static` with zero findings. The remaining function objects (abort, scalarTransport) must still be present in `system/controlDict`.

## Evidence And Limits

This skill is based on a successful repair in a compressible turbulent RANS jet case using `rhoSimpleFoam`. The error was triggered by a sampled function object referencing three missing plane STL files. Removing the `sampled` block from `system/fieldTransfer` resolved the error and allowed the solver to complete. The skill is applicable whenever the same error type appears and a clear removal block is recommended. It does not handle cases where the sampled surfaces are essential for post-processing; in those situations the missing STL files must be provided instead.

## Merged Candidate Evidence

Source proposal: `proposal-repair_function_object_sampled_object_missing_223cc5-90e8b271`

# Repair Function Object Sampled Object Missing 223Cc5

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

Source proposal: `proposal-repair_function_object_sampled_object_missing_970544-45696911`

# Repair Function Object Sampled Object Missing 970544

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

Source proposal: `proposal-repair_function_object_sampled_object_missing_e4a5f3-d62585b1`

# Repair Function Object Sampled Object Missing E4A5F3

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

Source proposal: `proposal-repair_function_object_sampled_object_missing_104113-09d18b84`

# Repair Function Object Sampled Object Missing 104113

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

Source proposal: `proposal-repair_function_object_sampled_object_missing_c993da-05734579`

# Repair Function Object Sampled Object Missing C993Da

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

Source proposal: `proposal-repair_function_object_sampled_object_missing_57ce6d-affa494e`

# Repair Function Object Sampled Object Missing 57Ce6D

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

Source proposal: `proposal-repair_function_object_sampled_object_missing_5a0e8d-4e5f480b`

# Repair Function Object Sampled Object Missing 5A0E8D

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

Source proposal: `proposal-repair_function_object_sampled_object_missing_fcef52-18d42280`

# Repair Function Object Sampled Object Missing Fcef52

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

Source proposal: `proposal-repair_function_object_sampled_object_missing_1c8ab9-3d6259b9`

# Repair Function Object Sampled Object Missing 1C8Ab9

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

Source proposal: `proposal-repair_function_object_sampled_object_missing_59e82e-b4eb8553`

# Repair Function Object Sampled Object Missing 59E82E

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

Source proposal: `proposal-repair_function_object_sampled_object_missing_027a7a-221faa1c`

# Repair Function Object Sampled Object Missing 027A7A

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
