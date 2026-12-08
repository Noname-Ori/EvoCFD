# Base Static Deterministic Repair Macro V1

## Purpose
Catch deterministic static-validation findings and call the validator-recommended MCP normalizer before broader guideline or LLM repair.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not invent physical values
- Do not change turbulence model selection
- Do not rewrite mesh geometry
- Do not remove post-processing functionObjects that are required by the user's post-processing objective

## Validation Requirements
- Record the static finding types that triggered the deterministic base repair
- Call only MCP tools justified by current validator evidence
- For missing sampled surface assets, inspect controlDict functions and remove only optional offending functionObjects
- For invalid controlDict word enum values, call patch_dictionary_entry only with the validator-provided exact patch
- For orphan inherited initial fields, call remove_orphan_initial_field_files only for validator-provided direct 0/ field paths
- For missing SIMPLE/PIMPLE/PISO pressure references, call ensure_pressure_reference_cell only when validate_case_static reports fvsolution_pressure_reference_missing
- For thermophysical energy repairs, call the MCP tool that computes the value from current thermophysicalProperties and fields
- Run validate_case_static after the deterministic tool sequence
