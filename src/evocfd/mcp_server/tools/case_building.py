from __future__ import annotations

import re
import shutil
from pathlib import Path
from uuid import uuid4

from evocfd.contracts import MCPResult

from .boundary_semantics import (
    field_patch_type_allowed_for_mesh,
    implicit_constraint_patches,
    is_constraint_patch_type,
    required_field_patch_type,
)
from .common import ToolError, find_mesh_boundary_file, read_text, resolve_case_path, resolve_relative_case_file
from .foam_dict import (
    dictionary_macro_graph,
    find_named_block,
    named_blocks,
    parse_boundary_field,
    parse_boundary_file,
    patch_boundary_field_block,
    primitive_entries,
    primitive_entry,
)
from .field_includes import expand_field_local_includes, expand_local_includes, local_include_dependencies
from .patching import PROTECTED_RELATIVE_PREFIXES


def inspect_openfoam_dict(
    case_path: str | Path,
    relative_path: str | Path | None = None,
    *,
    path: str | Path | None = None,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "inspect_openfoam_dict"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        if relative_path is None:
            relative_path = path
        if relative_path is None:
            raise ToolError("relative_path is required")
        rel = Path(relative_path).as_posix()
        try:
            target = resolve_relative_case_file(case_path, relative_path)
        except ToolError as exc:
            if "case file does not exist" not in str(exc):
                raise
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "relative_path": rel,
                    "exists": False,
                    "top_level_entries": {},
                    "top_level_blocks": [],
                    "nested_entries": {},
                    "foam_class": None,
                    "note": str(exc),
                },
            )
        text = read_text(target)
        root = resolve_case_path(case_path)
        include_dependencies = local_include_dependencies(target, case_root=root, text=text)
        effective_text = expand_local_includes(target, text, case_root=root) if include_dependencies else text
        blocks = named_blocks(text)
        nested_entries = {}
        for block in blocks:
            entries = primitive_entries(block.body)
            if entries:
                nested_entries[block.name] = entries
        artifacts = {
            "relative_path": rel,
            "exists": True,
            "top_level_entries": primitive_entries(text),
            "top_level_blocks": [block.name for block in blocks],
            "nested_entries": nested_entries,
            "include_dependencies": include_dependencies,
            "macro_graph": dictionary_macro_graph(effective_text),
            "foam_class": primitive_entry(find_named_block(text, "FoamFile").body, "class")
            if find_named_block(text, "FoamFile")
            else None,
        }
        return MCPResult(action_id=action_id, tool_name=tool_name, status="success", artifacts=artifacts)
    except ToolError as exc:
        return _failed(action_id, tool_name, exc)


def infer_patch_roles(case_path: str | Path, *, action_id: str | None = None) -> MCPResult:
    tool_name = "infer_patch_roles"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        boundary_path = find_mesh_boundary_file(root)
        if boundary_path is None:
            raise ToolError("case file does not exist: constant/polyMesh/boundary")
        patches = parse_boundary_file(read_text(boundary_path))
        roles = []
        role_index: dict[str, list[str]] = {}
        for patch in patches:
            name = str(patch["name"])
            patch_type = str(patch.get("type") or "")
            role, confidence, evidence = _infer_role(name, patch_type)
            roles.append(
                {
                    "patch": name,
                    "patch_type": patch_type,
                    "role": role,
                    "confidence": confidence,
                    "evidence": evidence,
                }
            )
            role_index.setdefault(role, []).append(name)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={"roles": roles, "role_index": role_index},
        )
    except ToolError as exc:
        return _failed(action_id, tool_name, exc)


