# Postprocess Wall Cf Cp Missing Or Constant 20260726

## Purpose
After solver success, repair wall Cp/Cf postprocess feedback when data is missing, zero, constant-like, or sampled from the wrong wall patch by checking functionObjects, patch selection, wallShearStress output, and explicit freestream intent before physical model edits.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not hardcode TMR case setup files as references.
- Do not change mesh files.
- Do not delete functionObjects that were inserted for requested postprocessing.
- Do not make broad physical setup edits from a constant-like curve until convergence and postprocess wiring are checked.
- Do not change turbulence/RANS model before confirming wall patch selection, wallShearStress output, normalization, and convergence.

## Validation Requirements
- Inspect controlDict functions and mesh wall patch names.
- Ensure upsert_openfoam_postprocessing is called with the requested wall_cp_cf patches.
- Check wallShearStress output at the latest time and compare again.
- If the flow is zero despite explicit freestream intent, repair 0/U inlet/internalField consistency and validate.
