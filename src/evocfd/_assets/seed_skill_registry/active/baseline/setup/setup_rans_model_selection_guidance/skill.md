# Setup RANS Model Selection Guidance

## Purpose

When setting up a RANS case, decide the turbulence model family before writing `constant/turbulenceProperties` and the `0/*` turbulence fields. Do not simply inherit the selected reference case model if the reference physics differs from the target physics.

Invoke this skill whenever the target is explicitly RAS/RANS or likely RANS from the solver family, turbulenceProperties, user description, or reference provenance. The setup plan should make the model-family decision first, then write the model-specific field and numerics files.

## Model Selection Heuristics

- Prefer `kOmegaSST` for external aero airfoil/wing cases, separated boundary layers, adverse-pressure-gradient flows, and wall-bounded external flows where near-wall robustness matters.
- Prefer `kEpsilon` or variants for internal free-shear, duct, bend, mixer, and fully developed engineering internal flows when the reference and user description support that family.
- Prefer `SpalartAllmaras` only when the user, reference, or domain convention explicitly points to SA/one-equation attached aerodynamic validation.
- Prefer preserving a selected runnable reference model unless the case description, patch roles, setup skills, or runtime/static evidence specifically supports a different model family.
- Do not override explicit user requirements for laminar, LES, DNS, or a named RANS model.

## Required kOmegaSST Template Pieces

If choosing `kOmegaSST`, the case must include:

- `RASModel kOmegaSST`
- `0/k`, `0/omega`, `0/nut`, and for compressible cases `0/alphat`
- wall patches using `omegaWallFunction` for `omega`
- `system/fvSchemes` entry `wallDist { method meshWave; }`
- `div(phi,k)` and `div(phi,omega)`
- `system/fvSolution` solver coverage for `k` and `omega`

Use `apply_komega_sst_rans_template` when the existing case is already RAS and evidence supports kOmegaSST. Follow with `normalize_turbulence_transport_numerics` and `validate_case_static`.

## Temperature Guard

For compressible thermophysical startup, add `set_limit_temperature_startup_guard` when the case shows pressure/thermo undershoot risk or the selected OpenFOAM tutorial pattern includes `limitTemperature`. This bounds the thermo state without changing the user-specified initial or boundary values.

## Boundary Scope

RANS model selection does not authorize farfield boundary rewrites. Boundary templates require separate patch-role and mesh-quality evidence.
