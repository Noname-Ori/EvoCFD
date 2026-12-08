# EvoCFD

EvoCFD is a command-line system for setting up, verifying, and repairing OpenFOAM cases. It packages the rc2 CLI runtime, the verification rules, 39 active skills, 25 base guidelines, and an author-created cavity case. The current runtime version is `0.1.0rc2+minimal.5`.

To use the system with your own LLM service, follow the [complete LLM workflow guide](docs/LLM_WORKFLOW.md). It covers installation, your API key, a bundled input mesh, model-assisted setup and repair, both skill registries, OpenFOAM execution, postprocessing, and inspecting the result. Convergence, physical-reference feedback, vision-model configuration, and skill evolution are also described.

Install the current source below, or download the current wheel from the [runtime and manuscript evidence release](https://github.com/Noname-Ori/EvoCFD/releases/tag/review-20261204-public). The release also provides the historical runtime and evidence archives used for manuscript review.

## Install and run the example

With Python 3.11 or later, run the following commands in a virtual environment from the repository root.

```bash
python -m pip install .
evocfd-project init --workspace ./workspace
evocfd-project doctor --workspace ./workspace
evocfd-project demo --workspace ./workspace
```

The default demo is an installation and integration check using the bundled, fixed 144-cell lid-driven-cavity reference. It checks that reference retrieval, case-file construction, static verification, deterministic skill execution, and trace recording work together with the installed reference and skill assets.

The default command makes no model calls and does not launch a solver, so it can be run before configuring model credentials or OpenFOAM. Use `evocfd-project demo --workspace ./workspace --solve` after configuring OpenCFD OpenFOAM v2406 to check the solver interface and run the same small case. Model-assisted requirement interpretation, planning, and iterative repair are exercised through the API-enabled example in [Run a case](docs/RUN_A_CASE.md#start-from-a-requirement-and-a-mesh), after the user configures their own model-service credentials. See the [installation and Windows/WSL guide](docs/QUICKSTART.md).

For a complete case or a new requirement and mesh, follow [Run a case](docs/RUN_A_CASE.md). It gives commands for a key-free example using the full workflow, an existing case, and model-assisted case construction. The `mcp` and `plots` extras enable MCP stdio and optional plotting.

## Case input samples

The [mesh acquisition guide](docs/MESH_ACQUISITION.md) links to the fixed upstream ChatCFD dataset for the 40 tutorial benchmark inputs. The release provides `evocfd-meshes-tmr.zip` for the 33 TMR benchmark samples and `evocfd-meshes-postprocessing.zip` for the three postprocessing samples. Each sample stores `input.txt` beside `constant/polyMesh/`. The guide and `mesh/get_mesh.py` support acquiring and verifying each complete sample.

## Verification, skills, and manuscript evidence

The [verification and skills guide](docs/VERIFICATION_AND_SKILLS.md) shows how to run a static check, read its findings, and trace a known skill from a run to its definition and tool constraints. The original skill entry hashes and source identifiers are in [skill_provenance.json](docs/skill_provenance.json).

The manuscript evidence includes 73 benchmark cases, run-level indexes, redacted execution records, and offline reproduction of the main statistical results. Download it from the [runtime and manuscript evidence release](https://github.com/Noname-Ori/EvoCFD/releases/tag/review-20261204-public). Start at `evidence-core/REVIEWER_GUIDE.md` for worked examples that follow official runs through traces or stderr and solver logs. The dataset describes the historical configuration and skill coverage for each batch. The archived `0.1.0rc2+minimal.1` wheel remains available with these records; use the current wheel for the LLM workflow guide.

The source code is licensed under the [MIT License](LICENSE). Author-generated evidence data use [CC BY 4.0](DATA_LICENSE.md); third-party terms remain separate. See the [benchmark data guide](docs/MANUSCRIPT_RUN_SELECTION.md).
