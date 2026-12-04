# Postprocess Convergence Gate Extend Solver 20260726

## Purpose
After a successful solver run reaches postprocess feedback but reference comparison is unreliable because convergence is not established, prioritize residual and continuity evidence and continue the solve with bounded controlDict edits before physical setup edits.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not modify 0/* fields, turbulenceProperties, transportProperties, thermophysicalProperties, or RANS model solely from postprocess bias before convergence is established.
- Do not treat a short smoke run as physically converged evidence.
- Do not let smoke controls overwrite an endTime extension intended to continue convergence.

## Validation Requirements
- Run or inspect assess_openfoam_convergence output.
- If not converged, patch system/controlDict endTime/writeInterval to continue a bounded solve and validate statically.
- After rerun, compare residual status before interpreting physical reference mismatch.
