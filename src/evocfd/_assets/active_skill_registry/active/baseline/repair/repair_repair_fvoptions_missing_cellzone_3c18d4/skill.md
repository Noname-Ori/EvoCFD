## Purpose

Remove inherited `system/fvOptions` that contain references to cellZones not present in the mesh. The repair replaces the file with a minimal, valid dictionary declaring no options, allowing the solver to proceed without fvOptions.

## Typical Symptoms

- Static validation (`validate_case_static`) fails with a fatal finding:
  - `type: fvoptions_missing_cell_zone`
  - `file: system/fvOptions`
  - location: `porosity1/cellZone` (or any option block referencing a missing cellZone)
- The mesh contains no cellZones (evidence: `available_cell_zones: []`).

## Diagnostic Checklist

1. Confirm the static validation finding is exactly `fvoptions_missing_cell_zone`.
2. Verify the mesh has no cellZones by inspecting the finding's `evidence.available_cell_zones`.
3. Ensure no other fvOptions errors are present.

## Relevant Files

- `system/fvOptions` (the file to be overwritten).
- The mesh boundary/zone files (read-only).

## Allowed Modification Scope

- Only the content of `system/fvOptions` may be replaced. No other files are touched.

## Forbidden Actions

- Do not modify mesh files.
- Do not attempt to patch individual entries; the entire file must be replaced because the inherited options are irrelevant to the mesh.

## MCP Tool Guidance

- `write_openfoam_file`: used to overwrite `system/fvOptions` with the minimal content.
- `validate_case_static`: run after the write to confirm the repair.

## Repair/Setup Plan Requirements

1. The repair must be triggered only when the recorded error is `fvoptions_missing_cell_zone`.
2. The written content must be exactly the minimal dictionary shown above.
3. After writing, run `validate_case_static` and check for success.

## Validation Requirements

- The second tool call (`validate_case_static`) must return no fatal findings related to fvOptions.

## Evidence And Limits

- Evidence: derived from a successful repair in case 2DZP (simpleFoam, flat plate, no mesh cellZones).
- The repair is safe for any OpenFOAM case where `fvOptions` is not needed and the only error is a missing cellZone reference.
- If the case intentionally uses fvOptions and the missing cellZone is a mesh setup error, this skill is not appropriate; the repair agent should instead ask for the correct mesh or provide guidance.
- The skill does not preserve any original fvOptions content; a backup is created automatically by `write_openfoam_file`.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_fvoptions_missing_cellzone_bdc151-7a9b05ee`

# Repair Missing CellZone in fvOptions

## Purpose
Resolve a fatal static validation error where `system/fvOptions` references a cellZone that does not exist in the mesh, and the file contains only that offending block.

## Typical Symptoms
- `validate_case_static` reports `fvoptions_missing_cell_zone`
- The diagnostic identifies the option block and the missing cell zone name
- The case mesh has no cell zones (availableCellZones is empty)

## Diagnostic Checklist
1. Run `validate_case_static` to confirm the error.
2. Use `read_openfoam_file` to inspect `system/fvOptions`.
3. Verify that the file contains exactly one option block and that block references the missing cell zone.
4. Confirm that no other parts of the case (e.g., boundary conditions, other dictionaries) depend on the missing cell zone.

## Relevant Files
- `system/fvOptions` (the file that will be removed)

## Allowed Modification Scope
- Replace `system/fvOptions` with a minimal file containing only a comment (no active options).
- Equivalent: patch the entire block to empty, or use `write_openfoam_file` to overwrite.

## Forbidden Actions
- Do not attempt to add cell zones to the mesh.
- Do not modify other case files to delete references to the missing cell zone.
- Do not remove fvOptions if the file contains other blocks that the case requires.

## MCP Tool Guidance
- `read_openfoam_file` to read the current fvOptions.
- `write_openfoam_file` to replace it with a minimal file (content: FoamFile header + comment only).
- `validate_case_static` to confirm the error is gone.

## Repair/Setup Plan Requirements
1. Read `system/fvOptions`.
2. If the file contains only the offending block, write a minimal fvOptions:
   ```
   FoamFile
   {
       version     2.0;
       format      ascii;
       class       dictionary;
       object      fvOptions;
   }
   // No finite-volume options are enabled for this mesh.
   ```
3. Run `validate_case_static` to verify the error is resolved.

## Validation Requirements
- `validate_case_static` must pass with no `fvoptions_missing_cell_zone` errors.
- The solver must start (or pass later checks) without fvOptions-related failures.

## Evidence And Limits
- This skill is based on a successful repair in a simpleFoam case where the only fvOptions block was a `porosity1` source referencing a non-existent `porousZone`.
- The skill is safe only when the file contains exactly one block and the case does not need any fvOptions.
- If the file contains multiple blocks, remove only the offending block using `patch_dictionary_block` with an empty body, but doing so is outside this skill’s scope.
- The skill must not be applied if the mesh actually has cell zones but the name is misspelled; in that case the fvOptions cellZone entry should be corrected.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_remove_fvoptions_missing_cellzone_5fee78-25502c99`

