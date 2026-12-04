from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml

from evocfd.mcp_server.tools.common import read_text
from evocfd.mcp_server.tools.foam_dict import find_named_block, primitive_entry, strip_foam_comments
from evocfd.reference_scanner.tutorials import DIRECTORY_ALIASES, scan_tutorials

CORE_FILE_LABELS = {
    "system/controlDict": "controlDict",
    "system/fvSchemes": "fvSchemes",
    "system/fvSolution": "fvSolution",
    "constant/transportProperties": "transportProperties",
    "constant/turbulenceProperties": "turbulenceProperties",
    "constant/thermophysicalProperties": "thermophysicalProperties",
    "constant/dynamicMeshDict": "dynamicMeshDict",
    "constant/g": "g",
    "constant/fvOptions": "fvOptions",
}

FIELD_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
SKIP_SUFFIXES = {".gz", ".zip", ".bin", ".so", ".dll", ".exe", ".png", ".jpg", ".jpeg", ".pdf"}
MAX_OBSERVED_VALUE_LENGTH = 160


def build_index_scope(
    tutorials_root: str | Path,
    fill_scope_path: str | Path,
    *,
    max_values_per_entry: int = 40,
) -> dict[str, Any]:
    tutorials_root = Path(tutorials_root).resolve()
    fill_scope_path = Path(fill_scope_path).resolve()
    tutorial_inventory = scan_tutorials(tutorials_root)
    fill_scope = yaml.safe_load(fill_scope_path.read_text(encoding="utf-8"))

    file_stats: dict[str, Any] = {}
    case_stats: dict[str, Any] = {}
    observed_boundary_types: dict[str, Counter[str]] = defaultdict(Counter)

    for case in tutorial_inventory["cases"]:
        case_root = tutorials_root / case["case_path"]
        application = case.get("application") or "unknown"
        case_bucket = case_stats.setdefault(
            application,
            {
                "case_count": 0,
                "category_counts": Counter(),
                "file_presence": Counter(),
                "file_entry_presence": defaultdict(Counter),
                "file_block_presence": defaultdict(Counter),
                "initial_field_files": Counter(),
                "tags": Counter(),
            },
        )
        case_bucket["case_count"] += 1
        case_bucket["category_counts"][case.get("category") or "unknown"] += 1
        for tag in case.get("tags", []):
            case_bucket["tags"][tag] += 1

        for rel_path in _interesting_files(case_root):
            normalized = _normalize_relative_file(rel_path)
            case_bucket["file_presence"][normalized] += 1
            if normalized.startswith("0/"):
                case_bucket["initial_field_files"][normalized] += 1
            full_path = case_root / rel_path
            _update_case_type_entry_stats(case_bucket, full_path, normalized)
            _update_file_stats(file_stats, full_path, normalized, max_values_per_entry)
            if normalized.startswith("0/"):
                _update_boundary_type_stats(observed_boundary_types, full_path, normalized)

    payload = {
        "schema_id": "openfoam-v2406-index-scope-from-tutorials",
        "source": {
            "tutorials_root": str(tutorials_root),
            "fill_scope": str(fill_scope_path),
            "case_count": tutorial_inventory["case_count"],
        },
        "normalization_aliases": _normalization_aliases(),
        "file_index": _finalize_file_stats(file_stats, fill_scope, max_values_per_entry),
        "case_type_index": _finalize_case_stats(case_stats),
        "template_examples": _template_examples(),
        "policy": {
            "core_safe": "Values listed under allowed/core_safe can be filled automatically.",
            "observed_reference": "Observed values can be used when the selected reference case or skill provides evidence.",
            "outside_scope": "Values outside both safe scope and observed reference scope require official docs, validated skill evidence, or human approval.",
        },
    }
    payload["quality_report"] = _quality_report(payload)
    return payload


def write_index_scope(
    tutorials_root: str | Path,
    fill_scope_path: str | Path,
    output_path: str | Path,
) -> dict[str, Any]:
    payload = build_index_scope(tutorials_root, fill_scope_path)
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_jsonable(payload), indent=2, ensure_ascii=False), encoding="utf-8")
    return payload


def _interesting_files(case_root: Path) -> list[Path]:
    files: list[Path] = []
    for rel in CORE_FILE_LABELS:
        path = case_root / rel
        if path.is_file():
            files.append(Path(rel))
    for initial_dir in _initial_dirs(case_root):
        for file_path in sorted((case_root / initial_dir).iterdir()):
            if _is_text_candidate(file_path) and FIELD_NAME_PATTERN.match(file_path.name):
                files.append(file_path.relative_to(case_root))
    for path in sorted((case_root / "system").glob("*.Dict")) if (case_root / "system").is_dir() else []:
        if not _is_text_candidate(path):
            continue
        files.append(path.relative_to(case_root))
    return files


