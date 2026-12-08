## Purpose
Fix scalarTransportFoam failures caused by missing laplacian(DT,T) scheme entry in system/fvSchemes/laplacianSchemes.

## Typical Symptoms
- Solver log: "FOAM FATAL IO ERROR: Entry 'laplacian(DT,T)' not found in dictionary "system/fvSchemes/laplacianSchemes""
- error_type: missing_fvschemes_entry
- Solver stops before time integration begins.

## Diagnostic Checklist
1. Use inspect_openfoam_dict to read system/fvSchemes, focusing on the laplacianSchemes block.
2. Confirm the absence of the entry laplacian(DT,T).
3. Verify that the field T is a passive scalar and that the diffusivity DT is defined in constant/transportProperties.
4. Ensure the solver is scalarTransportFoam.

## Relevant Files
- system/fvSchemes: laplacianSchemes block
- constant/transportProperties: DT entry
- 0/T: scalar field

## Allowed Modification Scope
Only the laplacianSchemes block in system/fvSchemes. Add the missing entry laplacian(DT,T) with the value "Gauss linear corrected;".

## Forbidden Actions
- Do not edit other scheme blocks or the default scheme.
- Do not modify transportProperties or field files.
- Do not replace the entire laplacianSchemes block unless the existing block is empty or contains only "default none;".

## MCP Tool Guidance
- Use inspect_openfoam_dict to read the current laplacianSchemes block.
- If the entry is missing, construct a new block body that preserves existing entries and appends "laplacian(DT,T)  Gauss linear corrected;".
- Use patch_dictionary_block with block_name "laplacianSchemes" and the new block body.
- Alternatively, if the MCP tool patch_dictionary_entry supports nested keys, use it to add the entry directly.
- Always run validate_case_static after the modification.

## Repair/Setup Plan Requirements
1. Diagnose the exact missing entry from the log.
2. Inspect the current laplacianSchemes block.
3. If the block contains only "default none;" or is empty, you may safely replace it with:
   default         none;
   laplacian(T)    Gauss linear corrected;
   laplacian(DT,T) Gauss linear corrected;
4. If other entries exist, preserve them and add only the missing laplacian(DT,T) entry.
5. Validate the case.

## Validation Requirements
- validate_case_static must pass with no findings.
- Run scalarTransportFoam; the log must not contain the original missing-entry error.
- The solver should proceed to time stepping.

## Evidence And Limits
- Proven on scalarTransportFoam/pitzDaily with passive scalar T and constant diffusivity DT.
- The entry name "laplacian(DT,T)" is derived from the equation; for other scalar fields (e.g., S) the entry would be "laplacian(DT,S)".
- This skill is specific to the laplacian scheme; similar missing entries for divSchemes or gradSchemes are not covered.
- The recommended scheme "Gauss linear corrected" is a standard second-order interpolation with non-orthogonal correction; it is safe for most meshes.
