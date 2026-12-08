# LLM-enabled EvoCFD workflow

This is the LLM-enabled entry point. It uses the same verification tools, both skill registries, the solver and postprocessing, together with model-assisted interpretation, setup, repair and post-solver decisions.

## Install and configure a model service

From a fresh clone, install Python 3.11 or later and OpenCFD OpenFOAM v2406 separately. Windows runs OpenFOAM through WSL. Install the CLI with plotting dependencies and initialize the included references and registries:

```sh
git clone https://github.com/Noname-Ori/EvoCFD.git
cd EvoCFD
python -m venv .venv
```

On Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install ".[plots]"
.\.venv\Scripts\evocfd-project.exe init --workspace workspace
Copy-Item .env.example workspace/.env
.\.venv\Scripts\Activate.ps1
cd workspace
```

On Linux, with OpenFOAM loaded in the shell:

```bash
.venv/bin/python -m pip install '.[plots]'
.venv/bin/evocfd-project init --workspace workspace
cp .env.example workspace/.env
source .venv/bin/activate
cd workspace
```

If PowerShell activation is unavailable, use `..\.venv\Scripts\evocfd.exe` and `..\.venv\Scripts\evocfd-project.exe` in place of the bare commands below.

Edit the local `workspace/.env` created by the copy command. For example, to use GLM through DashScope, provide your **own DashScope key**:

```dotenv
GLM_API_KEY=your_own_api_key
GLM_MODEL=glm-5.2
GLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
GLM_ENABLE_THINKING=false
```

Choose a model available to your account. The `glm` provider defaults to the DashScope-compatible URL; a Zhipu key requires changing the URL and model to that service's identifiers. Alternatives are `--agent-provider qwen` with `QWEN_API_KEY`, `QWEN_MODEL`, `QWEN_BASE_URL`, or `--agent-provider deepseek` with the corresponding `DEEPSEEK_*` variables. The template uses the DeepSeek official URL `https://api.deepseek.com`. Only the chosen provider needs credentials. Existing shell environment variables take precedence over `.env`. `init` itself does not create a credential file. Keep your local `.env` private; it is ignored by Git.

On Windows, also adjust `WSL_DISTRO` and `WSL_OPENFOAM_SOURCE` to your installation. Check both OpenFOAM and the API configuration before a full run:

```sh
evocfd-project doctor --workspace . --probe-openfoam
```

## Run a complete model-assisted case

Save the following as `requirement.txt` inside `workspace`. The bundled 144-cell cavity mesh makes this example runnable without acquiring external inputs. The flow is advanced toward a stable state; the post-solver controller can extend the run after assessing residuals.

```text
Transient incompressible laminar lid-driven cavity flow using icoFoam.
Use the supplied cavity mesh and complete reference. Kinematic viscosity is 0.01 m2/s.
Use movingWall velocity (1 0 0), no-slip fixedWalls, and empty frontAndBack patches.
Set startTime 0, endTime 20, deltaT 0.005, and writeInterval 100.
Post-processing: field_extrema for U and p during the run; residual_summary from the solver log.
No external physical-reference curves are specified.
```

First check model-backed interpretation. This makes a real API request:

```sh
evocfd parse-intent --requirement-file requirement.txt --use-agent --agent-provider glm
```

Then run the workflow. Use `--backend wsl` on Windows or `--backend native` on Linux in place of `auto` if selecting the backend explicitly:

```sh
evocfd run-workflow --requirement-file requirement.txt --mesh-path examples/references/incompressible/icoFoam/cavity/constant/polyMesh --solver icoFoam --case-name llm-cavity --output-root artifacts/cases --trace-id llm-cavity --use-agent --agent-provider glm --skill-registry-root artifacts/skill_registry --base-guideline-registry-root artifacts/base_guideline_registry --max-repair-attempts 5 --agent-timeout-seconds 90 --timeout-seconds 120 --backend auto
```

This enables model calls, both registries and postprocessing. Model calls use your account's quota. Repair is triggered by execution or quality feedback; a case that succeeds immediately does not need a repair. Change `--case-name` and `--trace-id` for later tasks to retain previous results.

Check the JSON output's top-level `status`, `static_validation.status` and `final_execution.status`; a successful completed run reports `success`. Inspect:

- `case_path`: generated case, time directories and `logs/`.
- `artifacts/traces/llm-cavity.json`: actions, checks, skills, solver attempts, and `workflow_events`. Its `llm_call` events identify calls by `agent`, including `intent_parser`, `setup_agent`, and, when triggered, `repair_agent` and `postprocess_decision_agent`.
- The case's `postprocess_results.json`, `postprocess_comparison.json`, and `postprocess_report.md`: extracted outputs, requested checks and the report.

## Use other meshes and the remaining system capabilities

For another application, index a suitable reference corpus with `evocfd-project index --workspace . --tutorials /path/to/authorized/tutorials`. Replace the requirement, solver and mesh path. An OpenFOAM mesh directory must contain `boundary`, `faces`, `neighbour`, `owner` and `points`. State the physical model, parameters, patch names and boundary conditions, run controls, and observables explicitly.

For numerical stopping control, add `--run-to-convergence` and set `--convergence-end-time`, `--convergence-write-interval`, and `--max-solver-continuations` to the task's budget. For physical-reference feedback, include reference-file absolute paths, column meanings, sampling positions, normalization parameters and tolerances in the requirement. Inspect the parsed `postprocess_requests` and `postprocess_references` before running. See the archive's `THIRD_PARTY.md` for obtaining external paper inputs.

To enable the residual-image gate, configure your own vision-capable service using `RESIDUAL_VLM_API_KEY`, and explicitly pass `--enable-residual-vlm-gate`, `--residual-vlm-model`, and `--residual-vlm-base-url`. This uses a separate vision-model configuration.

For offline skill evolution from your own completed trace, run:

```sh
evocfd evolve-skills --trace-id llm-cavity --case-path artifacts/cases/llm-cavity --registry-root artifacts/skill_registry --use-agent --agent-provider glm --no-auto-promote
```

This calls the model to propose and assess candidates, retaining them for review. Alternatively, `run-workflow --evolve-successful-skills` enables follow-on evolution for successful tasks. Preserve fixed registry versions separately for controlled experiments. Install the `mcp` extra and configure `evocfd-mcp` as a stdio server with `EVOCFD_WORKSPACE` set if accessing tools from an external MCP client; the CLI already uses the tool dispatcher internally.

