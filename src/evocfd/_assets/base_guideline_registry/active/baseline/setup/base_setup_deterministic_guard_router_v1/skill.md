# Base Setup Deterministic Guard Router V1

## Intent

Route deterministic setup guard actions that are inserted by the setup planner before execution. This skill makes bounded structural setup repairs visible as a base deterministic skill rather than hidden no-skill code.

## Evidence And Limits

Use this router only when the setup planner inserts guard actions from current case files, reference-file presence, mesh boundary evidence, or static OpenFOAM dictionary contracts.

Allowed deterministic guard actions include mesh-first inspection, reference-backed missing file creation, file-content preflight validation, boundary-field reconciliation, perfectGas energy/temperature reconciliation, fvSolution solver-block normalization, and final static validation.

Do not use this router to choose a solver, turbulence model, thermophysical model, or new physical field. If the evidence is not deterministic, continue to retrieved setup guidance or LLM planning.

## Validation

Every mutating guard must be followed by `validate_case_static`. If the guard action fails or introduces a new fatal static finding, stop the deterministic route and return feedback to static repair or LLM setup revision.
