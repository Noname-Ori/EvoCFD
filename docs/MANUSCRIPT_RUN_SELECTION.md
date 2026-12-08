# Benchmark data

The manuscript benchmark contains 73 cases: 40 cases from the ChatCFD benchmark and 33 TMR cases. Each backbone and system configuration has three runs per case, giving 219 runs per group. The three backbones and four configurations give 2,628 EvoCFD runs. The ChatCFD comparison contains 219 runs on the same cases and rounds.

The accompanying `evidence-core` archive contains these entry points:

| File | Contents |
| --- | --- |
| `cases.csv` | Case identifiers, solver names, input descriptions and third-party sources. |
| `internal_runs.csv` | The 2,628 EvoCFD runs, outcomes, token use, solver calls and paths to workflow records. |
| `chatcfd_selected_runs.csv` | The 219 ChatCFD runs used in the comparison. |
| `physical_runs.csv` | The 2DZP, 3D bump and backward-facing-step workflows and their adopted output times. |
| `benchmark_summary.json` | Group counts, successful runs, repetitions and physical-case output times. |

The reproduction script reads `internal_runs.csv` and `chatcfd_selected_runs.csv` to recompute the benchmark comparisons reported in the manuscript.

The adopted physical outputs are 2DZP at `t=29144`, the 3D bump at `t=49400`, and BFSTMR at `t=71000`. The archive distinguishes original records from checkpoint-replayed segments used in the reported history plots.

Start with `evidence-core/REVIEWER_GUIDE.md` for commands, individual-run examples and links between the tables and logs. `DATA_DICTIONARY.md` defines the fields, and `HISTORICAL_VERSIONS.md` describes the recorded model and registry configurations.

Mesh download locations, case directories and file checksums are given in [the mesh acquisition guide](MESH_ACQUISITION.md).
