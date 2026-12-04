# Verification and skills

## Run a static check

After `evocfd-project init`, change into `workspace/` and use Python from the installed EvoCFD environment. This checks the bundled complete reference in place. For your own case, substitute its directory.

```sh
python -c "import sys; from evocfd.mcp_server import MCPDispatcher; result = MCPDispatcher().dispatch('validate_case_static', {'case_path': sys.argv[1]}); print(result.model_dump_json(indent=2))" examples/references/incompressible/icoFoam/cavity
```

The bundled case reports `status: success`. Inspect `artifacts.findings` for the full list. A finding gives `type`, `severity`, `message`, `file`, and, when available, `location` and `evidence`. A fatal finding produces `status: failed` and appears in `diagnostics`. For example, on a copy of the cavity, temporarily renaming `system/fvSolution` causes a fatal `missing_file` finding for that path. The solver and physical-acceptance criteria are assessed separately.

| Concern | Implementation |
| --- | --- |
| Case structure, boundary coverage, dimensions and solver dictionaries | [`mcp_server/tools/validation.py`](../src/evocfd/mcp_server/tools/validation.py), entry points `validate_case_static`, `validate_case_modification_legality` and `validate_openfoam_file_content` |
| What the system may safely fill in for OpenFOAM v2406 | [Packaged fill-scope table](../src/evocfd/_assets/configs/openfoam_v2406_fill_scope.yaml), [schema checks](../src/evocfd/openfoam_schema/fill_scope.py) and [tool entry point](../src/evocfd/mcp_server/tools/fill_scope.py) |
| How disabled verification and eligible repairs are handled | [MCP dispatcher](../src/evocfd/mcp_server/dispatcher.py) and [repair agent](../src/evocfd/agents/repair_agent.py) |

Search the tool source for a `type` value to locate the condition that emitted the finding. The offline cavity demo calls static verification through the ordinary workflow.

## Read a skill

From `workspace/`, list the two registries used by the baseline.

```sh
evocfd list-skills --registry-root artifacts/skill_registry
evocfd list-skills --registry-root artifacts/base_guideline_registry
```

The source assets are under `src/evocfd/_assets/active_skill_registry/active/baseline/` and `src/evocfd/_assets/base_guideline_registry/active/baseline/`, each grouped by skill type. For example, the [temperature boundary setup skill](../src/evocfd/_assets/active_skill_registry/active/baseline/setup/setup_setup_apply_laplacianfoam_temperature_boundary_c_a63b7d/skill.md) documents which changes are permitted to `0/T` and which inputs must be supplied. Its sibling files serve different purposes.

| File | How to read it |
| --- | --- |
| `skill.md`, `skill.json` | Human-readable purpose, symptoms, workflow and limits, plus the machine-readable skill record |
| `mcp.yaml`, `policy.yaml` | Allowed tools and file-mutation constraints |
| `validation.yaml` | The checks and evidence expected after applying the skill |
| `metadata.yaml`, `score.yaml`, `review.yaml`, `history.jsonl` | Origin, score, review, and retained runtime feedback records |

In a historical workflow trace, use `skill_events` to look up a `skill_id`. A retrieval records a candidate. Use adoption and other subsequent events together with `actions` and `results` to understand what the workflow actually did. The original identifiers and hashes are in [skill_provenance.json](skill_provenance.json).

## Historical scope

The assets also include the seed registry for the `seed-skills` command. The normal workspace loads the active and base registries as the baseline. Some skill development evidence identified in the provenance file predates the run sets archived with the paper.

The baseline audit classifies 39 skills as seeded or manually curated and 25 as trajectory-evolved. Of the 25, 22 originated from cases also present in the 73-case repeated regression. The three-backbone experiment is a repeated-case regression and ablation. The audited historical registry inventory included two demo skills outside the 64-item baseline. The earlier GLM command-selected baseline gives a time-aware reconstructed 56-ID inventory. The historical audit found zero retrieval, adoption, invocation, rejection or runtime-feedback events from the eight additions in the 219 formal Qwen traces it examined.

The current code is a later forward-use package. The companion evidence core contains `versions/verification_source_comparison.csv` for six rule-related files across the available frozen Qwen batches, and the source and condition records behind the historical comparison. A blank historical hash means an eligible frozen copy was unavailable for that batch. The source hashes establish file identity only where they agree. They do not establish byte identity of the entire software, environment or provider endpoint.
