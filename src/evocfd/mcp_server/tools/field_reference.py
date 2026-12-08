from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from uuid import uuid4

from evocfd.contracts import MCPResult

from .common import ToolError, find_mesh_boundary_file, read_text, resolve_case_path, resolve_relative_case_file
from .field_includes import expand_field_local_includes
from .foam_dict import parse_boundary_field, parse_boundary_file

PROTECTED_RELATIVE_PREFIXES = (
    "constant/polyMesh/",
    "polyMesh/",
    "constant/faMesh/",
    "constant/finite-area/faMesh/",
)


def find_reference_field_file(
    case_path: str | Path,
    field_name: str,
    *,
    source_case_path: str | Path | None = None,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "find_reference_field_file"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        field = _field_name(field_name)
        candidates = []
        for path, source_type in _candidate_field_paths(root, field, source_case_path=source_case_path):
            if not path.is_file():
                continue
            candidates.append(_candidate_summary(root, path, field, source_type))
        candidates = sorted(candidates, key=lambda item: item["score"], reverse=True)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "field_name": field,
                "candidate_count": len(candidates),
                "candidates": candidates,
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def copy_field_file_from_reference(
    case_path: str | Path,
    reference_file: str | Path,
    *,
    target_relative_path: str | Path | None = None,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "copy_field_file_from_reference"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        source = Path(reference_file).expanduser().resolve()
        if not source.is_file():
            raise ToolError(f"reference field file does not exist: {source}")
        target_rel = Path(target_relative_path) if target_relative_path else Path("0") / source.name
        target_rel_posix = target_rel.as_posix()
        if target_rel.is_absolute() or any(part == ".." for part in target_rel.parts):
            raise ToolError(f"safe case-relative target path expected: {target_relative_path}")
        if target_rel_posix.startswith(PROTECTED_RELATIVE_PREFIXES):
            raise ToolError(f"refusing to write protected path: {target_rel_posix}")
        target = resolve_relative_case_file(root, target_rel, must_exist=False)
        before_hash = _file_sha256(target) if target.is_file() else None
        target.parent.mkdir(parents=True, exist_ok=True)
        backup_path = None
        if target.is_file():
            backup_path = target.with_name(f"{target.name}.bak")
            shutil.copy2(target, backup_path)
        shutil.copy2(source, target)
        compatibility = _boundary_compatibility(root, target)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "reference_file": str(source),
                "target_relative_path": target_rel_posix,
                "target_path": str(target),
                "backup_path": str(backup_path) if backup_path else None,
                "before_sha256": before_hash,
                "after_sha256": _file_sha256(target),
                "boundary_compatibility": compatibility,
            },
            diagnostics=[] if compatibility.get("missing_patches") == [] else [
                {
                    "type": "reference_boundary_mismatch",
                    "message": "copied field does not cover every mesh patch; run reconcile_boundary_fields",
                    "evidence": compatibility,
                }
            ],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def _candidate_field_paths(
    root: Path,
    field_name: str,
    *,
    source_case_path: str | Path | None,
) -> list[tuple[Path, str]]:
    candidates: list[tuple[Path, str]] = []
    if source_case_path:
        source_root = Path(source_case_path).expanduser().resolve()
        candidates.append((source_root / "0" / field_name, "source_case_0"))
        for dirname in ("0.orig", "0.org", "0.original", "0.bak"):
            candidates.append((source_root / dirname / field_name, f"source_case_{dirname}"))
        candidates.extend((path, "source_case_time") for path in _time_field_paths(source_root, field_name))
    for dirname in ("0.orig", "0.org", "0.original", "0.bak"):
        candidates.append((root / dirname / field_name, dirname))
    candidates.extend((path, "same_case_time") for path in _time_field_paths(root, field_name))
    return candidates


def _time_field_paths(root: Path, field_name: str) -> list[Path]:
    paths = []
    for directory in sorted(path for path in root.iterdir() if path.is_dir()):
        if directory.name in {"0", "constant", "system"}:
            continue
        try:
            float(directory.name)
        except ValueError:
            continue
        paths.append(directory / field_name)
    return paths


def _candidate_summary(case_root: Path, path: Path, field_name: str, source_type: str) -> dict[str, object]:
    compatibility = _boundary_compatibility(case_root, path)
    missing = compatibility.get("missing_patches", [])
    extra = compatibility.get("extra_patches", [])
    patch_match_ratio = float(compatibility.get("patch_match_ratio", 0.0))
    score = patch_match_ratio
    if source_type == "source_case_0":
        score += 2.0
    elif source_type.startswith("source_case_0."):
        score += 1.8
    elif source_type.startswith("0."):
        score += 1.25
    elif source_type.endswith("time"):
        score += 0.75
    if not missing:
        score += 1.0
    if extra:
        score -= 0.25
    return {
        "field_name": field_name,
        "reference_file": str(path),
        "source_type": source_type,
        "score": round(score, 4),
        "sha256": _file_sha256(path),
        "boundary_compatibility": compatibility,
    }


def _boundary_compatibility(case_root: Path, field_path: Path) -> dict[str, object]:
    boundary_file = find_mesh_boundary_file(case_root)
    if boundary_file is None or not field_path.is_file():
        return {"patch_match_ratio": 0.0, "mesh_patches": [], "field_patches": [], "missing_patches": [], "extra_patches": []}
    mesh_patches = [str(item["name"]) for item in parse_boundary_file(read_text(boundary_file))]
    field_boundary = parse_boundary_field(expand_field_local_includes(field_path, read_text(field_path)))
    field_patches = sorted(field_boundary)
    mesh_set = set(mesh_patches)
    field_set = set(field_patches)
    missing = sorted(mesh_set - field_set)
    extra = sorted(field_set - mesh_set)
    ratio = 1.0 if not mesh_set else len(mesh_set & field_set) / len(mesh_set)
    return {
        "patch_match_ratio": ratio,
        "mesh_patches": mesh_patches,
        "field_patches": field_patches,
        "missing_patches": missing,
        "extra_patches": extra,
    }


def _field_name(field_name: str) -> str:
    field = str(field_name).strip().replace("\\", "/").split("/")[-1]
    if not field or any(char in field for char in ("..", " ", "\t", "\n")):
        raise ToolError(f"invalid field name: {field_name}")
    return field


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