def reconcile_boundary_fields(
    case_path: str | Path,
    *,
    field_paths: list[str] | None = None,
    apply_missing: bool = False,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "reconcile_boundary_fields"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        boundary_path = find_mesh_boundary_file(root)
        if boundary_path is None:
            raise ToolError("case file does not exist: constant/polyMesh/boundary")
        mesh_patches = parse_boundary_file(read_text(boundary_path))
        mesh_names = {str(item["name"]) for item in mesh_patches}
        mesh_types = {str(item["name"]): str(item.get("type") or "") for item in mesh_patches}
        fields = field_paths or [
            path.relative_to(root).as_posix()
            for path in sorted((root / "0").iterdir())
            if path.is_file()
        ]

        reports = []
        changed_files: list[str] = []
        for field in fields:
            target = resolve_relative_case_file(root, field)
            text = read_text(target)
            boundary = parse_boundary_field(expand_field_local_includes(target, text))
            implicit_patches = implicit_constraint_patches(mesh_types, text)
            missing = sorted(
                patch
                for patch in mesh_names
                if patch not in implicit_patches and not _is_patch_covered(patch, boundary)
            )
            extra = sorted(
                patch
                for patch in boundary
                if not _boundary_entry_matches_mesh_patch(patch, mesh_names)
            )
            type_mismatches = _patch_type_mismatches(boundary, mesh_types)
            suggestions = [
                {
                    "patch": patch,
                    "patch_body": _default_patch_body(field, mesh_types.get(patch, "")),
                }
                for patch in missing
            ]
            if apply_missing and (missing or extra or type_mismatches):
                for patch in extra:
                    text = _remove_boundary_patch_block(text, patch)
                for mismatch in type_mismatches:
                    if mismatch["field_patch_entry"] != mismatch["mesh_patch"]:
                        text = _remove_boundary_patch_block(text, mismatch["field_patch_entry"])
                    else:
                        text = patch_boundary_field_block(
                            text,
                            mismatch["mesh_patch"],
                            _default_patch_body(field, mismatch["mesh_patch_type"]),
                        )
                boundary = parse_boundary_field(expand_field_local_includes(target, text))
                implicit_patches = implicit_constraint_patches(mesh_types, text)
                missing = sorted(
                    patch
                    for patch in mesh_names
                    if patch not in implicit_patches and not _is_patch_covered(patch, boundary)
                )
                suggestions = [
                    {
                        "patch": patch,
                        "patch_body": _default_patch_body(field, mesh_types.get(patch, "")),
                    }
                    for patch in missing
                ]
                for suggestion in suggestions:
                    text = patch_boundary_field_block(
                        text,
                        suggestion["patch"],
                        suggestion["patch_body"],
                    )
                target.write_text(text, encoding="utf-8")
                changed_files.append(field)
                boundary = parse_boundary_field(expand_field_local_includes(target, text))
                implicit_patches = implicit_constraint_patches(mesh_types, text)
                missing = sorted(
                    patch
                    for patch in mesh_names
                    if patch not in implicit_patches and not _is_patch_covered(patch, boundary)
                )
                extra = sorted(
                    patch
                    for patch in boundary
                    if not _boundary_entry_matches_mesh_patch(patch, mesh_names)
                )
                type_mismatches = _patch_type_mismatches(boundary, mesh_types)
            reports.append(
                {
                    "field": field,
                    "missing_patches": missing,
                    "extra_patches": extra,
                    "type_mismatches": type_mismatches,
                    "suggestions": suggestions,
                    "changed": apply_missing and bool(missing or extra or type_mismatches),
                }
            )
        status = (
            "success"
            if all(
                not item["missing_patches"]
                and not item["extra_patches"]
                and not item["type_mismatches"]
                for item in reports
            )
            else "failed"
        )
        if apply_missing:
            status = (
                "success"
                if all(
                    not item["missing_patches"]
                    and not item["extra_patches"]
                    and not item["type_mismatches"]
                    for item in reports
                )
                else "failed"
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status=status,
            artifacts={"reports": reports, "changed_files": changed_files, "applied": apply_missing},
        )
    except ToolError as exc:
        return _failed(action_id, tool_name, exc)


def create_field_file(
    case_path: str | Path,
    field_name: str,
    foam_class: str,
    dimensions: str,
    internal_field: str,
    boundary_field: dict[str, str] | str,
    *,
    location: str = "0",
    overwrite: bool = False,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "create_field_file"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        rel = f"{location.strip('/')}/{field_name}"
        if rel.startswith(PROTECTED_RELATIVE_PREFIXES):
            raise ToolError(f"refusing to write protected mesh path: {rel}")
        target = resolve_relative_case_file(case_path, rel, must_exist=False)
        if target.exists() and not overwrite:
            coverage = _field_boundary_coverage(case_path, rel, read_text(target))
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "relative_path": rel,
                    "target_path": str(target),
                    "bytes_written": 0,
                    "backup_path": None,
                    "boundary_coverage": coverage,
                    "skipped_existing": True,
                },
                diagnostics=[
                    {
                        "type": "no_change_existing_field",
                        "severity": "info",
                        "message": f"field file already exists and overwrite=false: {rel}",
                        "file": rel,
                    }
                ],
            )
        if _boundary_field_requests_auto(boundary_field):
            boundary_field = _auto_boundary_field_from_mesh(case_path, field_name, internal_field)
        else:
            boundary_field = _normalize_boundary_field_argument(boundary_field)
        target.parent.mkdir(parents=True, exist_ok=True)
        content = _field_file_content(field_name, foam_class, dimensions, internal_field, boundary_field)
        backup_path = None
        if target.exists():
            backup_path = target.with_name(f"{target.name}.bak")
            backup_path.write_text(read_text(target), encoding="utf-8")
        target.write_text(content, encoding="utf-8")
        coverage = _field_boundary_coverage(case_path, rel, content)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "relative_path": rel,
                "target_path": str(target),
                "bytes_written": len(content.encode("utf-8")),
                "backup_path": str(backup_path) if backup_path else None,
                "boundary_coverage": coverage,
            },
            diagnostics=[
                {
                    "type": "boundary_field_incomplete",
                    "severity": "warning",
                    "message": "created field boundaryField does not cover mesh patches; run reconcile_boundary_fields with apply_missing=true",
                    "file": rel,
                    "location": "boundaryField",
                    "evidence": coverage,
                }
            ]
            if coverage.get("missing_patches") or coverage.get("extra_patches")
            else [],
        )
    except ToolError as exc:
        return _failed(action_id, tool_name, exc)