def _is_text_candidate(path: Path) -> bool:
    if not path.is_file():
        return False
    if path.suffix.lower() in SKIP_SUFFIXES:
        return False
    if any(part.startswith("processor") for part in path.parts):
        return False
    return True


def _initial_dirs(case_root: Path) -> list[str]:
    return sorted(
        item.name
        for item in case_root.iterdir()
        if item.is_dir() and (item.name == "0" or item.name.startswith("0."))
    )


def _normalize_relative_file(rel_path: Path) -> str:
    parts = list(rel_path.parts)
    if parts and parts[0] in DIRECTORY_ALIASES:
        parts[0] = DIRECTORY_ALIASES[parts[0]]
    if parts and parts[0].startswith("0."):
        parts[0] = "0"
    return Path(*parts).as_posix()


def _update_file_stats(
    file_stats: dict[str, Any],
    path: Path,
    normalized: str,
    max_values_per_entry: int,
) -> None:
    bucket = file_stats.setdefault(
        normalized,
        {
            "observed_count": 0,
            "top_level_entries": defaultdict(Counter),
            "top_level_blocks": Counter(),
            "nested_entries": defaultdict(Counter),
            "nested_blocks": Counter(),
            "foam_classes": Counter(),
        },
    )
    text = read_text(path)
    cleaned = strip_foam_comments(text)
    bucket["observed_count"] += 1
    foam_class = primitive_entry(cleaned, "class")
    if foam_class:
        bucket["foam_classes"][foam_class] += 1
    for key, value in _top_level_primitive_entries(cleaned).items():
        if _skip_entry_or_block_name(key):
            continue
        normalized_value = _normalize_observed_value(value)
        if normalized_value is None:
            continue
        if (
            len(bucket["top_level_entries"][key]) < max_values_per_entry
            or normalized_value in bucket["top_level_entries"][key]
        ):
            bucket["top_level_entries"][key][normalized_value] += 1
    for block_name in _top_level_blocks(cleaned):
        if _skip_entry_or_block_name(block_name):
            continue
        bucket["top_level_blocks"][block_name] += 1
    nested_entries, nested_blocks = _collect_nested_index(cleaned)
    for path_key, value in nested_entries:
        normalized_value = _normalize_observed_value(value)
        if normalized_value is None:
            continue
        if (
            len(bucket["nested_entries"][path_key]) < max_values_per_entry
            or normalized_value in bucket["nested_entries"][path_key]
        ):
            bucket["nested_entries"][path_key][normalized_value] += 1
    for path_key in nested_blocks:
        bucket["nested_blocks"][path_key] += 1


def _update_boundary_type_stats(
    observed_boundary_types: dict[str, Counter[str]],
    path: Path,
    normalized: str,
) -> None:
    text = read_text(path)
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return
    for block_name in _top_level_blocks(boundary.body):
        block = find_named_block(boundary.body, block_name)
        if not block:
            continue
        bc_type = primitive_entry(block.body, "type")
        if bc_type:
            field_name = Path(normalized).name
            observed_boundary_types[field_name][bc_type] += 1