# Skill: Remove fvOptions Missing Cell Zone

## Purpose
Fix a static validation failure caused by an fvOptions block that references a cell zone not present in the mesh. When the mesh has no cell zones at all, the entire fvOptions file is replaced with a minimal placeholder to remove the invalid block.

## Typical Symptoms
- Static validation error: `fvoptions_missing_cell_zone`
- The error message indicates a cell zone (e.g., `porousZone`) is not in the mesh.
- The mesh boundary inspection shows no cell zones (empty `available_cell_zones`).

## Diagnostic Checklist
1. Confirm the error is `fvoptions_missing_cell_zone` from `validate_case_static`.
2. Verify that the mesh has no cell zones (the error evidence should list `available_cell_zones` as empty).
3. If the mesh has any cell zones, do NOT apply this skill.

## Relevant Files
- `system/fvOptions` (the file to be replaced)

## Allowed Modification Scope
- Replace the entire `system/fvOptions` content with a minimal placeholder that contains no active fvOptions.

## Forbidden Actions
- Do not modify mesh files.
- Do not remove or alter other system files.
- Do not apply this skill if the mesh has any cell zones.

## MCP Tool Guidance
- `write_openfoam_file`: used to overwrite `system/fvOptions` with the placeholder.
- `validate_case_static`: used to confirm the error is resolved.

## Repair/Setup Plan Requirements
1. Ensure the preconditions are met: error type `fvoptions_missing_cell_zone` and mesh has no cell zones.
2. Write the minimal fvOptions file.
3. Run `validate_case_static` to verify the fix.

## Validation Requirements
- `validate_case_static` must return no findings.

## Evidence And Limits
- This skill is based on a successful repair in a backward-facing step RANS case where the mesh had no cell zones and an fvOptions `porosity1` block referenced a non-existent `porousZone`.
- The repair is safe only when the mesh has no cell zones; otherwise, it could remove valid fvOptions entries.
- The placeholder file is generic and does not depend on any case-specific physics.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_remove_fvoptions_missing_cellzone_92fe1c-8694f681`

## Purpose

Resolve a fatal validate_case_static error caused by an fvOptions file that references a cell zone that does not exist in the mesh, when the mesh itself has no cell zones. The repair replaces the entire fvOptions file with a minimal empty dictionary, allowing the solver to proceed.

## Typical Symptoms

- validate_case_static returns a finding of type `fvoptions_missing_cell_zone`
- The diagnostic message resembles: `fvOptions block <blockName> references missing cellZone: <zone>`
- The `available_cell_zones` array in the diagnostic is empty
- The case mesh does not contain any cell zones (no constant/polyMesh/cellZones file or empty cellZones)

## Diagnostic Checklist

1. Run `validate_case_static` on the case.
2. If the error is present, inspect the mesh for cell zones using `inspect_case` or `inspect_mesh_boundary`.
3. Confirm that no cell zones exist.
4. Read `system/fvOptions` to verify the content and the offending block.

## Relevant Files

- `system/fvOptions` (the file to be replaced)
- `constant/polyMesh/cellZones` (if present, would indicate cell zones exist)

## Allowed Modification Scope

Only `system/fvOptions` may be modified. The file must be replaced with the minimal no-options dictionary content shown in the tool plan.

## Forbidden Actions

- Do not delete or modify fvOptions if the mesh contains any cell zones.
- Do not edit any other dictionary files (fvSchemes, fvSolution, etc.).
- Do not attempt to add the missing cell zone unless the user explicitly requests it.

## MCP Tool Guidance

- `read_openfoam_file` to inspect the current fvOptions content.
- `write_openfoam_file` to replace the file with the minimal empty dictionary.
- `validate_case_static` to confirm the error is resolved.

## Repair/Setup Plan Requirements

The repair must be executed as a macro_tool_plan with the three steps: read the file (optional but recommended), write the replacement, and run static validation. All arguments must use the case path placeholder `${case_path}`.

## Validation Requirements

- `validate_case_static` must return no findings after the repair.
- The solver should be run to confirm the case is functional and no other errors are hidden.

## Evidence And Limits

This skill is derived from a successful repair on a flat plate ZPG RANS case where the fvOptions file was an artifact from a previous case and the mesh had no cell zones. It is only applicable when the mesh has no cell zones and the fvOptions error is the sole blocker. If the user intends to use fvOptions (e.g., for porous media, MRF, or explicit sources), the skill should be skipped and the user should be prompted to provide the correct cell zone.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_clear_fvoptions_missing_cellzone_ad66f9-788e804a`

## Purpose
Clear a `system/fvOptions` file that references a non-existent cell zone when the mesh has no cell zones. This prevents a fatal static-validation error (`fvoptions_missing_cell_zone`) and allows the solver to proceed without fvOptions.

