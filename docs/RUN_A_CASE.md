# Run a case with EvoCFD

Install the CLI and initialize `workspace` using the [repository README](../README.md). For solver runs, configure OpenCFD OpenFOAM v2406 as described in the [Windows/WSL guide](QUICKSTART.md). The commands below assume the installed CLI is on `PATH`. Run them from inside the initialized `workspace/` so they can find its reference index, skill registries, and `.env`. Use `--backend wsl` on Windows with WSL, or `--backend native` in a Linux shell with OpenFOAM loaded.

## Run the full workflow on the bundled reference

This example uses the complete 144-cell cavity reference, including the mesh and fields. It exercises `run-workflow` with both registries and a real OpenFOAM solver. Its purpose is to check that the deterministic setup, verification, skill, solver, and trace-recording components work together on a known reference case before configuring a model service. Here, `--no-agent` selects the deterministic setup and repair path and makes no model calls. The API-enabled example under [Start from a requirement and a mesh](#start-from-a-requirement-and-a-mesh) exercises model-assisted requirement interpretation, planning, and iterative repair. Replace the case name and trace ID for subsequent runs in the same workspace.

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

Follow the [complete LLM-enabled workflow guide](LLM_WORKFLOW.md). It starts from a fresh installation and covers your own model-service credentials, the bundled input mesh, requirement interpretation, setup, both registries, OpenFOAM, postprocessing and result inspection. It also describes external meshes, numerical stopping controls, physical-reference feedback, the optional vision gate and skill evolution.

Use `run-workflow --use-agent` for model-assisted case construction and repair. The earlier `--no-agent` example checks the deterministic components. Both entry points use the same verification tools and initialized assets.

## Work with a historical paper case

Start with `evidence-core/REVIEWER_GUIDE.md` in the companion archive. Use `cases.csv` to identify its cohort and input sources. Use the [mesh acquisition guide](MESH_ACQUISITION.md) for benchmark and physical-study meshes, and `THIRD_PARTY.md` for external reference data. The offline analysis reproduces the archived results and statistics. A fresh CFD run of a paper case depends on acquiring the corresponding source inputs and reproducing its solver, reference corpus and model settings. Some historical inputs or snapshots have incomplete byte-level provenance.
