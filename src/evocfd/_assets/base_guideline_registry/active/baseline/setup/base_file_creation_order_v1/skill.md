## Purpose
When a case is incomplete, create files in an order that exposes dependencies early: system/controlDict, system/fvSchemes, system/fvSolution, constant dictionaries, then 0 fields, then boundary reconciliation and validation.

## Typical Symptoms
- missing file diagnostics
- new case setup
- static validation finds absent system, constant, or field files

## Diagnostic Checklist
1. Inspect existing files first.
2. If a file already exists and parses, patch only missing or wrong entries.
3. Write system/controlDict with the selected solver and short smoke settings only when missing or inconsistent.
4. Write fvSchemes and fvSolution for the solver family only when missing or clearly incomplete.
5. Write constant dictionaries required by physics.
6. Create 0 fields from solver requirements and mesh patches.
7. Reconcile boundary fields and validate.

## Relevant Files
- system/controlDict
- system/fvSchemes
- system/fvSolution
- constant/*
- 0/*

## Allowed Modification Scope
May create or patch case files, but only case-relative non-mesh files and only when required by setup evidence.

## Forbidden Actions
- Do not hand-write files under constant/polyMesh.
- Do not overwrite an existing valid file just to match a reference style.
- Do not invent physical values without reference or user evidence.
- Do not replace a valid fvSchemes/fvSolution block with generic defaults during setup.

## MCP Tool Guidance
- Use validate_openfoam_file_content before writing full generated files when available.
- Use create_field_file for missing fields when boundaryField can be constructed from mesh patches.
- Use reconcile_boundary_fields after field creation.

## Repair/Setup Plan Requirements
- Every write should be followed by validation or a later final validate_case_static.
- Prefer patch tools over whole-file writes when only one entry is missing.
- When a reference case exists, preserve its valid solver-family-specific entries unless they conflict with the current solver or mesh.

## Validation Requirements
- validate_case_static should pass before solver smoke test.

## Evidence And Limits
This skill describes setup order, not exact dictionary values. It must not be used to justify wholesale rewrites of valid existing files.
