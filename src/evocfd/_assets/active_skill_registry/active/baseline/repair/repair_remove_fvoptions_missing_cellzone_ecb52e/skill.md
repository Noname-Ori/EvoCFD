# Skill: Remove Unnecessary fvOptions with Missing Cell Zone

## Purpose

Repair a static validation failure where `system/fvOptions` contains a block (e.g., `porosity1`) that references a cell zone that does not exist in the mesh. If the file contains no other fvOptions that are required by the case, the safest repair is to replace the entire file with a minimal no-op dictionary.

## Typical Symptoms

- `validate_case_static` returns `fvoptions_missing_cell_zone` fatal error.
- The error message indicates a specific block (e.g., `porosity1`) references a cell zone that is not present in `constant/polyMesh/boundary` or any cell zone file.
- The mesh has no cell zones (available_cell_zones is empty).

## Diagnostic Checklist

1. Use `read_openfoam_file` or `inspect_openfoam_dict` to examine the contents of `system/fvOptions`.
2. Verify that the file contains **only** the problematic block and no other active fvOptions (e.g., no other `porosity1`, `MRF`, `scalarCodedSource`, etc.).
3. Confirm that the user intent does not require any fvOptions (e.g., no porous media, no momentum sources).

## Relevant Files

- `system/fvOptions` (the file to be replaced)
- `constant/polyMesh/boundary` (to confirm no relevant cell zones)

## Allowed Modification Scope

- **Only** replace the entire `system/fvOptions` file with a minimal header when the diagnostic checklist is fully satisfied.

## Forbidden Actions

- Do **not** delete or overwrite the file if any other fvOptions blocks are present.
- Do **not** modify the file without first reading its content.

## MCP Tool Guidance

- `read_openfoam_file(case_path, relative_path="system/fvOptions")` – Inspect the file content.
- `write_openfoam_file(case_path, relative_path="system/fvOptions", content=...)` – Write the minimal file.
- `validate_case_static(case_path)` – After replacement, confirm no remaining fvOptions errors.

## Repair/Setup Plan Requirements

1. Read the entire `system/fvOptions` file.
2. If the file contains only the problematic block (e.g., `porosity1`) and no other options, and the user does not require fvOptions, proceed to step 3. Otherwise, stop and do not use this skill.
3. Replace the file with the following minimal content:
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
4. Run `validate_case_static` to confirm the error is resolved.

## Validation Requirements

- After the repair, `validate_case_static` must no longer report `fvoptions_missing_cell_zone`.

## Evidence And Limits

- This skill is based on a successful repair of case `2DZP` where a template `porosity1` block referenced a non-existent cell zone. The mesh had no cell zones, and the user had no intention of using fvOptions.
- The skill is safe only when the file contains **only** the problematic block. If the file contains other necessary fvOptions, this skill must be skipped.
- The skill does not modify mesh files; it only replaces a case-level dictionary.
