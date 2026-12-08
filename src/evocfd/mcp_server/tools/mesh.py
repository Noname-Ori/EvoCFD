from __future__ import annotations

import re
from pathlib import Path
from uuid import uuid4

from evocfd.contracts import MCPResult

from .boundary_semantics import is_constraint_patch_type
from .common import ToolError, find_mesh_boundary_file, read_text, resolve_case_path
from .foam_dict import FoamBlock, find_named_block, parse_boundary_file, primitive_entry


def inspect_mesh_boundary(case_path: str | Path, *, action_id: str | None = None) -> MCPResult:
    tool_name = "inspect_mesh_boundary"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        boundary_path = find_mesh_boundary_file(root)
        if boundary_path is None:
            raise ToolError("case file does not exist: constant/polyMesh/boundary")
        patches = [_enrich_patch(item) for item in parse_boundary_file(read_text(boundary_path))]
        if not patches:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                diagnostics=[
                    {
                        "type": "parse_error",
                        "file": "constant/polyMesh/boundary",
                        "message": "no mesh patches could be parsed",
                    }
                ],
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={"patches": patches, "patch_names": [p["name"] for p in patches]},
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def sort_poly_mesh_boundary_by_start_face(case_path: str | Path, *, action_id: str | None = None) -> MCPResult:
    tool_name = "sort_poly_mesh_boundary_by_start_face"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        boundary_path = find_mesh_boundary_file(root)
        if boundary_path is None:
            raise ToolError("case file does not exist: constant/polyMesh/boundary")
        if boundary_path.suffix == ".gz":
            raise ToolError("cannot rewrite compressed boundary.gz; decompress it before sorting")
        text = read_text(boundary_path)
        blocks = _boundary_patch_blocks(text)
        if not blocks:
            raise ToolError("no mesh patch blocks could be parsed from constant/polyMesh/boundary")
        ordered = [_patch_summary(block) for block in blocks]
        if any(item["startFace"] is None for item in ordered):
            raise ToolError("all mesh patches must have numeric startFace entries before sorting")
        sorted_blocks = sorted(blocks, key=lambda block: int(_patch_summary(block)["startFace"]))
        sorted_order = [_patch_summary(block) for block in sorted_blocks]
        changed = [item["name"] for item in ordered] != [item["name"] for item in sorted_order]
        if changed:
            boundary_path.with_suffix(boundary_path.suffix + ".bak").write_text(text, encoding="utf-8")
            new_text = _replace_patch_block_sequence(text, blocks, sorted_blocks)
            boundary_path.write_text(new_text, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": _relative_boundary_path(root, boundary_path),
                "changed": changed,
                "original_order": ordered,
                "sorted_order": sorted_order,
                "backup_path": str(boundary_path.with_suffix(boundary_path.suffix + ".bak")) if changed else None,
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def _boundary_patch_blocks(text: str) -> list[FoamBlock]:
    blocks: list[FoamBlock] = []
    index = 0
    while index < len(text):
        match = re.search(r"(?m)^([ \t]*)([A-Za-z_][\w.\-]*)\s*\{", text[index:])
        if not match:
            break
        name = match.group(2)
        absolute_start = index + match.start(2)
        block = find_named_block(text[absolute_start:], name)
        if block is None:
            index = absolute_start + len(name)
            continue
        absolute_block = FoamBlock(
            name=block.name,
            body=block.body,
            start=absolute_start + block.start,
            end=absolute_start + block.end,
        )
        if name != "FoamFile":
            blocks.append(absolute_block)
        index = absolute_block.end
    return blocks


def _enrich_patch(patch: dict[str, str | int | None]) -> dict[str, str | int | bool | None]:
    patch_type = str(patch.get("type") or "")
    enriched: dict[str, str | int | bool | None] = dict(patch)
    enriched["is_constraint_patch"] = is_constraint_patch_type(patch_type)
    for key in ("neighbourPatch", "nonOverlapPatch", "transform", "inGroups"):
        if key not in enriched:
            value = patch.get(key)
            if value is not None:
                enriched[key] = value
    return enriched


def _patch_summary(block: FoamBlock) -> dict[str, str | int | None]:
    n_faces = primitive_entry(block.body, "nFaces")
    start_face = primitive_entry(block.body, "startFace")
    return {
        "name": block.name,
        "nFaces": int(n_faces) if n_faces and n_faces.isdigit() else None,
        "startFace": int(start_face) if start_face and start_face.isdigit() else None,
    }


def _replace_patch_block_sequence(text: str, original_blocks: list[FoamBlock], sorted_blocks: list[FoamBlock]) -> str:
    first = original_blocks[0]
    last = original_blocks[-1]
    indent = _line_indent(text, first.start)
    pieces = []
    for block in sorted_blocks:
        snippet = text[block.start : block.end].strip("\n")
        pieces.append(indent + snippet)
    replacement = "\n".join(pieces)
    return text[: _line_start(text, first.start)] + replacement + text[last.end :]


def _line_start(text: str, index: int) -> int:
    return text.rfind("\n", 0, index) + 1


def _line_indent(text: str, index: int) -> str:
    line_start = _line_start(text, index)
    return text[line_start:index]


def _relative_boundary_path(root: Path, boundary_path: Path) -> str:
    try:
        return boundary_path.relative_to(root).as_posix()
    except ValueError:
        return str(boundary_path)