def _normalize_boundary_field_argument(boundary_field: dict[str, str] | str) -> dict[str, str]:
    if isinstance(boundary_field, dict):
        return boundary_field
    if not isinstance(boundary_field, str):
        raise ToolError("boundary_field must be a mapping or an OpenFOAM boundaryField block")
    text = boundary_field.strip()
    if not text:
        raise ToolError("boundary_field text is empty")
    block = find_named_block(text, "boundaryField")
    if block is None:
        wrapped = f"boundaryField\n{text}" if text.startswith("{") else f"boundaryField\n{{\n{text}\n}}"
        block = find_named_block(wrapped, "boundaryField")
    if block is None:
        raise ToolError("boundary_field text must contain parseable OpenFOAM patch blocks")
    blocks = named_blocks(block.body)
    if not blocks:
        raise ToolError("boundary_field text must contain at least one patch block")
    return {block.name: block.body.strip() for block in blocks}


def _boundary_field_requests_auto(boundary_field: dict[str, str] | str) -> bool:
    if isinstance(boundary_field, str):
        return boundary_field.strip().lower() in {"auto", "infer", "from_mesh", "auto_from_mesh"}
    return isinstance(boundary_field, dict) and not boundary_field


def _auto_boundary_field_from_mesh(
    case_path: str | Path,
    field_name: str,
    internal_field: str,
) -> dict[str, str]:
    root = resolve_case_path(case_path)
    boundary_path = find_mesh_boundary_file(root)
    if boundary_path is None:
        raise ToolError("cannot auto-generate boundary_field because constant/polyMesh/boundary is missing")
    patches = parse_boundary_file(read_text(boundary_path))
    if not patches:
        raise ToolError("cannot auto-generate boundary_field because mesh boundary has no patches")
    return {
        str(item["name"]): _auto_patch_body(field_name, str(item.get("type") or ""), internal_field, str(item["name"]))
        for item in patches
    }


def _auto_patch_body(field_name: str, patch_type: str, internal_field: str, patch_name: str) -> str:
    value = _uniform_value_or_default(internal_field, field_name)
    if patch_type == "empty":
        return "type empty;"
    if patch_type in {"symmetryPlane", "symmetry"}:
        return f"type {patch_type};"
    if is_constraint_patch_type(patch_type):
        return f"type {patch_type};"
    if patch_type == "wall":
        if field_name == "U":
            return "type noSlip;"
        if field_name == "nut":
            return "type nutkWallFunction;\nvalue uniform 0;"
        if field_name == "alphat":
            return "type compressible::alphatWallFunction;\nvalue uniform 0;"
        if field_name == "k":
            return f"type kqRWallFunction;\nvalue uniform {value};"
        if field_name == "omega":
            return f"type omegaWallFunction;\nvalue uniform {value};"
        if field_name == "epsilon":
            return f"type epsilonWallFunction;\nvalue uniform {value};"
        return "type zeroGradient;"
    role, _, _ = _infer_role(patch_name, patch_type)
    if field_name == "U":
        if role == "inlet":
            return f"type fixedValue;\nvalue uniform {value};"
        return f"type pressureInletOutletVelocity;\nvalue uniform {value};"
    if field_name == "p":
        if role == "outlet":
            return f"type fixedValue;\nvalue uniform {value};"
        return f"type totalPressure;\np0 uniform {value};\nvalue uniform {value};"
    if field_name in {"T", "k", "omega", "epsilon", "e", "h"}:
        return f"type inletOutlet;\ninletValue uniform {value};\nvalue uniform {value};"
    if field_name in {"nut", "alphat"}:
        return "type calculated;\nvalue uniform 0;"
    return f"type zeroGradient;\nvalue uniform {value};"


