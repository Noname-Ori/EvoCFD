# EvoCFD

EvoCFD is a command-line system for setting up, verifying, and repairing OpenFOAM cases. This release packages the rc2 CLI runtime, the verification rules, 39 active skills, 25 base guidelines, and an author-created cavity case. The wheel version is `0.1.0rc2+minimal.1`.

## Install and run the example

With Python 3.11 or later, run the following commands in a virtual environment from the repository root.

```bash
python -m pip install .
evocfd-project init --workspace ./workspace
evocfd-project doctor --workspace ./workspace
evocfd-project demo --workspace ./workspace
```

The default demo exercises retrieval, case construction, static verification, and skill execution without an OpenFOAM installation or model credentials. Use `evocfd-project demo --workspace ./workspace --solve` to run the bundled 144-cell case after configuring OpenCFD OpenFOAM v2406. See the [installation and Windows/WSL guide](docs/QUICKSTART_ZH.md) and the [validation record](docs/VALIDATION.md).

For a complete case or a new requirement and mesh, follow [Run a case](docs/RUN_A_CASE.md). It gives commands for a key-free example using the full workflow, an existing case, and model-assisted case construction. The `mcp` and `plots` extras enable MCP stdio and optional plotting.

## Verification, skills, and manuscript evidence

The [verification and skills guide](docs/VERIFICATION_AND_SKILLS.md) shows how to run a static check, read its findings, and trace a known skill from a run to its definition and tool constraints. The original skill entry hashes and source identifiers are in [skill_provenance.json](docs/skill_provenance.json).

The manuscript evidence includes 73 benchmark cases, run-level indexes, redacted execution records, and offline reproduction of the main statistical results. Its separate record is [the paired release](https://github.com/Noname-Ori/EvoCFD/releases/tag/review-20261204-public). Start at `evidence-core/REVIEWER_GUIDE.md` for worked examples that follow official runs through traces or stderr and solver logs. The dataset describes the historical configuration and skill coverage for each batch. This runnable snapshot was assembled later from rc2.

The paired source release is identified by [the paired release](https://github.com/Noname-Ori/EvoCFD/releases/tag/review-20261204-public) in the archive metadata and the manuscript. The source and evidence are paired by the release tag.

The source code is licensed under the [MIT License](LICENSE). Author-generated evidence data use [CC BY 4.0](DATA_LICENSE.md); third-party terms remain separate. See the [manuscript run-selection audit](docs/MANUSCRIPT_RUN_SELECTION.md).
