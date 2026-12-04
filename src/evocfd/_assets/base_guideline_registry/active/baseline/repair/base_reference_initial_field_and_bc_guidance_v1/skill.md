# Base Reference Initial Field And BC Guidance V1

Use this guidance only after deterministic static repair tools have been tried and the case still fails by numerical instability, floating point exception, NaN, or exploding continuity error.

The safe pattern is reference-guided, not case-hardcoded. If the user request, dataset metadata, tutorial name, paper case, or mesh path identifies a trusted matching OpenFOAM reference case, compare the failing case against that reference before changing physical initial fields or boundary conditions.

Required match checks:

- Same solver family and intended physics model.
- Same mesh patch names, or an unambiguous patch-name mapping.
- Same relevant cellZones, faceZones, AMI/ACMI/cyclic regions, porous zones, and region names.
- Same thermophysical/turbulence model family.
- No user-provided physical value conflicts with the reference.

When these checks pass, it is acceptable to align the unstable case with the reference for entries that directly affect the failure:

- `0/*` or `0.orig/*` internal fields and boundary conditions for `U`, `p`, `p_rgh`, `T`, `e`, `h`, `k`, `epsilon`, `omega`, `nut`, `rho`, and related transport fields.
- `constant/fvOptions` blocks for porous sources and fixed-value constraints.
- `system/fvSolution` and `system/fvSchemes` solver/scheme/relaxation controls.
- `system/controlDict` only for solver-relevant runtime controls, not post-processing.

Do not convert these reference values into deterministic global tools. The deterministic layer may fix syntax, dimensions, field presence, patch consistency, and OpenFOAM version aliases. It must not guess physical initial values such as turbulence intensity, temperature, velocity, porous resistance, or outlet behavior unless the value is fixed by a local contract or trusted reference.

Validation:

1. Run static validation after any edit.
2. Run a smoke solver test.
3. If the same numerical failure remains, do not keep applying the same reference edit; inspect the new log and reclassify the issue.
