## Purpose
Resolve the fatal static validation error "fvOptions block references missing cellZone" by removing the entire fvOptions file when the referenced cellZone does not exist in the mesh and the fvOptions file contains only the problematic block(s).

## Typical Symptoms
- validate_case_static reports a fatal finding: "fvOptions block porosity1 references missing cellZone: porousZone".
- The mesh has no cellZones defined.
- The system/fvOptions file contains a DarcyForchheimer porosity block with cellZone porousZone.

## Diagnostic Checklist
1. Run validate_case_static to confirm the error type is fvoptions_missing_cell_zone.
2. Read system/fvOptions with read_openfoam_file to inspect its contents.
3. Check if any other functional blocks (e.g., sources, constraints) exist in the file.
4. Inspect the mesh (inspect_mesh_boundary or run checkMesh) to confirm that no cellZones are defined.
5. Determine if the user requires fvOptions for the simulation; if not, removal is safe.

## Relevant Files
- system/fvOptions
- constant/polyMesh/boundary (or cellZones file if present)
- system/controlDict (if functions reference fvOptions)

## Allowed Modification Scope
- Remove the entire fvOptions file by writing an empty fvOptions FoamFile dictionary.
- Alternatively, if only the specific block is problematic and other blocks are needed, remove just that block using patch_dictionary_block.

## Forbidden Actions
- Do not remove fvOptions if it contains other required blocks.
- Do not delete the file if the user explicitly needs fvOptions.
- Do not modify field files or solver settings.

## MCP Tool Guidance
- Use read_openfoam_file to read system/fvOptions.
- Use inspect_mesh_boundary to check for cellZones; also inspect_openfoam_dict on constant/polyMesh/boundary for cellZones.
- If safe, use write_openfoam_file to replace the file with an empty fvOptions dictionary content.
- Alternatively, use patch_dictionary_block with block_name "porosity1" and block_body "" to remove just that block.
- Always run validate_case_static after modification.

## Repair/Setup Plan Requirements
1. Confirm the error is fvoptions_missing_cell_zone and the file is system/fvOptions.
2. Read the file to see if it contains only the problematic block.
3. Verify mesh has no cellZones.
4. If conditions met, write the empty file.
5. Validate.

## Validation Requirements
- validate_case_static must pass without fvOptions errors.
- The solver should start without complaints about fvOptions.

## Evidence And Limits
Based on successful repair in flatPlateZPG_5e6 case where the fvOptions file contained only a DarcyForchheimer porosity block referencing a missing cellZone. The repair removed the entire file, and the case subsequently validated and ran successfully. This skill is limited to cases where the missing cellZone is the only issue and no other fvOptions are needed. If the mesh actually has cellZones but the name is misspelled, a different repair (e.g., renaming the cellZone) should be used.

## Merged Candidate Evidence

Source proposal: `proposal-repair_fvoptions_missing_cell_zone_4ba22a-c90820f3`

# Repair Fvoptions Missing Cell Zone 4Ba22A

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
