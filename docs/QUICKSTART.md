# EvoCFD quick start

The current runtime is `0.1.0rc2+minimal.5`. It includes the CLI, configuration template, a 144-cell lid-driven cavity case, 92 OpenFOAM tools, 39 active skills and 25 base guidelines. Use Python 3.11 or later. Dependencies such as Pydantic and PyYAML are normally installed from PyPI. The installation check can then run offline.

## Requirements

| Component | Configuration |
| --- | --- |
| Python | 3.11 or later; the bundled example has been run with Python 3.12.7. |
| Core dependencies | Pydantic 2.7 or later, below 3; PyYAML 6 or later, below 7. Installation resolves these from `pyproject.toml`. |
| OpenFOAM | OpenCFD OpenFOAM v2406 for solver runs. |
| Windows backend | Ubuntu in WSL with the OpenFOAM environment loaded through `WSL_OPENFOAM_SOURCE`. |
| Linux backend | A native shell with the OpenFOAM environment loaded. |
| Model service | Your own API key, a compatible API address and a model enabled for your account; see [the LLM workflow guide](LLM_WORKFLOW.md). |
| Optional dependencies | Install the `plots` extra for visualizations and the `mcp` extra for an external MCP stdio client. |

## Windows PowerShell

For a source installation, run the commands from the repository root. For a wheel installation, run them from the download directory and replace the final `.` in the installation command with `./evocfd-0.1.0rc2+minimal.5-py3-none-any.whl`. Also download `.env.example` from the source repository. `init` requires a new or empty workspace. For subsequent checks, start with `doctor` or `demo`.

A short checkout path, such as `C:\src\EvoCFD`, is recommended when building from source on Windows. A prebuilt wheel avoids the local build step.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\evocfd-project.exe init --workspace ./workspace
.\.venv\Scripts\evocfd-project.exe doctor --workspace ./workspace
.\.venv\Scripts\evocfd-project.exe demo --workspace ./workspace
```

## Linux

```bash
python -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/evocfd-project init --workspace ./workspace
.venv/bin/evocfd-project doctor --workspace ./workspace
.venv/bin/evocfd-project demo --workspace ./workspace
```

`demo` checks installation and component integration using the bundled, fixed 144-cell lid-driven cavity reference. It exercises deterministic requirement handling, reference retrieval, case-file construction, static verification, deterministic skill execution and trace recording. The default command makes no model calls and does not launch OpenFOAM, so it can check dependencies, reference assets, skills and tool connections before API credentials or a solver are configured. Add `--solve` after configuring OpenFOAM to check the solver interface on the same case.

For model-assisted interpretation, planning and iterative repair, use the [complete LLM workflow guide](LLM_WORKFLOW.md) with your own API credentials. A successful `demo` returns `status: success`; cases are written to `workspace/artifacts/cases/` and traces to `workspace/artifacts/traces/`.

If compatible Pydantic and PyYAML versions are already installed, `python -m venv --system-site-packages .venv` can reuse them. Use `--no-index` when installing the wheel to use locally available dependencies for an offline installation.

## Run OpenFOAM

Install OpenCFD OpenFOAM v2406 separately. On Linux, load its `etc/bashrc` before running:

```bash
.venv/bin/evocfd-project doctor --workspace ./workspace --probe-openfoam
.venv/bin/evocfd-project demo --workspace ./workspace --solve --backend native
```

On Windows, OpenFOAM runs through WSL. Copy `.env.example` to `workspace/.env` and adjust `WSL_DISTRO` and `WSL_OPENFOAM_SOURCE` for your installation.

```powershell
.\.venv\Scripts\evocfd-project.exe doctor --workspace ./workspace --probe-openfoam
.\.venv\Scripts\evocfd-project.exe demo --workspace ./workspace --solve --backend wsl
```

## Connect your own model and case

Start with the [complete LLM workflow guide](LLM_WORKFLOW.md): install the runtime, enter your own API key, provide a requirement, run the model-assisted workflow with the bundled mesh, and inspect solver, postprocessing and model-call records. [Run a case](RUN_A_CASE.md) also covers existing cases: use `execute-case` from the workspace to solve a complete OpenFOAM case. The [verification and skills guide](VERIFICATION_AND_SKILLS.md) explains static checks, rules and skill constraints.

Historical manuscript records are in the separate evidence archive. After extracting its core volume, start at `evidence-core/REVIEWER_GUIDE.md` for examples of individual run records. The optional `mcp` and `plots` extras support MCP stdio and plotting.

Source code uses the [MIT License](../LICENSE). Author-generated evidence data use [CC BY 4.0](../DATA_LICENSE.md); third-party terms remain separate.