def _uniform_value_or_default(internal_field: str, field_name: str) -> str:
    match = re.search(r"\buniform\s+(\([^)]*\)|[-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)", internal_field)
    if match:
        return match.group(1)
    if field_name == "U":
        return "(0 0 0)"
    if field_name == "T":
        return "300"
    if field_name == "p":
        return "101325"
    return "0"


def clean_case_outputs(
    case_path: str | Path,
    *,
    dry_run: bool = True,
    preserve_logs: bool = False,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "clean_case_outputs"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        targets = [
            path
            for path in root.iterdir()
            if _is_generated_output(path, preserve_logs=preserve_logs)
        ]
        removed = []
        for target in targets:
            removed.append(target.relative_to(root).as_posix())
            if not dry_run:
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "dry_run": dry_run,
                "preserve_logs": preserve_logs,
                "targets": removed,
                "removed_count": 0 if dry_run else len(removed),
            },
        )
    except ToolError as exc:
        return _failed(action_id, tool_name, exc)


def _infer_role(name: str, patch_type: str) -> tuple[str, float, list[str]]:
    lowered = name.lower()
    if patch_type == "empty" or "frontandback" in lowered:
        return "empty", 0.95, ["patch type or name indicates 2D empty plane"]
    if "inlet" in lowered or lowered.startswith("in"):
        return "inlet", 0.9, ["patch name indicates inlet"]
    if "outlet" in lowered or lowered.startswith("out"):
        return "outlet", 0.9, ["patch name indicates outlet"]
    if patch_type == "wall" or "wall" in lowered:
        return "wall", 0.85, ["patch type or name indicates wall"]
    if "symmetry" in lowered:
        return "symmetry", 0.85, ["patch name indicates symmetry"]
    if "cyclic" in lowered or patch_type == "cyclic":
        return "cyclic", 0.85, ["patch type or name indicates cyclic"]
    return "unknown", 0.2, ["no strong role signal"]


def _default_patch_body(field_path: str, patch_type: str) -> str:
    field_name = Path(field_path).name
    if patch_type == "empty":
        return "type empty;"
    if patch_type in {"symmetryPlane", "symmetry"}:
        return f"type {patch_type};"
    if is_constraint_patch_type(patch_type):
        return f"type {patch_type};"
    if field_name == "U" and patch_type == "wall":
        return "type noSlip;"
    if field_name == "p":
        return "type zeroGradient;"
    return "type zeroGradient;"


def _patch_type_mismatches(
    boundary: dict[str, dict[str, str | None]],
    mesh_types: dict[str, str],
) -> list[dict[str, str | None]]:
    mismatches: list[dict[str, str | None]] = []
    for mesh_patch, mesh_type in mesh_types.items():
        expected = _required_field_patch_type(mesh_type)
        entry_name, entry = _matching_boundary_entry(mesh_patch, boundary)
        if not entry:
            continue
        field_type = entry.get("type")
        if field_type == expected:
            continue
        if not expected and not field_patch_type_allowed_for_mesh(field_type, mesh_type):
            expected = "non_constraint_patch_type"
        if not expected:
            continue
        mismatches.append(
            {
                "mesh_patch": mesh_patch,
                "mesh_patch_type": mesh_type,
                "field_patch_entry": entry_name,
                "field_patch_type": field_type,
                "expected_field_patch_type": expected,
            }
        )
    return mismatches


def _matching_boundary_entry(
    patch_name: str,
    boundary: dict[str, dict[str, str | None]],
) -> tuple[str | None, dict[str, str | None] | None]:
    for entry_name, entry in boundary.items():
        if _patch_name_matches(entry_name, patch_name):
            return entry_name, entry
    return None, None


def _required_field_patch_type(mesh_patch_type: str | None) -> str | None:
    return required_field_patch_type(mesh_patch_type)


def _field_patch_type_allowed_for_mesh(field_patch_type: str | None, mesh_patch_type: str | None) -> bool:
    return field_patch_type_allowed_for_mesh(field_patch_type, mesh_patch_type)


