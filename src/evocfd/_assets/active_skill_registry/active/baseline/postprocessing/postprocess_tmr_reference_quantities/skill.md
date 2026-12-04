# Postprocess Tmr Reference Quantities

## Purpose
Plan and insert OpenFOAM post-processing from standardized postprocess_requests, with TMR-style validation quantity inference only as a fallback.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not invent geometry-specific sample stations, reference areas, reference lengths, or freestream normalization values.
- Do not copy non-tutorial TMR case configuration files as reference setup inputs.
- Do not remove existing user-defined functionObjects unless static/runtime evidence identifies them as defective.

## Validation Requirements
- Record the inferred target_ids and missing_inputs before modifying system/controlDict.
- Use upsert_openfoam_postprocessing for deterministic functionObject insertion.
- Run inspect_control_dict_functions after insertion when post-processing functionObjects are added.
- Run assess_openfoam_convergence after a full RANS run when physical convergence is required.
- Run collect_postprocessing_outputs after the solver or postProcess utility has generated output files.
- Run extract_openfoam_postprocessing_results before comparing against reference metrics.
- Run compare_postprocessing_results only when a reference_spec with explicit metrics and tolerances is available.
- Run render_postprocessing_report and render_postprocessing_visualization after extraction or comparison.
