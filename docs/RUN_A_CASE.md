# Run a case with EvoCFD

Install the CLI and initialize `workspace` using the [repository README](../README.md). For solver runs, configure OpenCFD OpenFOAM v2406 as described in the [Windows/WSL guide](QUICKSTART_ZH.md). The commands below assume the installed CLI is on `PATH`. Run them from inside the initialized `workspace/` so they can find its reference index, skill registries, and `.env`. Use `--backend wsl` on Windows with WSL, or `--backend native` in a Linux shell with OpenFOAM loaded.

## Run the full workflow on the bundled reference

This example uses the complete 144-cell cavity reference, including the mesh and fields. It exercises `run-workflow` with both registries and a real OpenFOAM solver. `--no-agent` keeps the setup and repair logic offline. Replace the case name and trace ID for subsequent runs in the same workspace.

```sh
evocfd run-workflow --requirement "Transient incompressible laminar lid-driven cavity flow using icoFoam. Kinematic viscosity 0.01 m2/s, moving lid velocity (1 0 0), fixed no-slip walls." --solver icoFoam --case-name cavity-workflow --output-root artifacts/cases --trace-id cavity-workflow --skill-registry-root artifacts/skill_registry --base-guideline-registry-root artifacts/base_guideline_registry --no-agent --disable-postprocessing --backend auto
```

Read `status` and `final_execution` in the JSON output. The example reaches `t=0.1` on OpenFOAM v2406. `artifacts/traces/cavity-workflow.json` stores the workflow trace. The output's `case_path` points to the generated case, time directories and `logs/`.

## Run an existing OpenFOAM case

Copy your complete case to `workspace/my-case`. Keep its `0/`, `constant/`, and `system/` files and required mesh and includes together. Run the [static check](VERIFICATION_AND_SKILLS.md#run-a-static-check) first. The following command launches the solver named in `system/controlDict`. Use a writable copy because OpenFOAM writes new time directories and logs into the case.

```sh
evocfd execute-case --case-path my-case --backend auto --trace-id my-case-run
```

Look at the JSON `status` and `diagnostics`, and follow the log paths. Use `run-workflow` for case construction and repair from a requirement.

## Start from a requirement and a mesh

Put a requirement file such as `requirement.txt` in the workspace, and supply an OpenFOAM mesh directory containing `boundary`, `faces`, `neighbour`, `owner`, and `points`. State the solver, the physical model and parameters, patch names and boundary conditions, and run controls in the requirement. Keep a matchable reference case in your corpus. For applications beyond the built-in cavity, obtain or prepare a suitable reference corpus and index it from the workspace.

```sh
evocfd-project index --workspace . --tutorials /path/to/authorized/tutorials
```

Copy the release's `.env.example` to `workspace/.env` and set the selected provider's key and model name. The following is a template for a `simpleFoam` case with the GLM provider. Substitute your mesh directory, requirement, solver and provider before running it. The `--use-agent` path calls the configured external service and can incur cost.

```sh
evocfd run-workflow --requirement-file requirement.txt --mesh-path /path/to/constant/polyMesh --solver simpleFoam --case-name my-workflow --output-root artifacts/cases --trace-id my-workflow --use-agent --agent-provider glm --skill-registry-root artifacts/skill_registry --base-guideline-registry-root artifacts/base_guideline_registry --disable-postprocessing --backend auto
```

The output fields above also apply to a model-assisted run. Review the produced case and solver outcome before using its scientific results. The offline cavity tests exercise a complete reference case. A mesh-only case depends on available references, OpenFOAM and provider behavior.

## Work with a historical paper case

Start with `evidence-core/REVIEWER_GUIDE.md` in the companion archive. Use `cases.csv` to identify its cohort and input sources. Use `THIRD_PARTY.md` for mesh or reference downloads. The offline analysis reproduces the archived results and statistics. A fresh CFD run of a paper case depends on acquiring the corresponding source inputs and reproducing its solver, reference corpus and model settings. Some historical inputs or snapshots have incomplete byte-level provenance.
