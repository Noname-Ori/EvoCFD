## Purpose
After numerical instability is observed and tied to convective, turbulence, or phase transport schemes, use bounded, limited, or more dissipative schemes as a targeted smoke-test stabilization.

## Typical Symptoms
- field bounding warnings
- Courant-related instability
- turbulence fields diverge
- phase fraction transport is unstable
- nonorthogonal mesh stress

## Diagnostic Checklist
1. Confirm this is repair stage after a failed or stressed solver run.
2. Inspect system/fvSchemes.
3. Identify unstable field family from logs.
4. Check whether initial field magnitudes are protected by the requirement or case description.
5. Patch the relevant divSchemes or limited nonorthogonal schemes only.
6. Avoid broad unrelated changes.
7. Validate and rerun.

## Relevant Files
- system/fvSchemes

## Allowed Modification Scope
May patch specific fvSchemes sub-dictionaries for numerical stabilization. Should not change physical boundary values or mesh.

## Forbidden Actions
- Do not replace the entire fvSchemes file with generic defaults.
- Do not use high-order unbounded schemes to fix divergence.
- Do not change schemes unrelated to the observed unstable field family.
- Do not remove valid reference scheme entries while adding bounded alternatives.
- Do not repeat the same bounded-scheme action after it reports no_change or leaves the same signature unchanged.

## MCP Tool Guidance
- Use inspect_openfoam_dict first.
- Use set_limited_nonorthogonal_schemes when mesh or diagnostic evidence supports it.
- Use patch_dictionary_entry or block for specific scheme entries.

## Repair/Setup Plan Requirements
- Target the failing field family: velocity, turbulence, phase fraction, or energy.
- When initial values are stated in the requirement or case description, prefer this numerical-stabilization path over changing those physical magnitudes if the log evidence points to transport, bounding, Courant growth, or nonorthogonal stress.
- Keep changes reversible and documented.

## Validation Requirements
- Next run should reduce bounding or solver stress and not introduce missing scheme errors.

## Evidence And Limits
This skill is for numerical robustness during repair smoke testing after evidence appears. It should not be treated as setup advice or final high-accuracy discretization advice.