def _remove_boundary_patch_block(text: str, patch_name: str) -> str:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return text
    body = boundary.body
    patch = find_named_block(body, patch_name) or find_named_block(body, f'"{patch_name}"')
    if not patch:
        return text
    new_body = body[: patch.start] + body[patch.end :]
    return text[: boundary.start] + "boundaryField\n{" + new_body.rstrip() + "\n}" + text[boundary.end :]


def _field_boundary_coverage(case_path: str | Path, field_path: str, field_text: str) -> dict[str, object]:
    root = resolve_case_path(case_path)
    boundary_path = find_mesh_boundary_file(root)
    if boundary_path is None:
        return {
            "status": "mesh_boundary_missing",
            "missing_patches": [],
            "extra_patches": [],
            "suggestions": [],
        }
    mesh_patches = parse_boundary_file(read_text(boundary_path))
    mesh_names = {str(item["name"]) for item in mesh_patches}
    mesh_types = {str(item["name"]): str(item.get("type") or "") for item in mesh_patches}
    boundary = parse_boundary_field(field_text)
    implicit_patches = implicit_constraint_patches(mesh_types, field_text)
    missing = sorted(
        patch for patch in mesh_names if patch not in implicit_patches and not _is_patch_covered(patch, boundary)
    )
    extra = sorted(patch for patch in boundary if not _boundary_entry_matches_mesh_patch(patch, mesh_names))
    return {
        "status": "complete" if not missing and not extra else "incomplete",
        "mesh_patches": sorted(mesh_names),
        "field_patches": sorted(boundary),
        "missing_patches": missing,
        "extra_patches": extra,
        "suggestions": [
            {
                "patch": patch,
                "patch_body": _default_patch_body(field_path, mesh_types.get(patch, "")),
            }
            for patch in missing
        ],
    }


def _is_patch_covered(patch_name: str, boundary: dict[str, dict[str, str | None]]) -> bool:
    return any(_patch_name_matches(entry_name, patch_name) for entry_name in boundary)


def _boundary_entry_matches_mesh_patch(entry_name: str, mesh_patch_names: set[str]) -> bool:
    return any(_patch_name_matches(entry_name, patch_name) for patch_name in mesh_patch_names)


def _patch_name_matches(entry_name: str, patch_name: str) -> bool:
    if entry_name == patch_name:
        return True
    if entry_name == "defaultFaces" and patch_name in {"frontAndBack", "frontAndBackPlanes"}:
        return True
    if _looks_like_patch_regex(entry_name):
        try:
            return re.fullmatch(entry_name, patch_name) is not None
        except re.error:
            return False
    return False


def _looks_like_patch_regex(value: str) -> bool:
    return any(char in value for char in ("(", ")", "|", "*", "+", "?", "[", "]", "^", "$"))


def _field_file_content(
    field_name: str,
    foam_class: str,
    dimensions: str,
    internal_field: str,
    boundary_field: dict[str, str],
) -> str:
    blocks = []
    for patch, body in boundary_field.items():
        if isinstance(body, dict):
            body = _patch_body_from_mapping(body)
        elif not isinstance(body, str):
            body = str(body)
        blocks.append(f"    {patch}\n    {{\n{_indent(body.rstrip(), 8)}\n    }}")
    return f"""FoamFile
{{
    version     2.0;
    format      ascii;
    class       {foam_class};
    object      {field_name};
}}
dimensions      {dimensions};
internalField   {internal_field};
boundaryField
{{
{chr(10).join(blocks)}
}}
"""


def _is_generated_output(path: Path, *, preserve_logs: bool = False) -> bool:
    name = path.name
    if name == "postprocess_best_checkpoint":
        return False
    if preserve_logs and (name == "logs" or name.startswith("log")):
        return False
    if name in {"postProcessing", "dynamicCode"}:
        return True
    if name.startswith("processor"):
        return True
    if name.startswith("log"):
        return True
    try:
        float(name)
        return name != "0"
    except ValueError:
        return False


def _indent(text: str, spaces: int) -> str:
    prefix = " " * spaces
    return "\n".join(prefix + line if line.strip() else line for line in text.splitlines())


def _patch_body_from_mapping(body: dict[str, object]) -> str:
    lines = []
    for key, value in body.items():
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        elif isinstance(value, (int, float)):
            rendered = f"{value:g}"
        else:
            rendered = str(value)
        lines.append(f"{key} {rendered};")
    return "\n".join(lines)


def _failed(action_id: str, tool_name: str, exc: ToolError) -> MCPResult:
    return MCPResult(
        action_id=action_id,
        tool_name=tool_name,
        status="failed",
        diagnostics=[{"type": "invalid_request", "message": str(exc)}],
    )
