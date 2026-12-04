# Base Field Dimension Contract Macro V1

## Purpose
Repair a uniquely identified OpenFOAM field dimension mismatch, then reconcile every other field whose dimensions are fixed by an explicit field or solver-family contract.

## Typical Symptoms
- `Different dimensions for '(a + b)'`
- `Different dimensions for '(a = b)'`
- A solver log containing two seven-component dimension sets joined by `!=`

## Diagnostic Checklist
- Require a parsed `field_dimension_mismatch` with valid found and expected dimension sets.
- Require exactly one primary field whose current dimensions equal the found set and whose contract equals the expected set.
- Inspect all `0/*` fields after the primary match is established.
- Use solver and thermophysical context before assigning pressure-family contracts.

## Relevant Contracts
- `U`: `[0 1 -1 0 0 0 0]`
- `T`: `[0 0 0 1 0 0 0]`
- `k`: `[0 2 -2 0 0 0 0]`
- `epsilon`: `[0 2 -3 0 0 0 0]`
- `omega`: `[0 0 -1 0 0 0 0]`
- `nu`, `nut`: `[0 2 -1 0 0 0 0]`
- `mu`, `mut`: `[1 -1 -1 0 0 0 0]`
- `rho`: `[1 -3 0 0 0 0 0]`
- `h`, `e`: `[0 2 -2 0 0 0 0]`
- `alpha`, `alpha.*`: dimensionless
- Compressible `alphat`: `[1 -1 -1 0 0 0 0]`
- Incompressible Jayatilleke `alphat`: `[0 2 -1 0 0 0 0]`
- Compressible `p`, `p_rgh`: `[1 -1 -2 0 0 0 0]`
- Known incompressible pressure solvers use `p`, `p_rgh`: `[0 2 -2 0 0 0 0]`

## Allowed Modification Scope
- Change only primitive `dimensions` entries in `0/*` files.
- Reconcile multiple violations only after one logged mismatch has a unique primary match.
- Record the contract source for every changed field.

## Forbidden Actions
- Do not infer `phi` or unknown custom-field dimensions.
- Do not infer pressure dimensions when solver and thermophysical context are inconclusive.
- Do not change `internalField`, `boundaryField`, solver selection, or thermophysical models.

## MCP Tool Guidance
1. Call `reconcile_field_dimensions` with the parsed found and expected dimension sets.
2. Set `repair_case_contract_violations=true` for this base macro.
3. Call `validate_case_static` after all dimension-only changes.

## Validation Requirements
- Static validation must succeed.
- Every changed entry must match a deterministic contract.
- The next solver run must remove or advance beyond the original dimension mismatch.
- A later unrelated failure counts as progress, not solver success.

## Evidence And Limits
The tool skips when the primary mismatch is absent or ambiguous. Case-level reconciliation is intentionally bounded to fields with explicit contracts and does not turn arbitrary log dimensions into guesses.
