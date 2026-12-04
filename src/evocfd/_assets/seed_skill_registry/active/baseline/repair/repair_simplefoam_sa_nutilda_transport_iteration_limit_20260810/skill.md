# Repair Simplefoam Sa Nutilda Transport Iteration Limit 20260810

## Purpose
Repair simpleFoam SpalartAllmaras runs where a postprocess or setup repair activates nuTilda but the nuTilda transport equation repeatedly reaches the linear-solver iteration limit while the run is still progressing.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not change the turbulence model, mesh, viscosity, freestream speed, or reference normalization.
- Do not undo nonzero nuTilda freestream/internal-field seeding.
- Do not patch pressure solver blocks unless a separate pressure-runaway signature becomes primary.

## Validation Requirements
- validate_case_static must pass after solver-control edits.
- The next simpleFoam run should no longer show nuTilda reaching No Iterations 1000 repeatedly.
- If the next primary failure moves to pressure or continuity runaway, stop using this skill and reroute to the matching numerical repair.
