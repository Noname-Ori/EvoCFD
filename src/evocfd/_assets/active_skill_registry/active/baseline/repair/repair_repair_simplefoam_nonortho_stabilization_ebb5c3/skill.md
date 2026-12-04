## Purpose

This skill stabilizes a simpleFoam simulation that crashes with a floating point exception and exponentially growing continuity errors because of severe mesh non-orthogonality. The default fully corrected laplacian and snGrad schemes, combined with nNonOrthogonalCorrectors=0, cannot maintain a well-conditioned pressure equation on such a mesh.

## Typical Symptoms

- Solver log contains "floating point exception" and a stack trace showing DICPreconditioner::calcReciprocalD in the GAMG pressure solve.
- Continuity errors rise from O(1) to O(1e27) within a few time steps.
- Ux, Uz, and p iterations hit high counts (1000) or residuals explode (1e6-1e7).
- checkMesh reports many severely non-orthogonal faces (>70 deg) and the current fvSolution has nNonOrthogonalCorrectors=0.

## Diagnostic Checklist

1. Run checkMesh and verify that the maximum non-orthogonality exceeds 70 degrees and that there are many severely non-orthogonal faces.
2. Inspect system/fvSolution and confirm that SIMPLE/nNonOrthogonalCorrectors is 0.
3. Examine the solver log for floating_point_exception, continuity_error_explosion, and the solver name (simpleFoam).
4. Ensure that the case is structurally valid (static validation passes) and that no other obvious file inconsistencies (e.g., missing fields) are present.

## Relevant Files

- system/fvSolution: SIMPLE/nNonOrthogonalCorrectors, relaxationFactors/fields/p, relaxationFactors/equations.
- system/fvSchemes: laplacianSchemes/default, snGradSchemes/default.
- constant/polyMesh: mesh quality (from checkMesh).

## Allowed Modification Scope

Only the following dictionary entries may be changed:
- system/fvSolution: SIMPLE/nNonOrthogonalCorrectors, relaxationFactors/fields/p, relaxationFactors/equations.
- system/fvSchemes: laplacianSchemes/default, snGradSchemes/default.

No other files or entries may be modified.

## Forbidden Actions

- Do not change the turbulence model or physical constants.
- Do not alter boundary conditions.
- Do not reduce the time step below 0.1 without separate evidence.
- Do not modify mesh files.

## MCP Tool Guidance

Use the following MCP tools in the exact order shown:
1. set_simple_numerical_stabilization with p_relaxation=0.05, equation_relaxation=0.2, n_non_orthogonal_correctors=4.
2. set_limited_nonorthogonal_schemes with limiter=0.333, upwind_velocity=false.
3. validate_case_static.

These values are based on a successful repair for a case with max non-orthogonality 86.8 deg and 1317 faces >70 deg. They are conservative and should be safe for most severe non-orthogonality cases.

## Repair/Setup Plan Requirements

- The plan must be executed only after checkMesh confirms severe non-orthogonality and the solver log shows the specific instability pattern.
- The macro tool plan applies the three steps above without further human input.

## Validation Requirements

- After the repair, run validate_case_static to catch any new structural issues.
- Optionally, run simpleFoam for a few time steps to confirm that continuity errors remain bounded and no floating point exception occurs.

## Evidence And Limits

