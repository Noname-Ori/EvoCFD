# Case input samples

Each sample pairs a text requirement with an OpenFOAM mesh. Run helper commands from the repository root or the extracted `evidence-core/` directory with Python 3.11 or later.

## ChatCFD-Bench-40

Use the [authors' original dataset](https://huggingface.co/datasets/ConMoo/ChatCFD_dataset/tree/71641e2c324cf291e04fee4f558d72117d0bc5f6) at revision `71641e2c324cf291e04fee4f558d72117d0bc5f6`. It provides both parts:

- `OF_case_description/<case_id>.txt`: text requirement.
- `OF_case_grids/<case_id>/constant/polyMesh/`: mesh.

The helper downloads both directly from that dataset:

```sh
python mesh/get_mesh.py --all-chatcfd --output samples
```

## TMR benchmark samples

Download [evocfd-meshes-tmr.zip](https://github.com/Noname-Ori/EvoCFD/releases/download/review-20261204-public/evocfd-meshes-tmr.zip). Each of the 33 sample directories contains:

```text
tmr-meshes/benchmark/<case_id>/
  input.txt
  constant/polyMesh/
```

To extract and verify all 33 samples:

```sh
python mesh/get_mesh.py --all-tmr --tmr-archive evocfd-meshes-tmr.zip --output samples
```

## Postprocessing samples

Download [evocfd-meshes-postprocessing.zip](https://github.com/Noname-Ori/EvoCFD/releases/download/review-20261204-public/evocfd-meshes-postprocessing.zip) for the three postprocessing case studies:

| Case | Text requirement | Mesh directory |
| --- | --- | --- |
| 2DZP | `postprocessing-meshes/2DZP/input.txt` | `postprocessing-meshes/2DZP/constant/polyMesh/` |
| BFSTMR | `postprocessing-meshes/BFSTMR/input.txt` | `postprocessing-meshes/BFSTMR/constant/polyMesh/` |
| 3D bump | `postprocessing-meshes/3D_bump/input.txt` | `postprocessing-meshes/3D_bump/constant/polyMesh/` |

To extract and verify all three:

```sh
python mesh/get_mesh.py --all-postprocessing --postprocessing-archive evocfd-meshes-postprocessing.zip --output samples
```

The helper places each sample under `samples/<identifier>/`, with `input.txt` beside `constant/polyMesh/`. The [case index](https://github.com/Noname-Ori/EvoCFD/blob/review-20261204-public/mesh/case_index.csv) lists their locations.

## Use and verify a sample

Pass `input.txt` as `--requirement-file` and the adjacent `constant/polyMesh/` directory as `--mesh-path` in the [LLM workflow](https://github.com/Noname-Ori/EvoCFD/blob/review-20261204-public/docs/LLM_WORKFLOW.md). For example, verify an extracted postprocessing sample with:

```sh
python mesh/get_mesh.py --verify --case physical/BFSTMR --output samples
```

The [manifest](https://github.com/Noname-Ori/EvoCFD/blob/review-20261204-public/mesh/manifest.json) gives checksums for both the description and mesh files. Each archive also includes a sample index, file checksums and source attribution.

TMR benchmark descriptions are copied from the corresponding archived benchmark input records. Postprocessing descriptions are copied from the recorded case-study requirements. Reference-conditioned descriptions name external TMR curves; obtain them using `evidence-core/THIRD_PARTY.md` and set their local paths when running.
