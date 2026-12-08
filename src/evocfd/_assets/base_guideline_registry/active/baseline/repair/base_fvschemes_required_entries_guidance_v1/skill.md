## Purpose
When fvSchemes is missing entries, use the selected solver family and current field set to patch the required schemes conservatively while preserving valid existing schemes and macro aliases.

## Typical Symptoms
- Unknown discretisation scheme
- entry not found in divSchemes or laplacianSchemes
- solver exposes one missing scheme after another
- validate_case_static reports `fvschemes_missing_turbulence_transport_div_scheme`

## Diagnostic Checklist
1. Inspect system/fvSchemes.
2. Identify the exact missing scheme from log or validation.
3. Check current fields and solver family.
4. Preserve existing valid entries such as viscous stress schemes, turbulence aliases, and macro definitions.
5. Patch the smallest required scheme sub-dictionary.
6. Use bounded or limited schemes only after runtime numerical evidence supports it.

## Relevant Files
- system/fvSchemes
- 0/*

## Allowed Modification Scope
May patch system/fvSchemes entries. Should not change fields, mesh, or physics constants.

## Forbidden Actions
- Do not broadly rewrite fvSchemes without evidence.
- Do not choose high-order schemes for a diverging case unless reference evidence supports them.
- Do not patch unrelated sub-dictionaries.
- Do not remove entries like div((nuEff*dev2(T(grad(U))))) or $turbulence aliases when they parse and match the solver family.

## MCP Tool Guidance
- Use inspect_openfoam_dict on system/fvSchemes.
- If validate_case_static reports `fvschemes_missing_turbulence_transport_div_scheme`, call `normalize_turbulence_transport_numerics`; this only adds missing div(phi,k/epsilon/omega/nuTilda) entries for fields required by the explicit RAS/LES model and already present in 0/.
- Use patch_dictionary_entry or patch_dictionary_block for the missing sub-dictionary.
- Use set_limited_nonorthogonal_schemes only when numerical or mesh evidence supports it.

## Repair/Setup Plan Requirements
- Patch related missing entries together when the solver family clearly requires them.
- Prefer conservative stable schemes for smoke tests only after a missing scheme or numerical instability is observed.
- During setup, preserve reference schemes unless they conflict with the selected solver.

## Validation Requirements
- validate_case_static should not report missing fvSchemes entries.

## Evidence And Limits
This skill does not prescribe one universal discretization. It constrains the repair method and requires solver-family, runtime, validation, or reference evidence for exact entries.