- Evidence: The repair was demonstrated on a 2D airfoil case (simpleFoam, kOmegaSST) with 215k cells, max non-orthogonality 86.8 deg, 1317 faces >70 deg, nNonOrthogonalCorrectors=0, using the exact parameter values above. The solver completed successfully after the repair.
- Limits: The skill is not guaranteed for meshes with extreme skewness or cells of very poor quality. If the solver still fails, further investigation into mesh quality or boundary conditions is needed.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_simplefoam_nonortho_stabilization_v2_31b9a9-4e933e9c`

## Purpose

Stabilize simpleFoam runs that fail with floating point exceptions and continuity error explosion due to severe mesh non-orthogonality, by applying bounded numerical relaxation and limited non-orthogonal correction schemes.

## Typical Symptoms

- Solver log shows floating point exception (sigFpe) in DICPreconditioner during GAMG coarse level solve.
- Continuity errors rapidly increase from moderate values to extremely large values (e.g., 1e+27).
- Pressure solver iterations spike or become unstable.
- checkMesh reports a number of severely non-orthogonal faces (>70 degrees) and max non-orthogonality > 70 degrees.

## Diagnostic Checklist

1. Examine solver log for FPE and continuity error explosion.
2. Run checkMesh to confirm severe non-orthogonality.
3. Inspect system/fvSolution: SIMPLE nNonOrthogonalCorrectors (should be 0 or low), relaxation factors (p often > 0.1, equations > 0.5).
4. Inspect system/fvSchemes: laplacianSchemes default and snGradSchemes default are "corrected" without limiting.

## Relevant Files

- system/fvSolution
- system/fvSchemes
- checkMesh output

## Allowed Modification Scope

Only modify numerical relaxation and non-orthogonal correction parameters in fvSolution and scheme limiting in fvSchemes using the bounded MCP tools. Do not change physical boundary conditions, turbulence model constants, or mesh.

## Forbidden Actions

- Do not alter mesh.
- Do not change solver type from GAMG for pressure.
- Do not modify relaxation factors arbitrarily without evidence.
- Do not change divSchemes unless necessary.
- Do not change turbulence model.

## MCP Tool Guidance

- Use set_simple_numerical_stabilization to set p_relaxation=0.05, equation_relaxation=0.2, n_non_orthogonal_correctors=4.
- Use set_limited_nonorthogonal_schemes to apply limiter 0.333 and keep upwind_velocity false.
- Always run validate_case_static before and after to catch unrelated issues.

## Repair/Setup Plan Requirements

1. Confirm checkMesh shows severe non-orthogonality.
2. Apply the two bounded tool calls as shown in the tool plan.
3. Validate case static structure.
4. Run simpleFoam and monitor solver log for stability.

## Validation Requirements

After repair, the solver should run without FPE, continuity errors should not explode, and the solution should converge. Check for absence of sigFpe and that continuity error does not grow beyond initial values.

## Evidence And Limits

This skill is based on a successful repair of an airfoil near-wake 2D RANS case with hexahedral mesh, max non-orthogonality 86.8 deg, 1317 severely non-orthogonal faces. The repair used specific relaxation values (p=0.05, eq=0.2, nNonOrthogonalCorrectors=4) and limited schemes with limiter=0.333. It is suitable for incompressible steady SIMPLE solvers (simpleFoam) with similar mesh non-orthogonality. It may not be sufficient for meshes with extreme skewness or other issues; additional validation required.

## Merged Candidate Evidence

Source proposal: `proposal-repair_repair_simplefoam_nonortho_fpe_stabilization_6ebf5e-b7f37dc9`

## Purpose

Resolve simpleFoam failures caused by floating point exception (FPE) and continuity error explosion on meshes with severe non-orthogonality. The repair applies conservative, bounded numerical stabilization without altering physical models or boundary conditions.

## Typical Symptoms

- Solver log contains "floating point exception" and/or "Foam::sigFpe::sigHandler"
- Continuity errors grow explosively (e.g., sum local from 1e3 to 1e27 within a few time steps)
- Pressure linear solver takes excessive iterations then fails
- checkMesh reports severe non-orthogonality: max > 80 degrees, many faces > 70 degrees
- fvSolution shows nNonOrthogonalCorrectors = 0 or 1

## Diagnostic Checklist

1. Run checkMesh and record max non-orthogonality and number of severely non-orthogonal faces.
2. Inspect the solver log for FPE and continuity error explosion.
3. Verify that the solver is simpleFoam and the turbulence model is kOmegaSST (or similar RAS).
4. Check system/fvSolution for nNonOrthogonalCorrectors and relaxation factors.
5. Ensure the case is structurally valid (static validation passes).

## Relevant Files

- system/fvSolution (SIMPLE sub-dictionary)
- system/fvSchemes (laplacianSchemes, snGradSchemes)
- constant/polyMesh (checkMesh output)
- Solver log (simpleFoam output)

## Allowed Modification Scope

Only the following entries may be changed by this skill:
- nNonOrthogonalCorrectors in fvSolution/SIMPLE
- relaxationFactors/fields/p and relaxationFactors/equations/"(U|k|omega)" in fvSolution
- laplacianSchemes/default and snGradSchemes/default in fvSchemes

## Forbidden Actions

- Do not alter turbulence model (e.g., kOmegaSST) or transport properties
- Do not change divSchemes (e.g., div(phi,U) or turbulence) to unbounded schemes
- Do not modify mesh files or boundary condition definitions
- Do not reduce relaxation factors below the tested values (p=0.1, equations=0.5)

## MCP Tool Guidance

- Use `validate_case_static` before and after to capture the case state.
- Use `set_simple_numerical_stabilization` to apply bounded SIMPLE controls: nNonOrthogonalCorrectors=2, p relaxation=0.1, equations relaxation=0.5.
- Use `set_limited_nonorthogonal_schemes` to apply limited correction schemes: laplacian/snGrad default limited 0.333 (no upwind velocity change).
- These tools are safe and preserve the original file backups.

## Repair/Setup Plan Requirements

1. Execute validate_case_static to record initial state.
2. Execute set_simple_numerical_stabilization.
3. Execute set_limited_nonorthogonal_schemes.
4. Execute validate_case_static to confirm changes.
5. Run simpleFoam and verify the solver completes without FPE.

## Validation Requirements

- Solver must complete without floating point exception.
- Continuity errors must remain bounded (e.g., no exponential growth).
- No new structural warnings or errors introduced.
- The modified fvSolution and fvSchemes entries must match the applied values.

## Evidence And Limits

This skill is based on a successful repair of a 2D airfoil near-wake case (2DANW) with simpleFoam and kOmegaSST. The mesh had max non-orthogonality 86.8 degrees and 1317 faces >70 degrees. The initial fvSolution had nNonOrthogonalCorrectors=0, causing continuity error explosion from time 4 onward and FPE at time 8. After applying the bounded stabilizations, the solver completed successfully. The repair is safe to replay for any simpleFoam case with similar mesh non-orthogonality and the same error profile. It does not address boundary field inconsistencies or other case-specific setup issues.