## Typical Symptoms
- `fvoptions_missing_cell_zone` error from `validate_case_static`.
- The file `system/fvOptions` contains a block (e.g., `porosity1`) with a `cellZone` entry pointing to a zone that does not exist in the mesh.
- The mesh boundary inspection (`inspect_mesh_boundary`) shows no cell zones (`available_cell_zones` is empty).
- The user has not requested any fvOptions physical models.

## Diagnostic Checklist
1. Run `validate_case_static` and look for `fvoptions_missing_cell_zone`.
2. If the error is present, read `system/fvOptions` to identify the offending block.
3. Inspect the mesh cell zones using `inspect_mesh_boundary` or the diagnostics of `validate_case_static`.
4. Confirm that the mesh contains zero cell zones.
5. Verify that the user does not intend to use fvOptions (e.g., no mention of porous media, MRF, or explicit source terms in the intent).

## Relevant Files
- `system/fvOptions` (the file to be repaired)
- `constant/polyMesh/boundary` (or `inspect_mesh_boundary` output) to check cell zones

## Allowed Modification Scope
- Replace the entire content of `system/fvOptions` with a minimal dictionary that contains only a comment stating no options are enabled.
- No other files are modified.

## Forbidden Actions
- Do not clear `system/fvOptions` if the mesh has any cell zones.
- Do not modify the file if the user explicitly requires fvOptions.
- Do not attempt to "fix" the missing cell zone by creating a cell zone; that is a separate mesh-modification task.

## MCP Tool Guidance
- `read_openfoam_file` to inspect the current `system/fvOptions`.
- `inspect_mesh_boundary` to confirm the absence of cell zones.
- `write_openfoam_file` to replace the file with the no-options content.
- `validate_case_static` to verify the error is resolved.

## Repair/Setup Plan Requirements
1. Confirm that the mesh has no cell zones.
2. Overwrite `system/fvOptions` with the minimal content:
   ```
   FoamFile
   {
       version     2.0;
       format      ascii;
       class       dictionary;
       object      fvOptions;
   }

   // No finite-volume options are enabled for this mesh.
   ```
3. Run `validate_case_static` and ensure the error is cleared.

## Validation Requirements
- No `fvoptions_missing_cell_zone` error after repair.
- The mesh remains unchanged (no cell zones added).
- The solver can start without fVOptions-related fatal errors.

## Evidence And Limits
- This skill is derived from a successful repair on a backward-facing step case where the mesh had zero cell zones and the `system/fvOptions` file contained a stray `porosity1` block.
- It is safe to replay only when the mesh has no cell zones and the error is `fvoptions_missing_cell_zone`.
- If the mesh later gains cell zones, this skill must not be used.
- If the user needs fvOptions, this skill is inapplicable; the agent should ask the user or skip the repair.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_remove_fvoptions_missing_cellzone_72fcfa-0a40230c`

## Purpose
Remove a system/fvOptions file that contains a block referencing a non-existent cell zone when the mesh has no cell zones. This eliminates a fatal static validation error and allows the solver to proceed without fvOptions.

## Typical Symptoms
- validate_case_static fails with error type fvoptions_missing_cell_zone.
- The error message specifies a block (e.g., porosity1) referencing a missing cellZone (e.g., porousZone).
- Mesh inspection shows zero cell zones.

## Diagnostic Checklist
1. Run validate_case_static to confirm the error.
2. Inspect mesh boundary/cell zones with inspect_mesh_boundary or equivalent to verify no cell zones exist.
3. Read system/fvOptions to ensure the file only contains the problematic block(s) and no other valid fvOptions.

## Relevant Files
- system/fvOptions (the file to be replaced)
- constant/polyMesh/boundary (checked for cell zones)

## Allowed Modification Scope
- Replace the entire system/fvOptions file with an empty dictionary.

## Forbidden Actions
- Do not modify the mesh or any other case files.
- Do not partially delete a block; the whole file is replaced only when no other valid fvOptions exist.

## MCP Tool Guidance
- Use write_openfoam_file to write the empty fvOptions dictionary.
- Use validate_case_static to confirm the repair.

## Repair/Setup Plan Requirements
1. Execute write_openfoam_file with the exact empty fvOptions content as shown in the tool plan.
2. Execute validate_case_static to verify the error is resolved.

## Validation Requirements
- After repair, validate_case_static must return no findings.
- The solver must start without fvOptions-related fatal errors.

## Evidence And Limits
- This skill is derived from a successful repair where the only fvOptions entry was a porosity block referencing a missing cell zone and the mesh had no cell zones.
- It is safe only when the mesh indeed has no cell zones and the entire fvOptions file is replaceable.
- If other valid fvOptions are present, do not apply this skill; instead, remove only the offending block or fix the cell zone reference.
