from __future__ import annotations

import json
from typing import Any

from .segmentation import TraceSegment


ALLOWED_SKILL_STAGES = {"setup", "repair", "validation", "postprocessing", "workflow"}

ALLOWED_SKILL_OBJECTS = {
    "system_controlDict",
    "system_fvSolution",
    "system_fvSchemes",
    "zero_field_files",
    "boundary_mapping",
    "constant_transport",
    "constant_turbulence",
    "mesh_metadata",
    "case_structure",
    "solver_execution",
    "numerical_stability",
}


def classify_object_from_keys(keys: dict[str, Any]) -> str:
    files = {_normalize_path(item) for item in _string_list(keys.get("files", keys.get("affected_files")))}
    target_entries = {str(item) for item in _string_list(keys.get("target_entries"))}
    error_types = {str(item) for item in _string_list(keys.get("error_types"))}
    task_tags = {str(item).lower() for item in _string_list(keys.get("task_tags"))}
    mesh_features = {str(item).lower() for item in _string_list(keys.get("mesh_features"))}
    text = " ".join(sorted(files | target_entries | error_types | task_tags | mesh_features)).lower()
    return classify_object(files=files, text=text, error_types=error_types)


def classify_object_from_segment(segment: TraceSegment) -> str:
    files: set[str] = set()
    for signature in segment.trigger.get("failure_signatures", []):
        if isinstance(signature, dict):
            files.update(_normalize_path(item) for item in _string_list(signature.get("mentioned_files")))
    for finding in segment.trigger.get("findings", []):
        if isinstance(finding, dict) and finding.get("file"):
            files.add(_normalize_path(str(finding["file"])))
    for action in segment.actions:
        for key in ("relative_path", "field_relative_path"):
            if action.arguments.get(key):
                files.add(_normalize_path(str(action.arguments[key])))
        if action.tool_name == "create_field_file" and action.arguments.get("field_name"):
            location = str(action.arguments.get("location", "0")).strip("/") or "0"
            files.add(f"{location}/{action.arguments['field_name']}")
    text = json.dumps(
        {
            "trigger": segment.trigger,
            "evidence": segment.evidence,
            "actions": [action.model_dump(mode="json") for action in segment.actions],
        },
        ensure_ascii=False,
    ).lower()
    error_types = {
        str(signature.get("error_type"))
        for signature in segment.trigger.get("failure_signatures", [])
        if isinstance(signature, dict) and signature.get("error_type")
    }
    return classify_object(files=files, text=text, error_types=error_types)


def classify_object(*, files: set[str], text: str, error_types: set[str] | None = None) -> str:
    error_types = error_types or set()
    if "floating_point_exception" in error_types or "nan" in text or "diverg" in text:
        return "numerical_stability"
    if "timeout" in text or "run_openfoam_solver" in text and not files:
        return "solver_execution"
    if "constant/polyMesh/boundary" in files and any(item.startswith("0/") for item in files):
        return "boundary_mapping"
    if any(item == "system/fvSolution" or item.startswith("system/fvSolution") for item in files):
        return "system_fvSolution"
    if any(item == "system/fvSchemes" or item.startswith("system/fvSchemes") for item in files):
        return "system_fvSchemes"
    if any(item == "system/controlDict" or item.startswith("system/controlDict") for item in files):
        return "system_controlDict"
    if any(item.startswith("0/") for item in files):
        return "zero_field_files"
    if any(item == "constant/transportProperties" or "transportproperties" in item.lower() for item in files):
        return "constant_transport"
    if any(item == "constant/turbulenceProperties" or "turbulenceproperties" in item.lower() for item in files):
        return "constant_turbulence"
    if any(item.startswith("constant/polyMesh") for item in files) or {"ami", "implicit_ami", "mrf", "cyclic"} & set(text.split()):
        return "mesh_metadata"
    if "missing_file" in error_types or "case_structure" in text:
        return "case_structure"
    return "case_structure"


def _normalize_path(value: Any) -> str:
    normalized = str(value).replace("\\", "/").strip().strip('"')
    for marker in ("system/", "constant/", "0/"):
        if normalized.startswith(marker):
            return normalized.split(" at line ", 1)[0]
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in normalized:
            return normalized[normalized.index(marker) + 1 :].split(" at line ", 1)[0]
    return normalized


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value if item is not None and str(item).strip()]
    return [str(value)]
