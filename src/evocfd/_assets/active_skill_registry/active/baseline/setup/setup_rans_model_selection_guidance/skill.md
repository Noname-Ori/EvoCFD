# Setup Rans Model Selection Guidance

## Purpose
Choose the flow-model family before writing turbulenceProperties and initial fields: preserve explicit laminar/LES/DNS requirements, prefer kOmegaSST for external aerodynamic RANS flows, prefer kEpsilon only when internal/free-shear evidence supports it, and keep model-specific field contracts consistent.

## Diagnostic Checklist
- Inspect current case evidence before applying the skill.
- Confirm retrieval and policy conditions match the current context.

## Allowed Modification Scope
- Use only MCP tools allowed by mcp.yaml.

## Forbidden Actions
- Do not blindly inherit kEpsilon from an internal-flow reference for an external aero airfoil/wing case.
- Do not switch an explicitly laminar case to RAS just because a RANS-capable solver is used.
- Do not change farfield boundary conditions as part of model selection.
- Do not create epsilon fields for kOmegaSST unless another active model or solver entry requires them.

## Validation Requirements
- Record whether simulationType is laminar, RAS, LES, or DNS and cite the evidence from user text, reference, solver family, and patch roles.
- If RAS/kOmegaSST is selected, include 0/k, 0/omega, 0/nut, compressible 0/alphat, wallDist meshWave, div(phi,k), div(phi,omega), and fvSolution coverage.
- If RAS/kEpsilon is selected, include 0/k, 0/epsilon, 0/nut, compressible 0/alphat, div(phi,k), div(phi,epsilon), and fvSolution coverage.
- If laminar is selected, remove model-specific turbulence field requirements and do not leave fvSolution solver entries for k/epsilon/omega/nut.
- Run validate_case_static after the setup plan.