def _top_level_primitive_entries(text: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    depth = 0
    current = []
    key = None
    token = ""
    for char in text:
        if char == "{":
            depth += 1
            token = ""
            key = None
            current = []
            continue
        if char == "}":
            depth = max(0, depth - 1)
            token = ""
            key = None
            current = []
            continue
        if depth != 0:
            continue
        if char == ";":
            if token:
                if key is None:
                    key = token
                else:
                    current.append(token)
                token = ""
            if key and current:
                entries[key] = " ".join(current).strip()
            token = ""
            key = None
            current = []
            continue
        if char.isspace():
            if token:
                if key is None:
                    key = token
                else:
                    current.append(token)
                token = ""
            continue
        token += char
    return {k: v for k, v in entries.items() if k != "FoamFile" and v}


def _top_level_blocks(text: str) -> list[str]:
    cleaned = strip_foam_comments(text)
    blocks: list[str] = []
    depth = 0
    token = ""
    pending = ""
    for char in cleaned:
        if char.isspace():
            if depth == 0 and token:
                pending = token
                token = ""
            continue
        if char == "{":
            if depth == 0 and pending and pending != "FoamFile" and not _skip_entry_or_block_name(pending):
                blocks.append(pending)
            depth += 1
            token = ""
            pending = ""
            continue
        if char == "}":
            depth = max(0, depth - 1)
            token = ""
            pending = ""
            continue
        if depth == 0:
            token += char
    return blocks


def _finalize_file_stats(
    file_stats: dict[str, Any],
    fill_scope: dict[str, Any],
    max_values_per_entry: int,
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for file_name, stats in sorted(file_stats.items()):
        allowed = _allowed_from_fill_scope(file_name, fill_scope)
        result[file_name] = {
            "observed_count": stats["observed_count"],
            "foam_classes": dict(stats["foam_classes"].most_common(10)),
            "possible_top_level_entries": {
                key: {
                    "observed_values": dict(counter.most_common(max_values_per_entry)),
                    "core_safe_allowed_values": allowed.get(key, []),
                }
                for key, counter in sorted(stats["top_level_entries"].items())
                if not _skip_entry_or_block_name(key)
            },
            "possible_top_level_blocks": dict(stats["top_level_blocks"].most_common(80)),
            "possible_nested_entries": {
                key: {"observed_values": dict(counter.most_common(max_values_per_entry))}
                for key, counter in sorted(stats["nested_entries"].items())
            },
            "possible_nested_blocks": dict(stats["nested_blocks"].most_common(120)),
            "template_example": _template_for_file(file_name),
        }
    return result


def _allowed_from_fill_scope(file_name: str, fill_scope: dict[str, Any]) -> dict[str, list[str]]:
    if file_name in fill_scope:
        return {
            key: [str(item) for item in value.get("allowed", [])]
            for key, value in fill_scope[file_name].get("entries", {}).items()
        }
    return {}


def _finalize_case_stats(case_stats: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for application, stats in sorted(case_stats.items()):
        case_count = stats["case_count"]
        files = sorted(stats["file_presence"])
        result[application] = {
            "case_count": case_count,
            "top_categories": dict(stats["category_counts"].most_common(10)),
            "required_files_observed": [
                path for path, count in sorted(stats["file_presence"].items()) if count / case_count >= 0.8
            ],
            "common_files_observed": [
                path for path, count in sorted(stats["file_presence"].items()) if count / case_count >= 0.3
            ],
            "initial_field_files_observed": dict(stats["initial_field_files"].most_common(30)),
            "entries_by_file_observed": {
                file_name: _entry_summary_for_case_type(stats, file_name)
                for file_name in files
                if file_name in CORE_FILE_LABELS or file_name.startswith("0/")
            },
            "template_example_files": [
                file_name for file_name in files if _template_for_file(file_name) is not None
            ],
            "tags": dict(stats["tags"].most_common(20)),
        }
    return result


def _update_case_type_entry_stats(case_bucket: dict[str, Any], path: Path, normalized: str) -> None:
    text = read_text(path)
    cleaned = strip_foam_comments(text)
    for entry in _top_level_primitive_entries(cleaned):
        if _skip_entry_or_block_name(entry):
            continue
        case_bucket["file_entry_presence"][normalized][entry] += 1
    for block in _top_level_blocks(cleaned):
        if _skip_entry_or_block_name(block):
            continue
        case_bucket["file_block_presence"][normalized][block] += 1


def _entry_summary_for_case_type(stats: dict[str, Any], file_name: str) -> dict[str, list[str]]:
    file_count = max(1, stats["file_presence"][file_name])
    entries = stats["file_entry_presence"].get(file_name, Counter())
    blocks = stats["file_block_presence"].get(file_name, Counter())
    return {
        "required_entries_observed": [
            name for name, count in sorted(entries.items()) if count / file_count >= 0.8
        ],
        "common_entries_observed": [
            name for name, count in sorted(entries.items()) if count / file_count >= 0.3
        ],
        "required_blocks_observed": [
            name for name, count in sorted(blocks.items()) if count / file_count >= 0.8
        ],
        "common_blocks_observed": [
            name for name, count in sorted(blocks.items()) if count / file_count >= 0.3
        ],
    }


def _template_examples() -> dict[str, str]:
    return {
        "system/controlDict": """application     simpleFoam;
startFrom       startTime;
startTime       0;
stopAt          endTime;
endTime         1000;
deltaT          1;
writeControl    timeStep;
writeInterval   100;
writeFormat     ascii;
writeCompression off;
timeFormat      general;
runTimeModifiable true;""",
        "system/fvSchemes": """ddtSchemes { default steadyState; }
gradSchemes { default Gauss linear; }
divSchemes { default none; }
laplacianSchemes { default Gauss linear corrected; }
interpolationSchemes { default linear; }
snGradSchemes { default corrected; }""",
        "system/fvSolution": """solvers
{
    p { solver GAMG; tolerance 1e-7; relTol 0.01; smoother GaussSeidel; }
    U { solver smoothSolver; smoother symGaussSeidel; tolerance 1e-6; relTol 0.1; }
}
SIMPLE
{
    nNonOrthogonalCorrectors 0;
}""",
        "0/U": """dimensions      [0 1 -1 0 0 0 0];
internalField   uniform (0 0 0);
boundaryField
{
    inlet { type fixedValue; value uniform (1 0 0); }
    outlet { type zeroGradient; }
    walls { type noSlip; }
}""",
        "constant/turbulenceProperties": """simulationType RAS;
RAS
{
    model           kEpsilon;
    turbulence      on;
    printCoeffs     on;
}""",
    }


def _template_for_file(file_name: str) -> str | None:
    examples = _template_examples()
    if file_name in examples:
        return examples[file_name]
    if file_name.startswith("0/"):
        field = Path(file_name).name
        if field == "p":
            return """dimensions      [0 2 -2 0 0 0 0];
internalField   uniform 0;
boundaryField
{
    inlet { type zeroGradient; }
    outlet { type fixedValue; value uniform 0; }
    walls { type zeroGradient; }
}"""
    return None


def _normalization_aliases() -> list[dict[str, str]]:
    return [
        {"source": "0.orig", "target": "0", "kind": "initial_fields_template"},
        {"source": "0.*", "target": "0", "kind": "initial_fields_variant"},
        {"source": "common", "target": "shared", "kind": "shared_case_fragment"},
        {"source": "system/finite-area", "target": "system_finite_area", "kind": "subsystem"},
        {"source": "constant/<region>/polyMesh", "target": "region_mesh", "kind": "multi_region"},
    ]


def _jsonable(value: Any) -> Any:
    if isinstance(value, Counter):
        return dict(value)
    if isinstance(value, defaultdict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return value


def _collect_nested_index(text: str, *, max_depth: int = 4) -> tuple[list[tuple[str, str]], list[str]]:
    entries: list[tuple[str, str]] = []
    blocks: list[str] = []

    def visit(body: str, prefix: tuple[str, ...], depth: int) -> None:
        if depth > max_depth:
            return
        for key, value in _top_level_primitive_entries(body).items():
            if _skip_entry_or_block_name(key):
                continue
            path_key = "/".join(_normalize_nested_path(prefix + (key,)))
            entries.append((path_key, value))
        for block_name, block_body in _immediate_blocks(body):
            if block_name == "FoamFile" or _skip_entry_or_block_name(block_name):
                continue
            block_path = _normalize_nested_path(prefix + (block_name,))
            blocks.append("/".join(block_path))
            visit(block_body, tuple(block_path), depth + 1)

    visit(strip_foam_comments(text), (), 0)
    return entries, blocks


def _immediate_blocks(text: str) -> list[tuple[str, str]]:
    blocks: list[tuple[str, str]] = []
    i = 0
    length = len(text)
    while i < length:
        while i < length and text[i].isspace():
            i += 1
        name_start = i
        while i < length and not text[i].isspace() and text[i] not in "{};":
            i += 1
        name = text[name_start:i].strip()
        while i < length and text[i].isspace():
            i += 1
        if not name or i >= length or text[i] != "{":
            i += 1
            continue
        body_start = i + 1
        depth = 1
        i += 1
        while i < length and depth:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        if depth == 0:
            body = text[body_start : i - 1]
            blocks.append((name, body))
    return blocks


def _normalize_nested_path(path: tuple[str, ...]) -> tuple[str, ...]:
    parts = list(path)
    if len(parts) >= 2 and parts[0] == "solvers":
        parts[1] = "<field>"
    if len(parts) >= 2 and parts[0] == "boundaryField":
        parts[1] = "<patch>"
    return tuple(parts)


def _quality_report(payload: dict[str, Any]) -> dict[str, Any]:
    text = json.dumps(_jsonable(payload), ensure_ascii=False)
    file_index = payload.get("file_index", {})
    return {
        "replacement_char_count": text.count("\ufffd"),
        "bad_control_count": sum(1 for ch in text if ord(ch) < 32 and ch not in "\r\n\t"),
        "non_ascii_count": sum(1 for ch in text if ord(ch) > 127),
        "file_count": len(file_index),
        "case_type_count": len(payload.get("case_type_index", {})),
        "files_with_nested_entries": sum(
            1 for item in file_index.values() if item.get("possible_nested_entries")
        ),
        "files_with_template_examples": sum(
            1 for item in file_index.values() if item.get("template_example")
        ),
        "compressed_index_entries": [
            key for key in file_index if key.endswith((".gz", ".zip", ".bin"))
        ],
    }


def _skip_entry_or_block_name(name: str) -> bool:
    if not name:
        return True
    if name.startswith("#"):
        return True
    if any(char in name for char in ['"', "'", ")", "(", ";"]):
        return True
    return False


def _normalize_observed_value(value: str) -> str | None:
    value = " ".join(value.split())
    if not value:
        return None
    if value.startswith("#"):
        return None
    if value.startswith("nonuniform List<"):
        return value.split("(", 1)[0].strip()
    if len(value) > MAX_OBSERVED_VALUE_LENGTH:
        return None
    return value
