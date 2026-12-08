# Postprocess Reference Normalization Bias 20260726

## Purpose
After solver success and convergence evidence, interpret high or low scalar/curve bias by checking normalization constants, freestream/reference condition consistency, and requested quantity mapping before changing physical models.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not hardcode benchmark-specific geometry or case files.
- Do not change mesh files.
- Do not skip convergence assessment before interpreting physical mismatch.
- Do not reinterpret solver tolerances, residual thresholds, or unrelated numbers as physical reference values.
- Do not change turbulence/RANS model solely because a curve is high or low before checking normalization and requested quantity mapping.

## Validation Requirements
- Check convergence_assessment first.
- Inspect reference_spec actual normalization and current field/boundary values.
- Patch only directly evidenced normalization or freestream consistency issues.
- Rerun postprocess comparison and render visualization.
