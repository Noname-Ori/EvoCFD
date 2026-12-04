from __future__ import annotations

import re
from pathlib import Path
from uuid import uuid4

from evocfd.contracts import MCPResult
from evocfd.mcp_server.tools.common import ToolError, read_text, resolve_relative_case_file
from evocfd.mcp_server.tools.foam_dict import find_named_block, named_blocks, primitive_entries, remove_named_block


def inspect_control_dict_functions(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "inspect_control_dict_functions"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        target = resolve_relative_case_file(case_path, "system/controlDict", must_exist=True)
        text = read_text(target)
        functions = find_named_block(text, "functions")
        if not functions:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"relative_path": "system/controlDict", "has_functions": False, "function_objects": []},
            )
        objects, includes = _inspect_function_text(
            functions.body,
            case_root=target.parent.parent,
            source_path=target,
            source_relative_path="system/controlDict",
            visited={target},
        )
        sampled_references = sorted({ref for item in objects for ref in item["sampled_references"]})
        sampled_surface_assets = [
            asset for item in objects for asset in item.get("sampled_surface_assets", [])
        ]
        missing_sampled_surface_assets = [
            item for item in sampled_surface_assets if not item.get("exists")
        ]
        missing_function_objects = sorted(
            {
                str(item.get("function_object"))
                for item in missing_sampled_surface_assets
                if item.get("function_object")
            }
        )
        recommended_removal_actions = _recommended_removal_actions(missing_sampled_surface_assets)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "relative_path": "system/controlDict",
                "has_functions": True,
                "function_object_count": len(objects),
                "function_objects": objects,
                "include_files": includes,
                "sampled_references": sampled_references,
                "sampled_surface_assets": sampled_surface_assets,
                "missing_sampled_surface_assets": missing_sampled_surface_assets,
                "missing_sampled_function_objects": missing_function_objects,
                "recommended_removal_blocks": [
                    f"functions/{name}" for name in missing_function_objects
                ],
                "recommended_removal_actions": recommended_removal_actions,
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def remove_control_dict_functions(
    case_path: str | Path,
    *,
    function_names: list[str] | None = None,
    preserve_names: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Remove optional post-processing functionObjects from system/controlDict."""

    tool_name = "remove_control_dict_functions"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        target = resolve_relative_case_file(case_path, "system/controlDict", must_exist=True)
        before = read_text(target)
        functions = find_named_block(before, "functions")
        if not functions:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="skipped",
                artifacts={"relative_path": "system/controlDict", "changed": False, "reason": "functions_absent"},
            )

        requested = _normalize_name_set(function_names)
        preserved = _normalize_name_set(preserve_names)
        if requested & preserved:
            raise ToolError("function_names and preserve_names must not overlap")

        direct_objects = [block.name for block in named_blocks(functions.body)]
        direct_set = set(direct_objects)
        if requested:
            missing = sorted(requested - direct_set)
            remove_names = sorted(requested & direct_set)
            mode = "selected_function_objects"
        elif preserved:
            missing = []
            remove_names = [name for name in direct_objects if name not in preserved]
            mode = "all_except_preserved_function_objects"
        else:
            missing = []
            remove_names = []
            mode = "entire_functions_block"

        if requested and not remove_names:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="skipped",
                artifacts={
                    "relative_path": "system/controlDict",
                    "changed": False,
                    "mode": mode,
                    "requested_function_names": sorted(requested),
                    "missing_function_names": missing,
                    "available_function_names": direct_objects,
                },
                diagnostics=[{"type": "function_object_not_found", "function_names": sorted(requested)}],
            )

        after = before
        if mode == "entire_functions_block":
            after = remove_named_block(before, "functions")
            removed_block = "functions"
        else:
            for name in remove_names:
                after = remove_named_block(after, f"functions/{name}")
            after_functions = find_named_block(after, "functions")
            removed_block = None
            if after_functions and not named_blocks(after_functions.body) and not _has_function_include(after_functions.body):
                after = remove_named_block(after, "functions")
                removed_block = "functions"

        if after == before:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="skipped",
                artifacts={
                    "relative_path": "system/controlDict",
                    "changed": False,
                    "mode": mode,
                    "removed_function_names": remove_names,
                    "missing_function_names": missing,
                    "preserved_function_names": sorted(preserved),
                },
            )

        from .validation import validate_openfoam_file_content

        validation = validate_openfoam_file_content(case_path, "system/controlDict", after, enforce_mesh_coverage=False)
        if validation.status != "success":
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                artifacts={
                    **validation.artifacts,
                    "relative_path": "system/controlDict",
                    "blocked_write": True,
                    "mode": mode,
                },
                diagnostics=[
                    {**diagnostic, "type": f"post_patch_{diagnostic.get('type', 'validation_failed')}"}
                    for diagnostic in validation.diagnostics
                ],
            )

        backup = _write_with_backup(target, after)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "relative_path": "system/controlDict",
                "target_path": str(target),
                "backup_path": str(backup),
                "changed": True,
                "mode": mode,
                "removed_block": removed_block,
                "removed_function_names": remove_names,
                "preserved_function_names": sorted(preserved),
                "missing_function_names": missing,
                "available_function_names_before": direct_objects,
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def _inspect_function_text(
    text: str,
    *,
    case_root: Path,
    source_path: Path,
    source_relative_path: str,
    visited: set[Path],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    objects: list[dict[str, object]] = []
    includes: list[dict[str, object]] = []
    for block in named_blocks(text):
        entries = primitive_entries(block.body)
        body_refs = sorted(set(re.findall(r"\bsampled\.[A-Za-z0-9_.\-]+", block.body)))
        sampled_surface_assets = _sampled_surface_assets(
            block.body,
            block.name,
            case_root=case_root,
            source_relative_path=source_relative_path,
        )
        objects.append(
            {
                "name": block.name,
                "source_relative_path": source_relative_path,
                "type": entries.get("type"),
                "libs": entries.get("libs"),
                "region": entries.get("region"),
                "subRegion": entries.get("subRegion"),
                "name_entry": entries.get("name"),
                "sampled_references": body_refs,
                "sampled_surface_assets": sampled_surface_assets,
                "entry_keys": sorted(entries),
            }
        )
    for include in re.finditer(r'(?m)^\s*#include\s+"([^"]+)"', text):
        include_name = include.group(1)
        include_path = (source_path.parent / include_name).resolve()
        include_record: dict[str, object] = {
            "include": include_name,
            "source_relative_path": source_relative_path,
            "resolved": str(include_path),
            "exists": include_path.is_file(),
        }
        includes.append(include_record)
        if not include_path.is_file() or include_path in visited:
            continue
        child_text = read_text(include_path)
        child_objects, child_includes = _inspect_function_text(
            child_text,
            case_root=case_root,
            source_path=include_path,
            source_relative_path=f"system/{include_name}",
            visited=visited | {include_path},
        )
        objects.extend(child_objects)
        includes.extend(child_includes)
    return objects, includes


def _sampled_surface_assets(
    body: str,
    function_object_name: str,
    *,
    case_root: Path,
    source_relative_path: str,
) -> list[dict[str, object]]:
    surfaces = find_named_block(body, "surfaces")
    if not surfaces:
        return []
    assets: list[dict[str, object]] = []
    for surface_block in named_blocks(surfaces.body):
        entries = primitive_entries(surface_block.body)
        surface_file = entries.get("surface") or entries.get("surfaceName")
        if not surface_file:
            continue
        candidates = [
            case_root / surface_file,
            case_root / "system" / surface_file,
            case_root / "constant" / "triSurface" / surface_file,
        ]
        existing = next((path for path in candidates if path.is_file()), None)
        assets.append(
            {
                "sampled_object": f"{function_object_name}.{surface_block.name}",
                "function_object": function_object_name,
                "source_relative_path": source_relative_path,
                "surface": surface_block.name,
                "surface_file": surface_file,
                "exists": existing is not None,
                "resolved": str(existing) if existing else None,
                "candidate_paths": [str(path) for path in candidates],
            }
        )
    return assets


def _recommended_removal_actions(missing_assets: list[dict[str, object]]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    actions: list[dict[str, str]] = []
    for asset in missing_assets:
        function_object = str(asset.get("function_object") or "")
        source_relative_path = str(asset.get("source_relative_path") or "system/controlDict")
        if not function_object:
            continue
        block_name = f"functions/{function_object}" if source_relative_path == "system/controlDict" else function_object
        key = (source_relative_path, block_name)
        if key in seen:
            continue
        seen.add(key)
        actions.append({"relative_path": source_relative_path, "block_name": block_name})
    return actions


def _normalize_name_set(names: list[str] | None) -> set[str]:
    if not names:
        return set()
    normalized = {str(name).strip() for name in names if str(name).strip()}
    for name in normalized:
        if "/" in name or "\\" in name:
            raise ToolError("function object names must be direct names, not dictionary paths")
    return normalized


def _has_function_include(text: str) -> bool:
    return re.search(r'(?m)^\s*#include\s+"[^"]+"\s*$', text) is not None


def _write_with_backup(target: Path, content: str) -> Path:
    backup = target.with_name(f"{target.name}.bak")
    backup.write_text(read_text(target), encoding="utf-8")
    target.write_text(content, encoding="utf-8")
    return backup
