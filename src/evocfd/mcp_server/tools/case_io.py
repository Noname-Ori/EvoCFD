from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from evocfd.contracts import MCPResult

from .common import ToolError, read_text, resolve_case_path, resolve_relative_case_file
from .field_includes import (
    case_local_include_graph,
    expand_local_includes,
    field_local_include_graph,
    local_include_dependencies,
)
from .foam_dict import dictionary_macro_graph

PROTECTED_RELATIVE_PREFIXES = (
    "constant/polyMesh/",
    "polyMesh/",
    "constant/faMesh/",
    "constant/finite-area/faMesh/",
)
PRE_WRITE_BLOCKING_DIAGNOSTIC_TYPES = {
    "dictionary_text_encoding_risk",
    "dictionary_brace_mismatch",
    "dictionary_anonymous_nested_block",
    "dictionary_block_path_literal",
    "dictionary_redundant_nested_block",
    "dictionary_line_continuation_artifact",
    "dictionary_json_syntax_artifact",
    "dictionary_unquoted_regex_key",
    "dictionary_regex_key_outside_fvsolution_risk",
    "fvschemes_lust_missing_grad_argument",
    "fvschemes_lust_missing_gauss_convection",
    "fvschemes_scheme_value_quoted_string",
    "fvschemes_scheme_entry_outside_scheme_dict",
    "fvschemes_scheme_entry_written_as_block",
    "boundary_field_anonymous_nested_patch_body",
    "thermophysical_thermotype_missing",
    "thermophysical_thermotype_duplicate",
    "thermophysical_thermotype_entry_missing",
}


def inspect_case(case_path: str | Path, *, action_id: str | None = None) -> MCPResult:
    tool_name = "inspect_case"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        time_dirs = sorted(
            [p.name for p in root.iterdir() if p.is_dir() and _looks_like_time_dir(p.name)],
            key=_time_sort_key,
        )
        system_files = _names(root / "system")
        constant_files = _names(root / "constant")
        zero_files = _names(root / "0")
        artifacts = {
            "case_path": str(root),
            "has_system": (root / "system").is_dir(),
            "has_constant": (root / "constant").is_dir(),
            "has_zero": (root / "0").is_dir(),
            "has_mesh_boundary": (root / "constant" / "polyMesh" / "boundary").is_file(),
            "time_directories": time_dirs,
            "system_files": system_files,
            "constant_files": constant_files,
            "zero_files": zero_files,
            "local_include_graph": case_local_include_graph(root),
            "field_include_graph": field_local_include_graph(root / "0"),
        }
        return MCPResult(action_id=action_id, tool_name=tool_name, status="success", artifacts=artifacts)
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def read_openfoam_file(
    case_path: str | Path,
    relative_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "read_openfoam_file"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        target, resolved_rel, resolution_note = _resolve_read_target(case_path, relative_path)
        content = read_text(target)
        root = resolve_case_path(case_path)
        include_dependencies = local_include_dependencies(target, case_root=root, text=content)
        expanded_content_preview = None
        if include_dependencies:
            expanded_content_preview = expand_local_includes(target, content, case_root=root)[:6000]
        effective_content = expand_local_includes(target, content, case_root=root) if include_dependencies else content
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "relative_path": str(relative_path),
                "resolved_relative_path": resolved_rel,
                "resolution_note": resolution_note,
                "content": content,
                "include_dependencies": include_dependencies,
                "expanded_content_preview": expanded_content_preview,
                "macro_graph": dictionary_macro_graph(effective_content),
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def write_openfoam_file(
    case_path: str | Path,
    relative_path: str | Path,
    content: str,
    *,
    allow_protected: bool = False,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "write_openfoam_file"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        rel = Path(relative_path).as_posix()
        if not allow_protected and rel.startswith(PROTECTED_RELATIVE_PREFIXES):
            raise ToolError(f"refusing to write protected mesh path: {rel}")
        target = resolve_relative_case_file(case_path, relative_path, must_exist=False)
        from .validation import validate_openfoam_file_content

        validation = validate_openfoam_file_content(case_path, rel, content)
        blocking_diagnostics = [
            diagnostic
            for diagnostic in validation.diagnostics
            if diagnostic.get("type") in PRE_WRITE_BLOCKING_DIAGNOSTIC_TYPES
        ]
        if blocking_diagnostics:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                artifacts={
                    "relative_path": rel,
                    "target_path": str(target),
                    "validation": validation.artifacts,
                },
                diagnostics=[
                    {
                        **diagnostic,
                        "type": f"pre_write_{diagnostic.get('type', 'validation_failed')}",
                    }
                    for diagnostic in blocking_diagnostics
                ],
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        backup_path = None
        if target.exists():
            backup_path = target.with_name(f"{target.name}.bak")
            backup_path.write_text(read_text(target), encoding="utf-8")
        target.write_text(content, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "relative_path": rel,
                "target_path": str(target),
                "bytes_written": len(content.encode("utf-8")),
                "backup_path": str(backup_path) if backup_path else None,
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def _names(path: Path) -> list[str]:
    if not path.is_dir():
        return []
    return sorted(item.name for item in path.iterdir())


def _resolve_read_target(case_path: str | Path, relative_path: str | Path) -> tuple[Path, str, str | None]:
    try:
        target = resolve_relative_case_file(case_path, relative_path)
        return target, Path(relative_path).as_posix(), None
    except ToolError as exc:
        rel = Path(relative_path).as_posix()
        if not rel.startswith("include/"):
            raise exc
        field_include_rel = Path("0") / rel
        try:
            target = resolve_relative_case_file(case_path, field_include_rel)
        except ToolError:
            raise exc
        return (
            target,
            field_include_rel.as_posix(),
            "resolved field-local include path include/... to 0/include/...",
        )


def _looks_like_time_dir(name: str) -> bool:
    if name == "constant":
        return False
    try:
        float(name)
    except ValueError:
        return False
    return True


def _time_sort_key(value: str) -> tuple[float, str]:
    return (float(value), value)
