from __future__ import annotations

import hashlib
from pathlib import Path
import re
from uuid import uuid4

from evocfd.contracts import MCPResult

from .boundary_semantics import field_uses_set_constraint_types, is_constraint_patch_type
from .common import ToolError, find_mesh_boundary_file, read_text, resolve_case_path, resolve_relative_case_file
from .foam_dict import (
    find_named_block,
    named_blocks,
    patch_boundary_field_block,
    parse_boundary_file,
    primitive_entry,
    primitive_entries,
    remove_boundary_patch_block as remove_boundary_patch_block_text,
    remove_boundary_patch_entry as remove_boundary_patch_entry_text,
    remove_named_block,
    replace_or_add_dictionary_entry,
    replace_named_block_body,
    strip_redundant_named_block_body,
)
from .field_includes import local_include_dependencies
from .field_dimension_contracts import has_perfect_gas_thermo, pressure_dimension_family, uniform_scalar_internal_field
from .thermophysical_contracts import (
    perfect_gas_sensible_internal_energy_for_temperature,
    perfect_gas_sensible_internal_energy_mismatch,
    perfect_gas_sensible_internal_energy_state,
)
from .thermophysical_contracts import UNIVERSAL_GAS_CONSTANT_BY_KMOL
from .validation import validate_openfoam_file_content

PROTECTED_RELATIVE_PREFIXES = ("constant/polyMesh/", "polyMesh/")

OPENFOAM2406_POROSITY_MODELS = {
    "DarcyForchheimer",
    "fixedCoeff",
    "powerLaw",
    "powerLawLopesdaCosta",
    "solidification",
}

PRESSURE_REFERENCE_BLOCKS = ("SIMPLE", "PIMPLE", "PISO")


def lock_solver_application(
    case_path: str | Path,
    solver: str,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Pin system/controlDict application to the already selected solver."""

    tool_name = "lock_solver_application"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        solver_name = str(solver).strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", solver_name):
            raise ToolError(f"solver must be an OpenFOAM application word, got: {solver!r}")
        target = _editable_file(case_path, "system/controlDict", must_exist=True)
        before = read_text(target)
        current = primitive_entry(before, "application")
        after = replace_or_add_dictionary_entry(before, "application", solver_name)
        if after == before:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "target_path": str(target),
                    "relative_path": "system/controlDict",
                    "changed": False,
                    "locked_solver": solver_name,
                    "previous_application": current,
                },
                diagnostics=[{"type": "no_change", "message": "controlDict application already matches locked solver."}],
            )
        validation = _validate_patched_content(action_id, tool_name, case_path, "system/controlDict", after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        result = _patch_result(action_id, tool_name, target, before, after, backup)
        return result.model_copy(
            update={
                "artifacts": {
                    **result.artifacts,
                    "locked_solver": solver_name,
                    "previous_application": current,
                    "changed": True,
                }
            }
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_control_dict_duplicate_entries(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Remove shadowed duplicate top-level runtime entries from system/controlDict.

    The last top-level primitive entry is the effective OpenFOAM value. This tool
    preserves that effective value and deletes earlier duplicates so later
    patches cannot be silently shadowed.
    """

    tool_name = "normalize_control_dict_duplicate_entries"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        target = _editable_file(case_path, "system/controlDict", must_exist=True)
        before = read_text(target)
        after, removed = _normalize_duplicate_top_level_primitives(
            before,
            keys={
                "application",
                "startFrom",
                "startTime",
                "stopAt",
                "endTime",
                "deltaT",
                "writeControl",
                "writeInterval",
                "purgeWrite",
                "adjustTimeStep",
                "maxCo",
                "maxDeltaT",
            },
        )
        if after == before:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "removed_entries": []},
                diagnostics=[{"type": "no_change", "message": "system/controlDict has no duplicate runtime entries."}],
            )
        validation = _validate_patched_content(action_id, tool_name, case_path, "system/controlDict", after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        result = _patch_result(action_id, tool_name, target, before, after, backup)
        return result.model_copy(
            update={
                "artifacts": {
                    **result.artifacts,
                    "changed": True,
                    "removed_entries": removed,
                }
            }
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def ensure_pressure_reference_cell(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Place pRefCell/pRefValue inside pressure-control blocks when OpenFOAM needs a pressure reference."""

    tool_name = "ensure_pressure_reference_cell"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        target = _editable_file(case_path, "system/fvSolution", must_exist=True)
        before = read_text(target)
        after = before
        top_entries = _top_level_primitive_entries(before)
        top_ref_cell = top_entries.get("pRefCell")
        top_ref_point = top_entries.get("pRefPoint")
        top_ref_value = top_entries.get("pRefValue")
        changed_blocks: list[dict[str, object]] = []
        for block_name in PRESSURE_REFERENCE_BLOCKS:
            block = find_named_block(after, block_name)
            if not block:
                continue
            body = block.body
            entries = _top_level_primitive_entries(body)
            changed_entries: list[str] = []
            if not entries.get("pRefCell") and not entries.get("pRefPoint"):
                if top_ref_point:
                    body = _prepend_top_level_primitive_entry(body, "pRefPoint", top_ref_point)
                    changed_entries.append("pRefPoint")
                else:
                    body = _prepend_top_level_primitive_entry(body, "pRefCell", top_ref_cell or "0")
                    changed_entries.append("pRefCell")
            if not entries.get("pRefValue"):
                body = _prepend_top_level_primitive_entry(
                    body,
                    "pRefValue",
                    top_ref_value or _infer_pressure_reference_value(case_path),
                )
                changed_entries.append("pRefValue")
            if changed_entries:
                after = replace_named_block_body(after, block_name, body)
                changed_blocks.append({"block_name": block_name, "changed_entries": changed_entries})
        if changed_blocks:
            for key in ("pRefCell", "pRefPoint", "pRefValue"):
                after = _remove_top_level_primitive_entry(after, key)
        if after == before:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "changed_blocks": []},
                diagnostics=[{"type": "no_change", "message": "pressure reference entries are already block-local."}],
            )
        validation = _validate_patched_content(action_id, tool_name, case_path, "system/fvSolution", after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        result = _patch_result(action_id, tool_name, target, before, after, backup)
        return result.model_copy(
            update={
                "artifacts": {
                    **result.artifacts,
                    "changed": True,
                    "changed_blocks": changed_blocks,
                }
            }
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_fvsolution_relaxation_factors_alias(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Expand relaxationFactors aliases that point at relaxationFactors-* blocks."""

    tool_name = "normalize_fvsolution_relaxation_factors_alias"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        target = _editable_file(case_path, "system/fvSolution", must_exist=True)
        before = read_text(target)
        after, normalized_alias = _normalize_relaxation_factors_alias_text(before)
        if after == before:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "normalized_alias": None},
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": "system/fvSolution has no active relaxationFactors alias requiring expansion.",
                    }
                ],
            )
        validation = _validate_patched_content(action_id, tool_name, case_path, "system/fvSolution", after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        result = _patch_result(action_id, tool_name, target, before, after, backup)
        return result.model_copy(
            update={
                "artifacts": {
                    **result.artifacts,
                    "changed": True,
                    "normalized_alias": normalized_alias,
                }
            }
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_turbulence_model_names(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Normalize unambiguous prose/hyphen turbulence model aliases to OpenFOAM model words."""

    tool_name = "normalize_turbulence_model_names"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = Path(case_path)
        candidate_paths = [
            path
            for path in sorted((root / "constant").glob("turbulenceProperties*"))
            if path.is_file() and not path.name.endswith(".bak")
        ]
        candidate_paths.extend(
            path
            for path in sorted((root / "constant").glob("momentumTransport*"))
            if path.is_file() and not path.name.endswith(".bak")
        )
        changed_files: list[dict[str, object]] = []
        normalized_entries: list[dict[str, object]] = []
        backups: list[str] = []
        for target in candidate_paths:
            relative_path = target.relative_to(root).as_posix()
            before = read_text(target)
            after, entries = _normalize_turbulence_model_text(before)
            if after == before:
                continue
            validation = _validate_patched_content(action_id, tool_name, case_path, relative_path, after)
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                }
            )
            normalized_entries.extend({"relative_path": relative_path, **entry} for entry in entries)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_entries": normalized_entries,
                "normalized_entry_count": len(normalized_entries),
            },
            diagnostics=[]
            if changed_files
            else [{"type": "no_change", "message": "No unambiguous turbulence model aliases were found."}],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_const_transport_viscosity(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Repair non-positive const transport mu when air-like evidence makes the value deterministic."""

    tool_name = "normalize_const_transport_viscosity"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = Path(case_path)
        target = _editable_file(root, "constant/thermophysicalProperties", must_exist=True)
        before = read_text(target)
        suggested_mu = _suggest_air_like_const_transport_mu(before)
        if suggested_mu is None:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                diagnostics=[
                    {
                        "type": "thermophysical_const_transport_mu_not_inferable",
                        "severity": "fatal",
                        "file": "constant/thermophysicalProperties",
                        "location": "mixture/transport/mu",
                        "message": (
                            "Non-positive const transport mu was found, but the gas constants are not "
                            "air-like enough to choose a deterministic viscosity."
                        ),
                        "evidence": {
                            "recommended_tools": ["read_openfoam_file", "patch_dictionary_entry"],
                            "do_not_guess_value": True,
                        },
                    }
                ],
            )
        after, changed = _replace_const_transport_mu(before, suggested_mu)
        if not changed:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "suggested_mu": suggested_mu},
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": "constant/thermophysicalProperties has no non-positive const transport mu to repair.",
                    }
                ],
            )
        validation = _validate_patched_content(action_id, tool_name, root, "constant/thermophysicalProperties", after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        result = _patch_result(action_id, tool_name, target, before, after, backup)
        return result.model_copy(
            update={
                "artifacts": {
                    **result.artifacts,
                    "changed": True,
                    "patched_entry": "mixture/transport/mu",
                    "new_mu": suggested_mu,
                    "value_basis": "air_like_perfect_gas_molWeight_and_Cp",
                }
            }
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def set_laminar_turbulence_for_compressible_smoke(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Switch rhoCentralFoam thermophysical smoke cases from RAS/LES to laminar after runtime evidence."""

    tool_name = "set_laminar_turbulence_for_compressible_smoke"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = Path(case_path)
        control = _editable_file(root, "system/controlDict", must_exist=True)
        application = primitive_entry(read_text(control), "application")
        if application != "rhoCentralFoam":
            raise ToolError("laminar smoke turbulence switch is limited to rhoCentralFoam cases")
        if not (root / "constant" / "thermophysicalProperties").is_file():
            raise ToolError("laminar smoke turbulence switch requires a thermophysicalProperties file")
        target = _editable_file(root, "constant/turbulenceProperties", must_exist=True)
        before = read_text(target)
        simulation_type = primitive_entry(before, "simulationType")
        if simulation_type == "laminar":
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "previous_simulation_type": simulation_type},
                diagnostics=[{"type": "no_change", "message": "turbulenceProperties is already laminar."}],
            )
        if simulation_type not in {"RAS", "LES"} and not (find_named_block(before, "RAS") or find_named_block(before, "LES")):
            raise ToolError("turbulenceProperties does not contain a RAS/LES configuration to switch")
        after = replace_or_add_dictionary_entry(before, "simulationType", "laminar")
        after = remove_named_block(after, "RAS")
        after = remove_named_block(after, "LES")
        validation = _validate_patched_content(action_id, tool_name, root, "constant/turbulenceProperties", after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        result = _patch_result(action_id, tool_name, target, before, after, backup)
        return result.model_copy(
            update={
                "artifacts": {
                    **result.artifacts,
                    "changed": True,
                    "previous_simulation_type": simulation_type,
                    "new_simulation_type": "laminar",
                    "scope": "rhoCentralFoam thermophysical smoke run",
                }
            }
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def patch_dictionary_entry(
    case_path: str | Path,
    relative_path: str | Path,
    key: str,
    value: str,
    *,
    validation_locations: set[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "patch_dictionary_entry"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        target = _editable_file(case_path, relative_path, must_exist=True)
        patched_key = _normalize_patch_entry_key(Path(relative_path).as_posix(), key)
        primitive_value = _normalize_patch_primitive_value(value)
        before = read_text(target)
        after = replace_or_add_dictionary_entry(before, patched_key, primitive_value)
        validation = _validate_patched_content(
            action_id,
            tool_name,
            case_path,
            relative_path,
            after,
            relevant_locations=validation_locations,
        )
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        return _patch_result(action_id, tool_name, target, before, after, backup)
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def _normalize_patch_primitive_value(value: str) -> str:
    normalized = str(value).strip()
    stripped = normalized.rstrip(";").strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        return normalized
    if "\n" in stripped or "\r" in stripped:
        raise ToolError("patch_dictionary_entry value must be a single primitive value; use block or boundary tools for multi-line content")
    if ";" in stripped:
        raise ToolError("patch_dictionary_entry value must not contain embedded semicolons")
    return stripped


def patch_dictionary_block(
    case_path: str | Path,
    relative_path: str | Path,
    block_name: str,
    block_body: str,
    *,
    replace_block: bool = False,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "patch_dictionary_block"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        target = _editable_file(case_path, relative_path, must_exist=True)
        before = read_text(target)
        after = _patch_dictionary_block_text(
            Path(relative_path).as_posix(),
            before,
            block_name,
            block_body,
            replace_block=replace_block,
        )
        validation = _validate_patched_content(action_id, tool_name, case_path, relative_path, after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        return _patch_result(action_id, tool_name, target, before, after, backup)
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def _patch_dictionary_block_text(
    relative_path: str,
    before: str,
    block_name: str,
    block_body: str,
    *,
    replace_block: bool = False,
) -> str:
    if not replace_block and _should_merge_fvschemes_block(relative_path, block_name):
        body = strip_redundant_named_block_body(block_name, block_body)
        entries = primitive_entries(body)
        if entries:
            after = before
            for key, value in entries.items():
                after = replace_or_add_dictionary_entry(after, f"{block_name}/{key}", value)
            return after
    return replace_named_block_body(before, block_name, block_body)


def _should_merge_fvschemes_block(relative_path: str, block_name: str) -> bool:
    path = str(relative_path).replace("\\", "/")
    if path != "system/fvSchemes":
        return False
    if "/" in str(block_name):
        return False
    return str(block_name).strip() in {
        "ddtSchemes",
        "gradSchemes",
        "divSchemes",
        "laplacianSchemes",
        "interpolationSchemes",
        "snGradSchemes",
        "fluxRequired",
    }


def remove_dictionary_block(
    case_path: str | Path,
    relative_path: str | Path,
    block_name: str,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "remove_dictionary_block"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        target = _editable_file(case_path, relative_path, must_exist=True)
        before = read_text(target)
        after = remove_named_block(before, block_name)
        validation = _validate_patched_content(action_id, tool_name, case_path, relative_path, after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        return _patch_result(action_id, tool_name, target, before, after, backup)
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def remove_missing_zone_fvoptions(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Remove fvOptions blocks that select cellZones absent from the mesh.

    The tool is intentionally narrow: it only removes direct fvOptions blocks
    in system/fvOptions or constant/fvOptions with selectionMode cellZone and a
    cellZone name not present in constant/polyMesh/cellZones. It never edits
    mesh files or guesses replacement zones.
    """

    tool_name = "remove_missing_zone_fvoptions"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        candidate_targets = [
            ("system/fvOptions", _editable_file(case_path, "system/fvOptions", must_exist=False)),
            ("constant/fvOptions", _editable_file(case_path, "constant/fvOptions", must_exist=False)),
        ]
        root = candidate_targets[0][1].parents[1]
        available_zones = _cell_zone_names(root)
        processed_files: list[str] = []
        changed_files: list[dict[str, object]] = []
        removed_all: list[dict[str, str]] = []
        backups: list[str] = []
        for relative_path, target in candidate_targets:
            if not target.is_file():
                continue
            processed_files.append(relative_path)
            before = read_text(target)
            remove_blocks: list[dict[str, str]] = []
            for block in named_blocks(before):
                if block.name == "FoamFile":
                    continue
                selection_mode = primitive_entry(block.body, "selectionMode")
                cell_zone = primitive_entry(block.body, "cellZone")
                if selection_mode != "cellZone" or not cell_zone:
                    continue
                if cell_zone in available_zones:
                    continue
                remove_blocks.append(
                    {
                        "relative_path": relative_path,
                        "block_name": block.name,
                        "cellZone": cell_zone,
                    }
                )
            if not remove_blocks:
                continue
            after = before
            for item in remove_blocks:
                after = remove_named_block(after, item["block_name"])
            validation = _validate_patched_content(action_id, tool_name, case_path, relative_path, after)
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            removed_all.extend(remove_blocks)
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                    "removed_count": len(remove_blocks),
                }
            )
        if not removed_all:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "processed_files": processed_files,
                    "changed": False,
                    "removed_blocks": [],
                    "removed_count": 0,
                    "available_cell_zones": sorted(available_zones),
                },
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": "No fvOptions cellZone block references a missing mesh cellZone.",
                    }
                ],
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": True,
                "changed_files": changed_files,
                "backup_paths": backups,
                "processed_files": processed_files,
                "removed_blocks": removed_all,
                "removed_count": len(removed_all),
                "available_cell_zones": sorted(available_zones),
            },
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def remove_stale_refinement_level_files(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Move stale dynamicRefineFvMesh cellLevel/pointLevel files aside.

    This tool is intentionally narrow. It only touches constant/polyMesh/cellLevel
    and constant/polyMesh/pointLevel when their declared list length differs from
    the current mesh cell/point count. Matching files are preserved.
    """

    tool_name = "remove_stale_refinement_level_files"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        boundary_path = find_mesh_boundary_file(root)
        poly_mesh = boundary_path.parent if boundary_path else root / "constant" / "polyMesh"
        if not poly_mesh.is_dir():
            raise ToolError("constant/polyMesh directory is missing")
        candidates = _stale_refinement_level_file_candidates(root, poly_mesh)
        if not candidates:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "removed_files": [], "removed_count": 0},
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": "No stale cellLevel or pointLevel file with mismatched mesh counts was found.",
                    }
                ],
            )
        removed: list[dict[str, object]] = []
        for item in candidates:
            target = Path(str(item["path"]))
            backup = _next_backup_path(target)
            before = read_text(target)
            target.rename(backup)
            removed.append(
                {
                    "relative_path": target.relative_to(root).as_posix(),
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "level_count": item["level_count"],
                    "expected_count": item["expected_count"],
                    "expected_count_source": item["expected_count_source"],
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": True,
                "removed_files": removed,
                "removed_count": len(removed),
                "backup_paths": [str(item["backup_path"]) for item in removed],
            },
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def remove_orphan_initial_field_files(
    case_path: str | Path,
    field_paths: list[str],
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Move statically proven orphan 0/ field files aside.

    The validator supplies exact 0/ field paths. This tool refuses mesh files,
    directories, non-0 paths, backups, and ambiguous path traversal.
    """

    tool_name = "remove_orphan_initial_field_files"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        normalized_paths = _normalize_orphan_initial_field_paths(field_paths)
        removed: list[dict[str, object]] = []
        missing: list[str] = []
        for rel in normalized_paths:
            target = resolve_relative_case_file(root, rel, must_exist=False)
            if not target.is_file():
                missing.append(rel)
                continue
            before = read_text(target)
            backup = _next_backup_path(target)
            target.rename(backup)
            removed.append(
                {
                    "relative_path": rel,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                }
            )
        if not removed:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "changed": False,
                    "removed_files": [],
                    "removed_count": 0,
                    "missing_files": missing,
                },
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": "No requested orphan initial field files were present.",
                    }
                ],
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": True,
                "removed_files": removed,
                "removed_count": len(removed),
                "backup_paths": [str(item["backup_path"]) for item in removed],
                "missing_files": missing,
            },
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def _normalize_orphan_initial_field_paths(field_paths: list[str]) -> list[str]:
    if not field_paths:
        raise ToolError("field_paths must name at least one statically proven orphan 0/ field")
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in field_paths:
        rel = Path(str(raw).strip()).as_posix()
        parts = Path(rel).parts
        if not rel.startswith("0/") or len(parts) != 2:
            raise ToolError(f"orphan initial field path must be a direct 0/ file, got: {raw!r}")
        if any(part in {"", ".", ".."} for part in parts):
            raise ToolError(f"orphan initial field path must not contain traversal, got: {raw!r}")
        name = parts[-1]
        if name.endswith(".bak") or ".bak" in name:
            raise ToolError(f"refusing to remove backup field path: {raw!r}")
        if rel not in seen:
            seen.add(rel)
            normalized.append(rel)
    return normalized


def _stale_refinement_level_file_candidates(root: Path, poly_mesh: Path) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []
    point_level = poly_mesh / "pointLevel"
    if point_level.is_file():
        level_count = _foam_label_list_declared_count(point_level)
        point_count = _foam_label_list_declared_count(poly_mesh / "points")
        if level_count is not None and point_count is not None and level_count != point_count:
            candidates.append(
                {
                    "path": point_level,
                    "level_count": level_count,
                    "expected_count": point_count,
                    "expected_count_source": "constant/polyMesh/points",
                }
            )
    cell_level = poly_mesh / "cellLevel"
    if cell_level.is_file():
        level_count = _foam_label_list_declared_count(cell_level)
        cell_count = _poly_mesh_cell_count(poly_mesh)
        if level_count is not None and cell_count is not None and level_count != cell_count:
            candidates.append(
                {
                    "path": cell_level,
                    "level_count": level_count,
                    "expected_count": cell_count,
                    "expected_count_source": "constant/polyMesh/owner+neighbour",
                }
            )
    return candidates


def _foam_label_list_declared_count(path: Path) -> int | None:
    if not path.is_file():
        return None
    match = re.search(r"(?:^|[;}\n])\s*(\d+)\s*\(", _strip_comments(read_text(path)))
    if not match:
        return None
    return int(match.group(1))


def _poly_mesh_cell_count(poly_mesh: Path) -> int | None:
    maxima: list[int] = []
    for name in ("owner", "neighbour"):
        value = _foam_label_list_max_value(poly_mesh / name)
        if value is not None:
            maxima.append(value)
    return max(maxima) + 1 if maxima else None


def _foam_label_list_max_value(path: Path) -> int | None:
    if not path.is_file():
        return None
    text = _strip_comments(read_text(path))
    start = text.find("(")
    end = text.rfind(")")
    if start < 0 or end <= start:
        return None
    values = [int(match.group(0)) for match in re.finditer(r"\b\d+\b", text[start + 1 : end])]
    return max(values) if values else None


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return re.sub(r"//.*", "", text)


def _next_backup_path(target: Path) -> Path:
    candidate = target.with_name(f"{target.name}.bak")
    if not candidate.exists():
        return candidate
    counter = 1
    while True:
        next_candidate = target.with_name(f"{target.name}.bak{counter}")
        if not next_candidate.exists():
            return next_candidate
        counter += 1


def remove_dictionary_include(
    case_path: str | Path,
    relative_path: str | Path,
    include_name: str,
    *,
    block_name: str | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Remove an exact local #include directive, optionally within one named block."""

    tool_name = "remove_dictionary_include"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        normalized_include = str(include_name).strip().replace("\\", "/")
        if not normalized_include or any(part == ".." for part in Path(normalized_include).parts):
            raise ToolError("include_name must be a non-empty case-local include path")
        target = _editable_file(case_path, relative_path, must_exist=True)
        before = read_text(target)
        scope_start = 0
        scope_end = len(before)
        if block_name:
            block = find_named_block(before, block_name)
            if block is None:
                return MCPResult(
                    action_id=action_id,
                    tool_name=tool_name,
                    status="skipped",
                    diagnostics=[{"type": "dictionary_block_not_found", "block_name": block_name}],
                )
            open_brace = before.find("{", block.start, block.end)
            scope_start = open_brace + 1
            scope_end = block.end - 1
        scoped = before[scope_start:scope_end]
        pattern = re.compile(
            rf'(?m)^[ \t]*#include[ \t]+"{re.escape(normalized_include)}"[ \t]*(?://[^\r\n]*)?(?:\r?\n|$)'
        )
        after_scoped, removed_count = pattern.subn("", scoped)
        if removed_count == 0:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="skipped",
                artifacts={"target_path": str(target), "include_name": normalized_include},
                diagnostics=[{"type": "dictionary_include_not_found", "include_name": normalized_include}],
            )
        after = before[:scope_start] + after_scoped + before[scope_end:]
        validation = _validate_patched_content(action_id, tool_name, case_path, relative_path, after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        result = _patch_result(action_id, tool_name, target, before, after, backup)
        return result.model_copy(
            update={
                "artifacts": {
                    **result.artifacts,
                    "include_name": normalized_include,
                    "block_name": block_name,
                    "removed_count": removed_count,
                }
            }
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def patch_boundary_field(
    case_path: str | Path,
    field_relative_path: str | Path,
    patch_name: str,
    patch_body: str,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "patch_boundary_field"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        if not isinstance(patch_body, str):
            raise ToolError("patch_body must be an OpenFOAM patch body string")
        target = _editable_file(case_path, field_relative_path, must_exist=True)
        before = read_text(target)
        _reject_explicit_constraint_patch_with_set_constraint_types(case_path, before, patch_name)
        after = patch_boundary_field_block(before, patch_name, patch_body)
        validation = _validate_patched_content(
            action_id,
            tool_name,
            case_path,
            field_relative_path,
            after,
            relevant_locations={f"boundaryField/{patch_name}"},
        )
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        return _patch_result(action_id, tool_name, target, before, after, backup)
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def _reject_explicit_constraint_patch_with_set_constraint_types(
    case_path: str | Path,
    field_text: str,
    patch_name: str,
) -> None:
    if not field_uses_set_constraint_types(field_text):
        return
    boundary_path = find_mesh_boundary_file(Path(case_path))
    if boundary_path is None:
        return
    mesh_patches = parse_boundary_file(read_text(boundary_path))
    mesh_types = {str(item["name"]): str(item.get("type") or "") for item in mesh_patches}
    mesh_patch_type = mesh_types.get(str(patch_name))
    if not is_constraint_patch_type(mesh_patch_type):
        return
    raise ToolError(
        "refusing to patch explicit boundaryField block for constraint patch "
        f"{patch_name!r} because the field includes caseDicts/setConstraintTypes; "
        "remove duplicate explicit constraint blocks instead of adding or rewriting them"
    )


def remove_boundary_patch_entry(
    case_path: str | Path,
    field_relative_path: str | Path,
    patch_name: str,
    entry_name: str,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "remove_boundary_patch_entry"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        target = _editable_file(case_path, field_relative_path, must_exist=True)
        before = read_text(target)
        after = remove_boundary_patch_entry_text(before, patch_name, entry_name)
        validation = _validate_patched_content(
            action_id,
            tool_name,
            case_path,
            field_relative_path,
            after,
            relevant_locations={f"boundaryField/{patch_name}"},
        )
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        return _patch_result(action_id, tool_name, target, before, after, backup)
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def remove_boundary_patch_block(
    case_path: str | Path,
    field_relative_path: str | Path,
    patch_name: str,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "remove_boundary_patch_block"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        target = _editable_file(case_path, field_relative_path, must_exist=True)
        before = read_text(target)
        after = remove_boundary_patch_block_text(before, patch_name)
        validation = _validate_patched_content(
            action_id,
            tool_name,
            case_path,
            field_relative_path,
            after,
            relevant_locations={f"boundaryField/{patch_name}"},
        )
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        return _patch_result(action_id, tool_name, target, before, after, backup)
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_boundary_field_nested_patch_bodies(
    case_path: str | Path,
    *,
    field_paths: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Flatten anonymous nested dictionaries at the start of boundary patches.

    This repairs a narrow syntax artifact:

        patch { { type zeroGradient; } }

    becomes:

        patch { type zeroGradient; }

    It preserves the inner entries and does not invent or alter physical values.
    """

    tool_name = "normalize_boundary_field_nested_patch_bodies"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        targets = _boundary_field_targets(case_path, field_paths)
        changed_files: list[dict[str, object]] = []
        normalized_patches: list[dict[str, str]] = []
        backups: list[str] = []
        for relative_path, target in targets:
            before = read_text(target)
            after, patches = _flatten_anonymous_nested_patch_bodies(before)
            if after == before:
                continue
            validation = _validate_patched_content(
                action_id,
                tool_name,
                case_path,
                relative_path,
                after,
                relevant_locations=set(),
            )
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            normalized_patches.extend(
                {"relative_path": relative_path, "patch_name": patch_name}
                for patch_name in patches
            )
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                    "normalized_patch_count": len(patches),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_patches": normalized_patches,
                "normalized_patch_count": len(normalized_patches),
                "field_paths": [relative_path for relative_path, _target in targets],
            },
            diagnostics=[]
            if changed_files
            else [
                {
                    "type": "no_change",
                    "message": "No boundaryField patch starts with an anonymous nested dictionary.",
                }
            ],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_boundary_patch_required_values(
    case_path: str | Path,
    *,
    field_paths: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Fill required boundary values from existing same-field evidence only."""

    tool_name = "normalize_boundary_patch_required_values"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        targets = _boundary_field_targets(root, field_paths)
        changed_files: list[dict[str, object]] = []
        normalized_patches: list[dict[str, object]] = []
        backups: list[str] = []
        for relative_path, target in targets:
            before = read_text(target)
            after = before
            changed_locations: set[str] = set()
            for patch_name, patch_body, added_entries in _required_value_patch_updates(before, root):
                after = patch_boundary_field_block(after, patch_name, patch_body)
                changed_locations.add(f"boundaryField/{patch_name}")
                normalized_patches.append(
                    {
                        "relative_path": relative_path,
                        "patch_name": patch_name,
                        "added_entries": added_entries,
                    }
                )
            if after == before:
                continue
            validation = _validate_patched_content(
                action_id,
                tool_name,
                case_path,
                relative_path,
                after,
                relevant_locations=changed_locations,
            )
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                    "normalized_patch_count": len(changed_locations),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_patches": normalized_patches,
                "normalized_patch_count": len(normalized_patches),
                "field_paths": [relative_path for relative_path, _target in targets],
            },
            diagnostics=[]
            if changed_files
            else [
                {
                    "type": "no_change",
                    "message": "No boundary patch required value could be derived from same-field evidence.",
                }
            ],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_thermo_psi_boundary_fields(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Use the registered thermophysical psi object in compressible pressure boundary conditions."""

    tool_name = "normalize_thermo_psi_boundary_fields"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        if not _case_has_thermophysical_model(root):
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "changed_patches": []},
                diagnostics=[{"type": "no_change", "message": "No thermophysical model file was found."}],
            )
        target = _editable_file(root, "0/p", must_exist=False)
        if not target.is_file():
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "changed_patches": []},
                diagnostics=[{"type": "no_change", "message": "0/p is missing."}],
            )
        before = read_text(target)
        boundary = find_named_block(before, "boundaryField")
        if not boundary:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "changed_patches": []},
                diagnostics=[{"type": "no_change", "message": "0/p has no boundaryField block."}],
            )
        after = before
        changed_patches: list[str] = []
        for block in named_blocks(boundary.body):
            entries = primitive_entries(re.sub(r";\s*", ";\n", block.body))
            if entries.get("type") not in {"waveTransmissive", "totalPressure"}:
                continue
            if entries.get("psi") != "psi":
                continue
            new_body = re.sub(r"(?m)(^|[;\s])psi\s+psi\s*;", r"\1psi thermo:psi;", block.body)
            if new_body == block.body:
                new_body = replace_or_add_dictionary_entry(block.body, "psi", "thermo:psi")
            after = patch_boundary_field_block(after, block.name, new_body)
            changed_patches.append(block.name)
        if after == before:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "changed_patches": []},
                diagnostics=[{"type": "no_change", "message": "No pressure boundary psi entries needed normalization."}],
            )
        validation = _validate_patched_content(action_id, tool_name, root, "0/p", after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        result = _patch_result(action_id, tool_name, target, before, after, backup)
        return result.model_copy(
            update={
                "artifacts": {
                    **result.artifacts,
                    "changed": True,
                    "changed_patches": changed_patches,
                    "normalized_entry": "psi thermo:psi",
                }
            }
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


BOUNDARY_PATCH_TYPE_SHORTHAND_WORDS = {
    "calculated",
    "empty",
    "fixedValue",
    "freestream",
    "freestreamPressure",
    "freestreamVelocity",
    "inletOutlet",
    "noSlip",
    "pressureInletOutletVelocity",
    "slip",
    "symmetry",
    "symmetryPlane",
    "totalPressure",
    "totalTemperature",
    "wedge",
    "waveTransmissive",
    "zeroGradient",
}


def normalize_boundary_patch_type_shorthand(
    case_path: str | Path,
    field_paths: list[str] | None = None,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Convert patch bodies like `{ fixedValue; value ...; }` into explicit `type fixedValue;`."""

    tool_name = "normalize_boundary_patch_type_shorthand"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        targets = _boundary_field_targets(root, field_paths)
        changed: list[dict[str, str]] = []
        backups: dict[str, str] = {}
        for rel, target in targets:
            before = read_text(target)
            boundary = find_named_block(before, "boundaryField")
            if not boundary:
                continue
            after = before
            for block in named_blocks(boundary.body):
                entries = primitive_entries(re.sub(r";\s*", ";\n", block.body))
                if "type" in entries:
                    continue
                match = re.search(r"(?m)^\s*([A-Za-z_][\w:.-]*)\s*;\s*", block.body)
                if not match:
                    continue
                patch_type = match.group(1)
                if not _looks_like_patch_type_word(patch_type):
                    continue
                new_body = block.body[: match.start()] + f"type {patch_type};\n" + block.body[match.end() :]
                after = patch_boundary_field_block(after, block.name, new_body)
                changed.append({"field": rel, "patch": block.name, "patch_type": patch_type})
            if after != before:
                for patch_name, patch_body, added_entries in _required_value_patch_updates(after, root):
                    after = patch_boundary_field_block(after, patch_name, patch_body)
                    for entry in added_entries:
                        changed.append({"field": rel, "patch": patch_name, "added_entry": entry})
            if after == before:
                continue
            validation = _validate_patched_content(action_id, tool_name, root, rel, after)
            if validation:
                return validation
            backups[rel] = str(_write_with_backup(target, after))
        if not changed:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "changed_patches": []},
                diagnostics=[{"type": "no_change", "message": "No boundary patch type shorthand was found."}],
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={"changed": True, "changed_patches": changed, "backups": backups},
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def _looks_like_patch_type_word(value: str) -> bool:
    return (
        value in BOUNDARY_PATCH_TYPE_SHORTHAND_WORDS
        or value.endswith("WallFunction")
        or "::" in value
    )


def normalize_alpha_contact_angle_boundary(
    case_path: str | Path,
    *,
    field_paths: list[str] | None = None,
    default_limit: str = "gradient",
    action_id: str | None = None,
) -> MCPResult:
    """Add missing alphaContactAngle limit entries without changing angle values."""

    tool_name = "normalize_alpha_contact_angle_boundary"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        if default_limit not in {"gradient", "zeroGradient", "alpha", "none"}:
            raise ToolError("default_limit must be one of: gradient, zeroGradient, alpha, none")
        targets = _boundary_field_targets(case_path, field_paths)
        changed_files: list[dict[str, object]] = []
        normalized_patches: list[dict[str, object]] = []
        backups: list[str] = []
        for relative_path, target in targets:
            if not Path(relative_path).name.startswith("alpha."):
                continue
            before = read_text(target)
            after = before
            changed_locations: set[str] = set()
            for patch_name, patch_body in _alpha_contact_angle_limit_updates(before, default_limit):
                after = patch_boundary_field_block(after, patch_name, patch_body)
                changed_locations.add(f"boundaryField/{patch_name}")
                normalized_patches.append(
                    {
                        "relative_path": relative_path,
                        "patch_name": patch_name,
                        "added_entries": ["limit"],
                        "limit": default_limit,
                    }
                )
            if after == before:
                continue
            validation = _validate_patched_content(
                action_id,
                tool_name,
                case_path,
                relative_path,
                after,
                relevant_locations=changed_locations,
            )
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                    "normalized_patch_count": len(changed_locations),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_patches": normalized_patches,
                "normalized_patch_count": len(normalized_patches),
                "field_paths": [relative_path for relative_path, _target in targets],
            },
            diagnostics=[]
            if changed_files
            else [
                {
                    "type": "no_change",
                    "message": "No alphaContactAngle-family patch was missing a limit entry.",
                }
            ],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_freestream_boundary_condition(
    case_path: str | Path,
    *,
    field_paths: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Add missing freestreamBC sub-blocks from same-field evidence only."""

    tool_name = "normalize_freestream_boundary_condition"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        targets = _boundary_field_targets(case_path, field_paths)
        changed_files: list[dict[str, object]] = []
        normalized_patches: list[dict[str, object]] = []
        backups: list[str] = []
        for relative_path, target in targets:
            before = read_text(target)
            after = before
            changed_locations: set[str] = set()
            for patch_name, patch_body, source in _freestream_bc_updates(before):
                after = patch_boundary_field_block(after, patch_name, patch_body)
                changed_locations.add(f"boundaryField/{patch_name}")
                normalized_patches.append(
                    {
                        "relative_path": relative_path,
                        "patch_name": patch_name,
                        "added_blocks": ["freestreamBC"],
                        "value_source": source,
                    }
                )
            if after == before:
                continue
            validation = _validate_patched_content(
                action_id,
                tool_name,
                case_path,
                relative_path,
                after,
                relevant_locations=changed_locations,
            )
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                    "normalized_patch_count": len(changed_locations),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_patches": normalized_patches,
                "normalized_patch_count": len(normalized_patches),
                "field_paths": [relative_path for relative_path, _target in targets],
            },
            diagnostics=[]
            if changed_files
            else [
                {
                    "type": "no_change",
                    "message": "No freestream patch was missing freestreamBC with derivable same-field evidence.",
                }
            ],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_invalid_freestream_patch_types(
    case_path: str | Path,
    *,
    field_paths: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Replace unsupported freestream-derived patchField names with freestream.

    This is intentionally narrow: it only handles OpenFOAM patch types that look
    like generated freestream specializations but are not registered patchFields
    in the target family. Values are taken from the same patch or field only.
    """

    tool_name = "normalize_invalid_freestream_patch_types"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        targets = _boundary_field_targets(case_path, field_paths)
        changed_files: list[dict[str, object]] = []
        normalized_patches: list[dict[str, object]] = []
        backups: list[str] = []
        for relative_path, target in targets:
            before = read_text(target)
            after = before
            changed_locations: set[str] = set()
            for patch_name, patch_body, details in _invalid_freestream_patch_type_updates(before):
                after = patch_boundary_field_block(after, patch_name, patch_body)
                changed_locations.add(f"boundaryField/{patch_name}")
                normalized_patches.append(
                    {
                        "relative_path": relative_path,
                        "patch_name": patch_name,
                        **details,
                    }
                )
            if after == before:
                continue
            validation = _validate_patched_content(
                action_id,
                tool_name,
                case_path,
                relative_path,
                after,
                relevant_locations=changed_locations,
            )
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                    "normalized_patch_count": len(changed_locations),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_patches": normalized_patches,
                "normalized_patch_count": len(normalized_patches),
                "field_paths": [relative_path for relative_path, _target in targets],
            },
            diagnostics=[]
            if changed_files
            else [
                {
                    "type": "no_change",
                    "message": "No unsupported freestream-derived patchField type had same-field value evidence.",
                }
            ],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_turbulence_positive_initial_fields(
    case_path: str | Path,
    *,
    field_paths: list[str] | None = None,
    floor_value: float = 1e-10,
    action_id: str | None = None,
) -> MCPResult:
    """Lift non-positive RAS denominator initial fields to a tiny positive smoke floor."""

    tool_name = "normalize_turbulence_positive_initial_fields"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        if floor_value <= 0:
            raise ToolError("floor_value must be positive")
        targets = _turbulence_positive_field_targets(case_path, field_paths)
        changed_files: list[dict[str, object]] = []
        normalized_fields: list[dict[str, object]] = []
        backups: list[str] = []
        for relative_path, target in targets:
            before = read_text(target)
            after = before
            changes: list[dict[str, object]] = []
            current = uniform_scalar_internal_field(after)
            if current is not None and current <= 0:
                after = _replace_scalar_internal_field(after, value=floor_value, values=None)
                changes.append(
                    {
                        "location": "internalField",
                        "previous_value": current,
                        "new_value": floor_value,
                    }
                )
            after, boundary_changes = _lift_nonpositive_fixed_value_boundaries(after, floor_value)
            changes.extend(boundary_changes)
            if after == before:
                continue
            validation = _validate_patched_content(action_id, tool_name, case_path, relative_path, after)
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                }
            )
            normalized_fields.append(
                {
                    "relative_path": relative_path,
                    "field": Path(relative_path).name,
                    "floor_value": floor_value,
                    "changes": changes,
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_fields": normalized_fields,
                "normalized_field_count": len(normalized_fields),
                "field_paths": [relative_path for relative_path, _target in targets],
            },
            diagnostics=[]
            if changed_files
            else [
                {
                    "type": "no_change",
                    "message": "No epsilon/omega turbulence denominator field had non-positive values to lift.",
                }
            ],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_cyclic_acmi_patch_order(
    case_path: str | Path,
    *,
    field_paths: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Move explicit non-overlap patch blocks before cyclicACMI blocks that reference them."""

    tool_name = "normalize_cyclic_acmi_patch_order"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        boundary_path = find_mesh_boundary_file(root)
        if boundary_path is None:
            raise ToolError("constant/polyMesh/boundary is missing")
        non_overlap_by_patch = _mesh_cyclic_acmi_nonoverlap_map(boundary_path)
        targets = _boundary_field_targets(root, field_paths)
        changed_files: list[dict[str, object]] = []
        normalized_patches: list[dict[str, object]] = []
        backups: list[str] = []
        for relative_path, target in targets:
            before = read_text(target)
            after, changes = _reorder_cyclic_acmi_blocks(before, non_overlap_by_patch)
            if after == before:
                continue
            validation = _validate_patched_content(action_id, tool_name, root, relative_path, after)
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            normalized_patches.extend({"relative_path": relative_path, **item} for item in changes)
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                    "normalized_patch_count": len(changes),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_patches": normalized_patches,
                "normalized_patch_count": len(normalized_patches),
                "field_paths": [relative_path for relative_path, _target in targets],
            },
            diagnostics=[]
            if changed_files
            else [{"type": "no_change", "message": "No cyclicACMI patch block needed non-overlap reordering."}],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_acmi_turbulence_constraint_patches(
    case_path: str | Path,
    *,
    field_paths: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Let setConstraintTypes provide ACMI/empty patchFields on RAS turbulence fields."""

    tool_name = "normalize_acmi_turbulence_constraint_patches"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        boundary_path = find_mesh_boundary_file(root)
        if boundary_path is None:
            raise ToolError("constant/polyMesh/boundary is missing")
        mesh_types = {
            str(item.get("name") or ""): str(item.get("type") or "")
            for item in parse_boundary_file(read_text(boundary_path))
        }
        if not any(mesh_type == "cyclicACMI" for mesh_type in mesh_types.values()):
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "normalized_field_count": 0},
                diagnostics=[{"type": "no_change", "message": "No cyclicACMI mesh patches were found."}],
            )
        targets = _boundary_field_targets(root, field_paths) if field_paths else _turbulence_constraint_field_targets(root)
        changed_files: list[dict[str, object]] = []
        normalized_fields: list[dict[str, object]] = []
        backups: list[str] = []
        for relative_path, target in targets:
            before = read_text(target)
            after, changes = _normalize_constraint_patches_to_set_constraint_types(before, mesh_types)
            if after == before:
                continue
            validation = _validate_patched_content(action_id, tool_name, root, relative_path, after)
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            normalized_fields.append(
                {
                    "relative_path": relative_path,
                    "removed_constraint_patches": changes,
                    "removed_constraint_patch_count": len(changes),
                }
            )
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_fields": normalized_fields,
                "normalized_field_count": len(normalized_fields),
            },
            diagnostics=[]
            if changed_files
            else [{"type": "no_change", "message": "No turbulence field had explicit ACMI constraint patches to remove."}],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_compressible_alphat_wall_functions(
    case_path: str | Path,
    *,
    field_paths: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Namespace alphatWallFunction as compressible::alphatWallFunction in thermophysical cases."""

    tool_name = "normalize_compressible_alphat_wall_functions"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        if not _case_has_thermophysical_model(root):
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "normalized_patch_count": 0},
                diagnostics=[{"type": "no_change", "message": "No thermophysical model file was found."}],
            )
        boundary_path = find_mesh_boundary_file(root)
        mesh_types = (
            {str(item["name"]): str(item.get("type") or "") for item in parse_boundary_file(read_text(boundary_path))}
            if boundary_path is not None
            else {}
        )
        targets = _alphat_field_targets(root, field_paths)
        changed_files: list[dict[str, object]] = []
        normalized_patches: list[dict[str, object]] = []
        backups: list[str] = []
        for relative_path, target in targets:
            before = read_text(target)
            after, changes = _compressible_alphat_patch_updates(before, mesh_types)
            if after == before:
                continue
            validation = _validate_patched_content(action_id, tool_name, root, relative_path, after)
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            normalized_patches.extend({"relative_path": relative_path, **item} for item in changes)
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                    "normalized_patch_count": len(changes),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_patches": normalized_patches,
                "normalized_patch_count": len(normalized_patches),
            },
            diagnostics=[]
            if changed_files
            else [{"type": "no_change", "message": "No non-namespaced alphatWallFunction patch was found."}],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def materialize_thermal_shell_initial_fields(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Create missing 0/finite-area thermalShell region fields from existing shell evidence."""

    tool_name = "materialize_thermal_shell_initial_fields"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        shell_specs = _thermal_shell_specs(root)
        if not shell_specs:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "created_field_count": 0},
                diagnostics=[{"type": "no_change", "message": "No compressible::thermalShell boundary was found."}],
            )
        boundary_patches = _finite_area_boundary_patch_names(root)
        if not boundary_patches:
            boundary_patches = ["side"]
        created: list[dict[str, object]] = []
        backups: list[str] = []
        for spec in shell_specs:
            region = spec["region"]
            temperature = spec["temperature"]
            thickness = spec["thickness"]
            targets = {
                f"Ts_{region}": _area_scalar_field_content(
                    f"Ts_{region}",
                    "[0 0 0 1 0 0 0]",
                    f"uniform {temperature}",
                    boundary_patches,
                    "fixedValue",
                    f"uniform {temperature}",
                ),
                f"h_{region}": _area_scalar_field_content(
                    f"h_{region}",
                    "[0 1 0 0 0 0 0]",
                    f"uniform {thickness}",
                    boundary_patches,
                    "zeroGradient",
                    None,
                ),
            }
            for field_name, content in targets.items():
                relative_path = f"0/finite-area/{field_name}"
                target = _editable_file(root, relative_path, must_exist=False)
                if target.is_file():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                created.append(
                    {
                        "relative_path": relative_path,
                        "target_path": str(target),
                        "region": region,
                        "field_name": field_name,
                        "sha256": _sha256(content),
                    }
                )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(created),
                "created_fields": created,
                "created_field_count": len(created),
                "backup_paths": backups,
            },
            diagnostics=[]
            if created
            else [{"type": "no_change", "message": "All required thermalShell finite-area fields already exist."}],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def materialize_fvdom_radiation_intensity_field(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Create missing 0/IDefault for fvDOM radiation with deterministic dimensions."""

    tool_name = "materialize_fvdom_radiation_intensity_field"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        if not _case_uses_fvdom(root):
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False},
                diagnostics=[{"type": "no_change", "message": "constant/radiationProperties does not select fvDOM."}],
            )
        target = _editable_file(root, "0/IDefault", must_exist=False)
        if target.is_file():
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "relative_path": "0/IDefault"},
                diagnostics=[{"type": "no_change", "message": "0/IDefault already exists."}],
            )
        boundary_patches = _mesh_boundary_patch_names(root)
        content = _vol_scalar_field_content(
            "IDefault",
            "[1 0 -3 0 0 0 0]",
            "uniform 0",
            boundary_patches or [".*"],
            "greyDiffusiveRadiation",
            "uniform 0",
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": True,
                "relative_path": "0/IDefault",
                "target_path": str(target),
                "sha256": _sha256(content),
            },
            diagnostics=[],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def materialize_openfoam_include_file(
    case_path: str | Path,
    *,
    relative_path: str | None = None,
    include_name: str | None = None,
    source_include_file: str | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Materialize missing case-local #include files from an existing trusted include source."""

    tool_name = "materialize_openfoam_include_file"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        edits: list[dict[str, object]] = []
        backups: list[str] = []
        candidates = _missing_include_materialization_candidates(root, relative_path, include_name, source_include_file)
        for candidate in candidates:
            target = Path(str(candidate["target_path"]))
            source = Path(str(candidate["source_path"]))
            if not source.is_file() or target.is_file():
                continue
            if root not in target.resolve().parents and target.resolve() != root:
                raise ToolError(f"include target escapes case root: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            before = read_text(source)
            target.write_text(before, encoding="utf-8")
            edits.append(
                {
                    "source_path": str(source),
                    "target_path": str(target),
                    "target_relative_path": target.relative_to(root).as_posix(),
                    "source_relative_path": source.relative_to(root).as_posix()
                    if root in source.resolve().parents
                    else str(source),
                    "sha256": _sha256(before),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(edits),
                "materialized_includes": edits,
                "materialized_count": len(edits),
                "backup_paths": backups,
                "candidate_count": len(candidates),
            },
            diagnostics=[]
            if edits
            else [
                {
                    "type": "no_change",
                    "message": "No missing include target had an existing trusted source to materialize.",
                }
            ],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def reconcile_perfect_gas_energy_temperature(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Align 0/e internalField with 0/T for perfectGas sensibleInternalEnergy."""

    tool_name = "reconcile_perfect_gas_energy_temperature"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = Path(case_path).resolve()
        mismatch = perfect_gas_sensible_internal_energy_mismatch(root, include_values=True)
        if mismatch is None:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False},
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": (
                            "No deterministic perfectGas sensibleInternalEnergy 0/e vs 0/T mismatch was found."
                        ),
                    }
                ],
            )
        target = _editable_file(root, "0/e", must_exist=True)
        before = read_text(target)
        recommended = mismatch.get("recommended_energy")
        recommended_values = mismatch.get("recommended_energy_values")
        recommended_profile = mismatch.get("expected_energy_profile")
        recommended_min = _profile_minimum(recommended_profile, recommended, recommended_values)
        if recommended_min is not None and recommended_min <= 0:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "changed": False,
                    "mismatch": _public_thermo_mismatch(mismatch),
                    "blocked_non_positive_recommended_energy": True,
                    "recommended_min_energy": recommended_min,
                },
                diagnostics=[
                    {
                        "type": "non_positive_recommended_energy",
                        "message": (
                            "Deterministic hConst/Tref reconciliation would make 0/e non-positive; "
                            "skip this static consistency repair and use bounded positive startup initialization "
                            "only if the current energy field is non-positive."
                        ),
                    }
                ],
            )
        after = _replace_scalar_internal_field(before, value=recommended, values=recommended_values)
        if after == before:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "mismatch": mismatch},
                diagnostics=[{"type": "no_change", "message": "0/e internalField already matches the target text."}],
            )
        validation = _validate_patched_content(action_id, tool_name, root, "0/e", after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        result = _patch_result(action_id, tool_name, target, before, after, backup)
        public_mismatch = dict(mismatch)
        public_mismatch = _public_thermo_mismatch(public_mismatch)
        return result.model_copy(
            update={
                "artifacts": {
                    **result.artifacts,
                    "changed": True,
                    "mismatch": public_mismatch,
                    "patched_field": "0/e",
                    "patched_entry": "internalField",
                    "previous_energy": mismatch["current_energy"],
                    "new_energy": recommended,
                    "new_energy_profile": mismatch["expected_energy_profile"],
                }
            }
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def initialize_positive_thermo_internal_energy(
    case_path: str | Path,
    *,
    minimum_energy: float = 1e-9,
    action_id: str | None = None,
) -> MCPResult:
    """Set non-positive perfectGas 0/e startup values to positive Cv*T."""

    tool_name = "initialize_positive_thermo_internal_energy"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = Path(case_path).resolve()
        minimum_energy = max(float(minimum_energy), 1e-12)
        state = perfect_gas_sensible_internal_energy_state(root, include_values=True)
        if state is None:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False},
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": "No perfectGas sensibleInternalEnergy 0/T and 0/e startup state was found.",
                    }
                ],
            )
        current_min = _profile_minimum(state.get("energy_profile"), state.get("energy"), state.get("energy_values"))
        if current_min is not None and current_min > minimum_energy:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "changed": False,
                    "current_min_energy": current_min,
                    "minimum_energy": minimum_energy,
                    "thermo_state": _public_thermo_mismatch(state),
                },
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": "0/e internalField is already positive; no startup energy initialization was applied.",
                    }
                ],
            )
        cv = float(state["cv"])
        temperature_values = state.get("temperature_values")
        temperature = state.get("temperature")
        if temperature_values is not None:
            positive_values = [max(cv * float(item), minimum_energy) for item in temperature_values]
            positive_value = positive_values[0] if len(positive_values) == 1 else None
        elif temperature is not None:
            positive_value = max(cv * float(temperature), minimum_energy)
            positive_values = None
        else:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "thermo_state": _public_thermo_mismatch(state)},
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": "0/T internalField is not a bounded scalar profile usable for positive e initialization.",
                    }
                ],
            )
        target = _editable_file(root, "0/e", must_exist=True)
        before = read_text(target)
        after = _replace_scalar_internal_field(before, value=positive_value, values=positive_values)
        if after == before:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "thermo_state": _public_thermo_mismatch(state)},
                diagnostics=[{"type": "no_change", "message": "0/e internalField already matches positive Cv*T."}],
            )
        validation = _validate_patched_content(action_id, tool_name, root, "0/e", after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        result = _patch_result(action_id, tool_name, target, before, after, backup)
        new_min = _profile_minimum({"min": min(positive_values) if positive_values else positive_value}, positive_value, positive_values)
        return result.model_copy(
            update={
                "artifacts": {
                    **result.artifacts,
                    "changed": True,
                    "patched_field": "0/e",
                    "patched_entry": "internalField",
                    "previous_min_energy": current_min,
                    "new_min_energy": new_min,
                    "new_energy": positive_value,
                    "formula": "e = Cv*T for bounded positive startup initialization",
                    "cv": cv,
                    "thermo_state": _public_thermo_mismatch(state),
                }
            }
        )
    except (ToolError, ValueError) as exc:
        return _invalid(action_id, tool_name, exc)


def initialize_bounded_thermo_startup_fields(
    case_path: str | Path,
    *,
    pressure_floor: float = 101325.0,
    temperature_floor: float = 300.0,
    minimum_energy: float = 1e-9,
    create_missing_energy: bool = True,
    action_id: str | None = None,
) -> MCPResult:
    """Apply bounded positive p/T/e startup floors for perfectGas cases."""

    tool_name = "initialize_bounded_thermo_startup_fields"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = Path(case_path).resolve()
        pressure_floor = _bounded_positive_float(pressure_floor, "pressure_floor")
        temperature_floor = _bounded_positive_float(temperature_floor, "temperature_floor")
        minimum_energy = _bounded_positive_float(minimum_energy, "minimum_energy")
        if not has_perfect_gas_thermo(root):
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False},
                diagnostics=[{"type": "no_change", "message": "No perfectGas thermophysical model was found."}],
            )

        changed: dict[str, dict[str, object | None]] = {}
        backup_paths: list[str] = []

        if pressure_dimension_family(root) == "dynamic":
            p_path = root / "0" / "p"
            if p_path.is_file():
                before = read_text(p_path)
                after, p_changed = _floor_uniform_scalar_startup_field(
                    before,
                    pressure_floor,
                    boundary_value_keys=("value", "p0", "freestreamValue"),
                )
                if p_changed:
                    validation = _validate_patched_content(action_id, tool_name, root, "0/p", after)
                    if validation:
                        return validation
                    backup_paths.append(str(_write_with_backup(p_path, after)))
                    changed["0/p"] = {
                        "before": uniform_scalar_internal_field(before),
                        "after": pressure_floor,
                    }

        t_path = root / "0" / "T"
        effective_temperature = temperature_floor
        if t_path.is_file():
            before = read_text(t_path)
            current_t = uniform_scalar_internal_field(before)
            effective_temperature = max(float(current_t), temperature_floor) if current_t is not None else temperature_floor
            after, t_changed = _floor_uniform_scalar_startup_field(
                before,
                temperature_floor,
                boundary_value_keys=("value", "inletValue", "freestreamValue", "T0"),
            )
            if t_changed:
                validation = _validate_patched_content(action_id, tool_name, root, "0/T", after)
                if validation:
                    return validation
                backup_paths.append(str(_write_with_backup(t_path, after)))
                changed["0/T"] = {"before": current_t, "after": temperature_floor}

        energy_value = perfect_gas_sensible_internal_energy_for_temperature(root, effective_temperature)
        if energy_value is None:
            energy_value = minimum_energy
        energy_value = max(float(energy_value), minimum_energy)
        e_path = root / "0" / "e"
        if e_path.is_file():
            before = read_text(e_path)
            after, e_changed = _floor_uniform_scalar_startup_field(
                before,
                energy_value,
                boundary_value_keys=("value", "inletValue", "freestreamValue"),
            )
            if e_changed:
                validation = _validate_patched_content(action_id, tool_name, root, "0/e", after)
                if validation:
                    return validation
                backup_paths.append(str(_write_with_backup(e_path, after)))
                changed["0/e"] = {
                    "before": uniform_scalar_internal_field(before),
                    "after": energy_value,
                }
        elif create_missing_energy:
            content = _bounded_thermo_energy_field_content(root, energy_value)
            validation = _validate_patched_content(action_id, tool_name, root, "0/e", content)
            if validation:
                return validation
            e_path.parent.mkdir(parents=True, exist_ok=True)
            e_path.write_text(content, encoding="utf-8")
            changed["0/e"] = {"before": None, "after": "created"}

        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "changed": bool(changed),
                "changed_count": len(changed),
                "changed_entries": changed,
                "backup_paths": sorted(set(backup_paths)),
                "pressure_floor": pressure_floor,
                "temperature_floor": temperature_floor,
                "minimum_energy": minimum_energy,
                "energy_value": energy_value,
                "create_missing_energy": create_missing_energy,
            },
            diagnostics=[]
            if changed
            else [{"type": "no_change", "message": "Thermophysical startup fields were already positive/present."}],
        )
    except (ToolError, ValueError) as exc:
        return _invalid(action_id, tool_name, exc)


def _bounded_positive_float(value: float, name: str) -> float:
    number = float(value)
    if number <= 0:
        raise ToolError(f"{name} must be positive")
    if number > 1e12:
        raise ToolError(f"{name} is unreasonably large")
    return number


def _floor_uniform_scalar_startup_field(
    text: str,
    floor_value: float,
    *,
    boundary_value_keys: tuple[str, ...],
) -> tuple[str, bool]:
    changed = False
    current = uniform_scalar_internal_field(text)
    if current is not None and current <= 0:
        text = replace_or_add_dictionary_entry(text, "internalField", f"uniform {floor_value:g}")
        changed = True
    boundary = find_named_block(text, "boundaryField")
    if boundary:
        for block in named_blocks(boundary.body):
            entries = primitive_entries(re.sub(r";\s*", ";\n", block.body))
            for key in boundary_value_keys:
                value = _uniform_scalar_patch_value(entries.get(key))
                if value is None or value > 0:
                    continue
                text = replace_or_add_dictionary_entry(
                    text,
                    f"boundaryField/{block.name}/{key}",
                    f"uniform {floor_value:g}",
                )
                changed = True
    return text, changed


def _bounded_thermo_energy_field_content(root: Path, energy_value: float) -> str:
    boundary_path = find_mesh_boundary_file(root)
    if boundary_path is None:
        raise ToolError("cannot create 0/e because constant/polyMesh/boundary is missing")
    patches = parse_boundary_file(read_text(boundary_path))
    if not patches:
        raise ToolError("cannot create 0/e because mesh boundary has no patches")
    blocks = []
    for patch in patches:
        name = str(patch["name"])
        patch_type = str(patch.get("type") or "")
        body = _bounded_thermo_energy_patch_body(patch_type, energy_value)
        blocks.append(f"    {name}\n    {{\n{_indent(body, 8)}\n    }}")
    return f"""FoamFile
{{
    version     2.0;
    format      ascii;
    class       volScalarField;
    object      e;
}}
dimensions      [0 2 -2 0 0 0 0];
internalField   uniform {energy_value:g};
boundaryField
{{
{chr(10).join(blocks)}
}}
"""


def _bounded_thermo_energy_patch_body(patch_type: str, energy_value: float) -> str:
    if patch_type == "empty":
        return "type empty;"
    if patch_type in {"symmetry", "symmetryPlane"}:
        return f"type {patch_type};"
    if is_constraint_patch_type(patch_type):
        return f"type {patch_type};"
    if patch_type == "wall":
        return "type zeroGradient;"
    return f"type inletOutlet;\ninletValue uniform {energy_value:g};\nvalue uniform {energy_value:g};"


def normalize_setfields_perfect_gas_energy(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Add matching e values to setFieldsDict T assignments for perfect-gas internal-energy cases."""

    tool_name = "normalize_setfields_perfect_gas_energy"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = Path(case_path).resolve()
        target = _editable_file(root, "system/setFieldsDict", must_exist=True)
        before = read_text(target)
        changed_lists: list[dict[str, object]] = []

        def replace_list(match: re.Match[str]) -> str:
            keyword = match.group("keyword")
            body = match.group("body")
            if re.search(r"(?m)^\s*volScalarFieldValue\s+e\s+", body):
                return match.group(0)
            additions = 0

            def add_energy(t_match: re.Match[str]) -> str:
                nonlocal additions
                temperature = float(t_match.group("value"))
                energy = perfect_gas_sensible_internal_energy_for_temperature(root, temperature)
                if energy is None:
                    return t_match.group(0)
                additions += 1
                indent = t_match.group("indent")
                return f"{t_match.group(0)}\n{indent}volScalarFieldValue e {energy:g}"

            new_body = re.sub(
                r"(?m)^(?P<indent>\s*)volScalarFieldValue\s+T\s+(?P<value>[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$",
                add_energy,
                body,
            )
            if additions:
                changed_lists.append({"list": keyword, "added_energy_entries": additions})
                return match.group(0).replace(body, new_body, 1)
            return match.group(0)

        after = re.sub(
            r"(?ms)(?P<keyword>\b(?:defaultFieldValues|fieldValues)\b)\s*\(\s*(?P<body>.*?)\s*\)\s*;",
            replace_list,
            before,
        )
        if after == before:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={"changed": False, "changed_count": 0, "relative_path": "system/setFieldsDict"},
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": "No setFieldsDict T assignment needed a matching perfect-gas e assignment.",
                    }
                ],
            )
        validation = _validate_patched_content(action_id, tool_name, root, "system/setFieldsDict", after)
        if validation:
            return validation
        backup = _write_with_backup(target, after)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/setFieldsDict",
                "changed": True,
                "changed_count": sum(int(item["added_energy_entries"]) for item in changed_lists),
                "changed_lists": changed_lists,
                "backup_path": str(backup),
            },
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def _replace_scalar_internal_field(
    text: str,
    *,
    value: float | None,
    values: list[float] | None,
) -> str:
    if values is not None and (value is None or len(values) != 1):
        body = "\n".join(_foam_scalar(item) for item in values)
        replacement = f"internalField nonuniform List<scalar>\n{len(values)}\n(\n{body}\n)\n;"
    elif value is not None:
        replacement = f"internalField uniform {_foam_scalar(value)};"
    else:
        return text
    pattern = re.compile(
        r"(?ms)^(\s*)internalField\s+(?:uniform\s+[^\s;]+\s*;|nonuniform\s+List<scalar>\s+\d+\s*\(.*?\)\s*;)"
    )
    match = pattern.search(text)
    if match:
        return text[: match.start()] + match.group(1) + replacement + text[match.end() :]
    if value is None:
        return text
    return replace_or_add_dictionary_entry(text, "internalField", f"uniform {_foam_scalar(value)}")


def _profile_minimum(profile: object, value: object = None, values: object = None) -> float | None:
    if isinstance(values, list) and values:
        try:
            return min(float(item) for item in values)
        except (TypeError, ValueError):
            return None
    if isinstance(profile, dict) and profile.get("min") is not None:
        try:
            return float(profile["min"])
        except (TypeError, ValueError):
            return None
    if value is not None:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    return None


def _public_thermo_mismatch(mismatch: dict[str, object]) -> dict[str, object]:
    public = dict(mismatch)
    public.pop("temperature_values", None)
    public.pop("energy_values", None)
    public.pop("recommended_energy_values", None)
    return public


def _foam_scalar(value: float) -> str:
    return f"{float(value):.12g}"


def _alpha_contact_angle_limit_updates(text: str, default_limit: str) -> list[tuple[str, str]]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    updates: list[tuple[str, str]] = []
    for block in named_blocks(boundary.body):
        entries = primitive_entries(re.sub(r";\s*", ";\n", block.body))
        patch_type = entries.get("type")
        if patch_type not in {"alphaContactAngle", "constantAlphaContactAngle", "dynamicAlphaContactAngle"}:
            continue
        if "limit" in entries:
            continue
        updates.append((block.name, replace_or_add_dictionary_entry(block.body, "limit", default_limit)))
    return updates


def _freestream_bc_updates(text: str) -> list[tuple[str, str, str]]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    internal_field = primitive_entry(text, "internalField")
    updates: list[tuple[str, str, str]] = []
    for block in named_blocks(boundary.body):
        entries = primitive_entries(re.sub(r";\s*", ";\n", block.body))
        if entries.get("type") != "freestream":
            continue
        if find_named_block(block.body, "freestreamBC") is not None:
            continue
        source_name = ""
        value_source = ""
        for candidate_name in ("freestreamValue", "value"):
            candidate = entries.get(candidate_name)
            if candidate:
                source_name = candidate_name
                value_source = candidate
                break
        if not value_source and internal_field:
            source_name = "internalField"
            value_source = internal_field
        if not value_source:
            continue
        freestream_block = (
            "freestreamBC\n"
            "{\n"
            "    type fixedValue;\n"
            f"    value {value_source};\n"
            "}"
        )
        body = block.body.rstrip() + "\n" + _indent(freestream_block, 8) + "\n"
        updates.append((block.name, body, source_name))
    return updates


VALID_FREESTREAM_PATCH_TYPES = {
    "freestream",
    "freestreamPressure",
    "freestreamVelocity",
}

FREESTREAM_DERIVED_DROP_ENTRIES = {
    "Tinf",
    "intensity",
}


def _invalid_freestream_patch_type_updates(text: str) -> list[tuple[str, str, dict[str, object]]]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    internal_field = primitive_entry(text, "internalField")
    foam_class = _foam_file_class(text)
    updates: list[tuple[str, str, dict[str, object]]] = []
    for block in named_blocks(boundary.body):
        entries = primitive_entries(re.sub(r";\s*", ";\n", block.body))
        patch_type = str(entries.get("type") or "").strip()
        if not (
            _is_invalid_freestream_derived_patch_type(patch_type)
            or _freestream_patch_type_incompatible_with_field_class(patch_type, foam_class)
        ):
            continue
        source_name = ""
        value_source = ""
        for candidate_name in ("value", "freestreamValue", "inletValue", "uniformValue"):
            candidate = entries.get(candidate_name)
            if candidate:
                source_name = candidate_name
                value_source = candidate
                break
        if not value_source and internal_field:
            source_name = "internalField"
            value_source = internal_field
        if not value_source:
            continue
        body = _replace_patch_type_preserving_entries(block.body, "freestream")
        for entry_name in FREESTREAM_DERIVED_DROP_ENTRIES:
            body = _remove_primitive_entry_line(body, entry_name)
        body = replace_or_add_dictionary_entry(body, "value", value_source)
        if find_named_block(body, "freestreamBC") is None:
            freestream_block = (
                "freestreamBC\n"
                "{\n"
                "    type fixedValue;\n"
                f"    value {value_source};\n"
                "}"
            )
            body = body.rstrip() + "\n" + _indent(freestream_block, 8) + "\n"
        updates.append(
            (
                block.name,
                body,
                {
                    "invalid_patch_type": patch_type,
                    "replacement_patch_type": "freestream",
                    "value_source": source_name,
                    "added_blocks": ["freestreamBC"],
                },
            )
        )
    return updates


def _is_invalid_freestream_derived_patch_type(patch_type: str) -> bool:
    return patch_type.startswith("freestream") and patch_type not in VALID_FREESTREAM_PATCH_TYPES


def _foam_file_class(text: str) -> str | None:
    foam_file = find_named_block(text, "FoamFile")
    return primitive_entry(foam_file.body, "class") if foam_file else None


def _freestream_patch_type_incompatible_with_field_class(patch_type: str, foam_class: str | None) -> bool:
    if not foam_class:
        return False
    if patch_type == "freestreamVelocity":
        return foam_class != "volVectorField"
    if patch_type == "freestreamPressure":
        return foam_class != "volScalarField"
    return False


def _replace_patch_type_preserving_entries(body: str, replacement: str) -> str:
    if re.search(r"(?m)^(\s*)type\s+[^;]+;", body):
        return re.sub(r"(?m)^(\s*)type\s+[^;]+;", rf"\1type            {replacement};", body, count=1).strip()
    return f"type            {replacement};\n{body.strip()}".strip()


def _remove_primitive_entry_line(body: str, entry_name: str) -> str:
    return re.sub(rf"(?m)^[ \t]*{re.escape(entry_name)}[ \t]+[^;{{}}]+;[ \t]*(?:\r?\n)?", "", body)


def _turbulence_positive_field_targets(
    case_path: str | Path,
    field_paths: list[str] | None,
) -> list[tuple[str, Path]]:
    if field_paths:
        return _boundary_field_targets(case_path, field_paths)
    root = Path(case_path)
    zero_dir = root / "0"
    if not zero_dir.is_dir():
        raise ToolError("0/ directory is missing")
    targets: list[tuple[str, Path]] = []
    for path in sorted(zero_dir.iterdir()):
        if not path.is_file() or path.name.endswith(".bak"):
            continue
        base = path.name.split(".", 1)[0]
        if base not in {"epsilon", "omega"}:
            continue
        targets.append((path.relative_to(root).as_posix(), path))
    return targets


def _lift_nonpositive_fixed_value_boundaries(
    text: str,
    floor_value: float,
) -> tuple[str, list[dict[str, object]]]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return text, []
    after = text
    changes: list[dict[str, object]] = []
    for block in named_blocks(boundary.body):
        entries = primitive_entries(re.sub(r";\s*", ";\n", block.body))
        if entries.get("type") != "fixedValue":
            continue
        value = _uniform_scalar_patch_value(entries.get("value"))
        if value is None or value > 0:
            continue
        body = replace_or_add_dictionary_entry(block.body, "value", f"uniform {_foam_scalar(floor_value)}")
        after = patch_boundary_field_block(after, block.name, body)
        changes.append(
            {
                "location": f"boundaryField/{block.name}/value",
                "patch_name": block.name,
                "previous_value": value,
                "new_value": floor_value,
            }
        )
    return after, changes


def _uniform_scalar_patch_value(value: str | None) -> float | None:
    if not value:
        return None
    match = re.fullmatch(r"uniform\s+([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)", value.strip())
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _mesh_cyclic_acmi_nonoverlap_map(boundary_path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in parse_boundary_file(read_text(boundary_path)):
        if item.get("type") != "cyclicACMI":
            continue
        patch_name = str(item.get("name") or "")
        non_overlap = str(item.get("nonOverlapPatch") or "")
        if patch_name and non_overlap:
            result[patch_name] = non_overlap
    return result


def _reorder_cyclic_acmi_blocks(
    text: str,
    non_overlap_by_patch: dict[str, str],
) -> tuple[str, list[dict[str, object]]]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return text, []
    body = boundary.body
    changes: list[dict[str, object]] = []
    while True:
        blocks = named_blocks(body)
        order = {block.name: index for index, block in enumerate(blocks)}
        by_name = {block.name: block for block in blocks}
        selected = None
        for patch_name, non_overlap in sorted(non_overlap_by_patch.items()):
            patch = by_name.get(patch_name)
            other = by_name.get(non_overlap)
            if patch is None or other is None:
                continue
            if order[non_overlap] < order[patch_name]:
                continue
            entries = primitive_entries(patch.body)
            if entries.get("type") != "cyclicACMI" or "value" in entries:
                continue
            selected = (patch_name, non_overlap, patch, other)
            break
        if selected is None:
            break
        patch_name, non_overlap, patch, other = selected
        body = body[: patch.start] + body[other.start : other.end] + body[patch.end : other.start] + body[patch.start : patch.end] + body[other.end :]
        changes.append({"patch": patch_name, "nonOverlapPatch": non_overlap, "operation": "move_nonoverlap_before_acmi"})
    if not changes:
        return text, []
    replacement = f"boundaryField\n{{{body}}}"
    return text[: boundary.start] + replacement + text[boundary.end :], changes


def _turbulence_constraint_field_targets(root: Path) -> list[tuple[str, Path]]:
    targets: list[tuple[str, Path]] = []
    for field_name in ("nut", "k", "epsilon", "omega", "nuTilda"):
        target = root / "0" / field_name
        if target.is_file():
            targets.append((f"0/{field_name}", target))
    return targets


def _normalize_constraint_patches_to_set_constraint_types(
    text: str,
    mesh_types: dict[str, str],
) -> tuple[str, list[str]]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return text, []
    body = boundary.body
    removed: list[str] = []
    for block in sorted(named_blocks(body), key=lambda item: item.start, reverse=True):
        mesh_type = mesh_types.get(block.name)
        entries = primitive_entries(block.body)
        field_type = entries.get("type")
        if not mesh_type or not is_constraint_patch_type(mesh_type) or field_type != mesh_type:
            continue
        body = body[: block.start] + body[block.end :]
        removed.append(block.name)
    if not removed:
        return text, []
    removed.reverse()
    if not field_uses_set_constraint_types(body):
        body = "\n    #includeEtc \"caseDicts/setConstraintTypes\"\n" + body
    replacement = f"boundaryField\n{{{body}}}"
    return text[: boundary.start] + replacement + text[boundary.end :], removed


def _alphat_field_targets(root: Path, field_paths: list[str] | None) -> list[tuple[str, Path]]:
    if field_paths:
        return _boundary_field_targets(root, field_paths)
    zero_dir = root / "0"
    if not zero_dir.is_dir():
        return []
    targets: list[tuple[str, Path]] = []
    for path in sorted(zero_dir.iterdir()):
        if path.is_file() and (path.name == "alphat" or path.name.startswith("alphat.")):
            targets.append((path.relative_to(root).as_posix(), path))
    return targets


def _compressible_alphat_patch_updates(
    text: str,
    mesh_types: dict[str, str] | None = None,
) -> tuple[str, list[dict[str, object]]]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return text, []
    after = text
    changes: list[dict[str, object]] = []
    internal_field = primitive_entry(text, "internalField")
    for block in named_blocks(boundary.body):
        entries = primitive_entries(re.sub(r";\s*", ";\n", block.body))
        patch_type = entries.get("type")
        if patch_type == "alphatWallFunction":
            body = replace_or_add_dictionary_entry(block.body, "type", "compressible::alphatWallFunction")
            after = patch_boundary_field_block(after, block.name, body)
            changes.append(
                {
                    "patch_name": block.name,
                    "previous_type": "alphatWallFunction",
                    "new_type": "compressible::alphatWallFunction",
                }
            )
            continue
        if patch_type not in {"freestreamVelocity", "freestreamPressure"}:
            continue
        mesh_type = (mesh_types or {}).get(block.name)
        if is_constraint_patch_type(mesh_type):
            continue
        value = entries.get("value") or entries.get("freestreamValue") or internal_field or "uniform 0"
        body = replace_or_add_dictionary_entry(block.body, "type", "calculated")
        body = replace_or_add_dictionary_entry(body, "value", value)
        body = _remove_primitive_entry_line(body, "freestreamValue")
        after = patch_boundary_field_block(after, block.name, body)
        changes.append(
            {
                "patch_name": block.name,
                "previous_type": patch_type,
                "new_type": "calculated",
                "mesh_patch_type": mesh_type,
            }
        )
    return after, changes


def _case_has_thermophysical_model(root: Path) -> bool:
    constant = root / "constant"
    if not constant.is_dir():
        return False
    return any(path.is_file() and path.name.startswith("thermophysicalProperties") for path in constant.iterdir())


def _case_uses_fvdom(root: Path) -> bool:
    radiation = root / "constant" / "radiationProperties"
    return radiation.is_file() and bool(re.search(r"\bradiationModel\s+fvDOM\s*;", read_text(radiation)))


def _thermal_shell_specs(root: Path) -> list[dict[str, str]]:
    t_path = root / "0" / "T"
    if not t_path.is_file():
        return []
    text = read_text(t_path)
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    default_temperature = _uniform_field_value(primitive_entry(text, "internalField")) or "300"
    specs: list[dict[str, str]] = []
    for block in named_blocks(boundary.body):
        entries = primitive_entries(re.sub(r";\s*", ";\n", block.body))
        if entries.get("type") != "compressible::thermalShell":
            continue
        region = entries.get("region")
        if not region:
            continue
        temperature = _uniform_field_value(entries.get("value")) or default_temperature
        thickness = _foam_scalar_token(entries.get("thickness")) or "1e-3"
        specs.append({"region": region, "temperature": temperature, "thickness": thickness})
    return specs


def _uniform_field_value(raw: str | None) -> str | None:
    if not raw:
        return None
    match = re.fullmatch(r"uniform\s+(.+)", raw.strip())
    if not match:
        return None
    return match.group(1).strip()


def _foam_scalar_token(raw: str | None) -> str | None:
    if not raw:
        return None
    token = raw.strip().split()[0]
    if re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", token):
        return token
    return None


def _finite_area_boundary_patch_names(root: Path) -> list[str]:
    definition = root / "system" / "finite-area" / "faMeshDefinition"
    if not definition.is_file():
        return []
    boundary = find_named_block(read_text(definition), "boundary")
    if not boundary:
        return []
    names = [block.name for block in named_blocks(boundary.body)]
    if names and all(name.startswith("side") for name in names):
        return ["side.*"]
    return names


def _mesh_boundary_patch_names(root: Path) -> list[str]:
    boundary_path = find_mesh_boundary_file(root)
    if boundary_path is None:
        return []
    return [str(item.get("name") or "") for item in parse_boundary_file(read_text(boundary_path)) if item.get("name")]


def _area_scalar_field_content(
    object_name: str,
    dimensions: str,
    internal_field: str,
    boundary_patches: list[str],
    patch_type: str,
    patch_value: str | None,
) -> str:
    return _scalar_field_content(
        foam_class="areaScalarField",
        object_name=object_name,
        dimensions=dimensions,
        internal_field=internal_field,
        boundary_patches=boundary_patches,
        patch_type=patch_type,
        patch_value=patch_value,
    )


def _vol_scalar_field_content(
    object_name: str,
    dimensions: str,
    internal_field: str,
    boundary_patches: list[str],
    patch_type: str,
    patch_value: str | None,
) -> str:
    return _scalar_field_content(
        foam_class="volScalarField",
        object_name=object_name,
        dimensions=dimensions,
        internal_field=internal_field,
        boundary_patches=boundary_patches,
        patch_type=patch_type,
        patch_value=patch_value,
    )


def _scalar_field_content(
    *,
    foam_class: str,
    object_name: str,
    dimensions: str,
    internal_field: str,
    boundary_patches: list[str],
    patch_type: str,
    patch_value: str | None,
) -> str:
    entries: list[str] = []
    for patch in boundary_patches:
        quoted = f'"{patch}"' if any(ch in patch for ch in "*.|()[]") else patch
        value_line = f"\n        value           {patch_value};" if patch_value is not None else ""
        entries.append(
            f"    {quoted}\n"
            "    {\n"
            f"        type            {patch_type};{value_line}\n"
            "    }\n"
        )
    boundary = "\n".join(entries)
    return (
        "FoamFile\n"
        "{\n"
        "    version     2.0;\n"
        "    format      ascii;\n"
        f"    class       {foam_class};\n"
        f"    object      {object_name};\n"
        "}\n"
        f"dimensions      {dimensions};\n"
        f"internalField   {internal_field};\n"
        "boundaryField\n"
        "{\n"
        f"{boundary}"
        "}\n"
    )


def _missing_include_materialization_candidates(
    root: Path,
    relative_path: str | None,
    include_name: str | None,
    source_include_file: str | None,
) -> list[dict[str, Path]]:
    scan_files: list[Path] = []
    if relative_path:
        scan_files.append(root / relative_path.replace("\\", "/").strip("/"))
    else:
        for dirname in ("0", "system", "constant"):
            base = root / dirname
            if base.is_dir():
                scan_files.extend(path for path in sorted(base.rglob("*")) if path.is_file())
    explicit_source = Path(source_include_file).resolve() if source_include_file else None
    candidates: list[dict[str, Path]] = []
    for source_file in scan_files:
        if not source_file.is_file():
            continue
        for dep in local_include_dependencies(source_file, case_root=root):
            if dep.get("status") != "missing":
                continue
            if include_name and dep.get("include") != include_name:
                continue
            target = _include_materialization_target(root, source_file, str(dep.get("include") or ""))
            if target is None:
                continue
            source = explicit_source or _include_materialization_source(root, target)
            if source is not None:
                candidates.append({"target_path": target, "source_path": source})
    return candidates


def _include_materialization_target(root: Path, source_file: Path, include_name: str) -> Path | None:
    normalized = include_name.replace("\\", "/")
    if normalized.startswith("<case>/"):
        target = (root / normalized[len("<case>/") :]).resolve()
    else:
        target = (source_file.parent / normalized).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return None
    return target


def _include_materialization_source(root: Path, target: Path) -> Path | None:
    try:
        rel = target.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    alternatives: list[Path] = []
    if rel == "0/include":
        alternatives.append(root / "0.orig" / "include")
    elif rel == "0.orig/include":
        alternatives.append(root / "0" / "include")
    elif rel.startswith("0/include/"):
        alternatives.append(root / "0.orig" / "include" / rel.removeprefix("0/include/"))
    elif rel.startswith("0.orig/include/"):
        alternatives.append(root / "0" / "include" / rel.removeprefix("0.orig/include/"))
    for candidate in alternatives:
        if candidate.is_file():
            return candidate.resolve()
    return None


def normalize_nonwall_wall_function_patch_types(
    case_path: str | Path,
    *,
    field_paths: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Downgrade wall-function patchFields on mesh patches that are not walls."""

    tool_name = "normalize_nonwall_wall_function_patch_types"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = Path(case_path).resolve()
        boundary_path = find_mesh_boundary_file(root)
        if boundary_path is None:
            raise ToolError("constant/polyMesh/boundary is missing")
        mesh_types = {str(item["name"]): str(item.get("type") or "") for item in parse_boundary_file(read_text(boundary_path))}
        targets = _boundary_field_targets(case_path, field_paths)
        changed_files: list[dict[str, object]] = []
        normalized_patches: list[dict[str, object]] = []
        backups: list[str] = []
        for relative_path, target in targets:
            before = read_text(target)
            after = before
            field_name = Path(relative_path).name
            changed_locations: set[str] = set()
            for patch_name, patch_body, replacement_type in _nonwall_wall_function_updates(before, field_name, mesh_types):
                after = patch_boundary_field_block(after, patch_name, patch_body)
                changed_locations.add(f"boundaryField/{patch_name}")
                normalized_patches.append(
                    {
                        "relative_path": relative_path,
                        "patch_name": patch_name,
                        "replacement_type": replacement_type,
                        "mesh_patch_type": mesh_types.get(patch_name),
                    }
                )
            if after == before:
                continue
            validation = _validate_patched_content(
                action_id,
                tool_name,
                case_path,
                relative_path,
                after,
                relevant_locations=changed_locations,
            )
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                    "normalized_patch_count": len(changed_locations),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_patches": normalized_patches,
                "normalized_patch_count": len(normalized_patches),
                "field_paths": [relative_path for relative_path, _target in targets],
            },
            diagnostics=[]
            if changed_files
            else [{"type": "no_change", "message": "No wall-function patchField was assigned to a non-wall mesh patch."}],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def normalize_openfoam2406_porosity_fvoptions(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Normalize narrow legacy porosity fvOptions patterns for OpenFOAM v2406."""

    tool_name = "normalize_openfoam2406_porosity_fvoptions"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        candidate_targets = [
            ("system/fvOptions", _editable_file(case_path, "system/fvOptions", must_exist=False)),
            ("constant/fvOptions", _editable_file(case_path, "constant/fvOptions", must_exist=False)),
        ]
        changed_files: list[dict[str, object]] = []
        normalized_blocks: list[dict[str, object]] = []
        backups: list[str] = []
        for relative_path, target in candidate_targets:
            if not target.is_file():
                continue
            before = read_text(target)
            after = before
            for block_name, block_body, changes in _porosity_fvoption_updates(before):
                after = _patch_dictionary_block_text(relative_path, after, block_name, block_body)
                normalized_blocks.append(
                    {
                        "relative_path": relative_path,
                        "block_name": block_name,
                        "changes": changes,
                    }
                )
            if after == before:
                continue
            validation = _validate_patched_content(action_id, tool_name, case_path, relative_path, after)
            if validation:
                return validation
            backup = _write_with_backup(target, after)
            backups.append(str(backup))
            changed_files.append(
                {
                    "target_path": str(target),
                    "relative_path": relative_path,
                    "backup_path": str(backup),
                    "before_sha256": _sha256(before),
                    "after_sha256": _sha256(after),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "changed": bool(changed_files),
                "changed_files": changed_files,
                "backup_paths": backups,
                "normalized_blocks": normalized_blocks,
                "normalized_block_count": len(normalized_blocks),
            },
            diagnostics=[]
            if changed_files
            else [{"type": "no_change", "message": "No supported legacy porosity fvOptions pattern was found."}],
        )
    except ToolError as exc:
        return _invalid(action_id, tool_name, exc)


def _editable_file(case_path: str | Path, relative_path: str | Path, *, must_exist: bool) -> Path:
    rel = Path(relative_path).as_posix()
    if rel.startswith(PROTECTED_RELATIVE_PREFIXES):
        raise ToolError(f"refusing to patch protected mesh path: {rel}")
    return resolve_relative_case_file(case_path, relative_path, must_exist=must_exist)


def _normalize_relaxation_factors_alias_text(text: str) -> tuple[str, dict[str, object] | None]:
    alias_pattern = re.compile(
        r"(?m)^([ \t]*)relaxationFactors[ \t]*\{[ \t]*\$([A-Za-z_][\w.\-]*)[ \t]*\}[ \t]*$"
    )
    matches = list(alias_pattern.finditer(text))
    if not matches:
        cleaned = _remove_commented_relaxation_factor_aliases(text)
        return cleaned, None if cleaned == text else {"removed_commented_aliases": True}
    if len(matches) > 1:
        raise ToolError("multiple active relaxationFactors aliases found; refusing ambiguous normalization")
    relaxation_blocks = [block for block in named_blocks(text) if block.name == "relaxationFactors"]
    if len(relaxation_blocks) > 1:
        raise ToolError("multiple relaxationFactors blocks found; refusing ambiguous normalization")
    match = matches[0]
    source_block_name = match.group(2)
    if not source_block_name.startswith("relaxationFactors-"):
        raise ToolError(f"relaxationFactors alias points to unsupported source block: {source_block_name}")
    source_block = find_named_block(text, source_block_name)
    if not source_block:
        raise ToolError(f"relaxationFactors alias source block is missing: {source_block_name}")
    if not source_block.body.strip():
        raise ToolError(f"relaxationFactors alias source block is empty: {source_block_name}")
    indent = match.group(1)
    body = source_block.body.rstrip()
    replacement = f"{indent}relaxationFactors\n{indent}{{\n{body}\n{indent}}}"
    after = text[: match.start()] + replacement + text[match.end() :]
    after = _remove_commented_relaxation_factor_aliases(after)
    return after, {
        "target_block": "relaxationFactors",
        "source_block": source_block_name,
        "source_body_sha256": _sha256(source_block.body.strip()),
        "removed_commented_aliases": after != text[: match.start()] + replacement + text[match.end() :],
    }


def _remove_commented_relaxation_factor_aliases(text: str) -> str:
    return re.sub(
        r"(?m)^[ \t]*//[ \t]*relaxationFactors[ \t]*\{[ \t]*\$[A-Za-z_][\w.\-]*[ \t]*\}[ \t]*(?:\r?\n)?",
        "",
        text,
    )


def _boundary_field_targets(
    case_path: str | Path,
    field_paths: list[str] | None,
) -> list[tuple[str, Path]]:
    if field_paths:
        targets: list[tuple[str, Path]] = []
        for item in field_paths:
            rel = Path(str(item)).as_posix()
            if not rel.startswith("0/"):
                raise ToolError(f"field_paths entries must be 0/ field files: {rel}")
            targets.append((rel, _editable_file(case_path, rel, must_exist=True)))
        return targets
    root = Path(case_path)
    zero_dir = root / "0"
    if not zero_dir.is_dir():
        raise ToolError("0/ directory is missing")
    targets = []
    for path in sorted(zero_dir.iterdir()):
        if not path.is_file() or path.name.endswith(".bak"):
            continue
        targets.append((path.relative_to(root).as_posix(), path))
    return targets


def _flatten_anonymous_nested_patch_bodies(text: str) -> tuple[str, list[str]]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return text, []
    body = boundary.body
    replacements: list[tuple[int, int, str, str]] = []
    for block in named_blocks(body):
        stripped_body = _strip_foam_line_comments(block.body).lstrip()
        if not stripped_body.startswith("{"):
            continue
        inner = _strip_single_anonymous_outer_block_preserving_entries(block.body)
        if inner is None:
            continue
        replacement = f"    {block.name}\n    {{\n{_indent(inner.rstrip(), 8)}\n    }}"
        replacements.append((block.start, block.end, replacement, block.name))
    if not replacements:
        return text, []
    new_body = body
    changed_patches: list[str] = []
    for start, end, replacement, patch_name in sorted(replacements, reverse=True):
        new_body = new_body[:start] + replacement + new_body[end:]
        changed_patches.append(patch_name)
    changed_patches.reverse()
    return text[: boundary.start] + "boundaryField\n{" + new_body + "\n}" + text[boundary.end :], changed_patches


def _required_value_patch_updates(text: str, root: Path | None = None) -> list[tuple[str, str, list[str]]]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    internal_field = primitive_entry(text, "internalField")
    gamma_source = _compressible_gamma_value(root, text)
    updates: list[tuple[str, str, list[str]]] = []
    for block in named_blocks(boundary.body):
        entries = primitive_entries(re.sub(r";\s*", ";\n", block.body))
        patch_type = entries.get("type")
        if not patch_type:
            continue
        body = block.body
        added: list[str] = []
        value_source = entries.get("value") or entries.get("p0") or internal_field
        if _patch_type_requires_value_entry(patch_type) and "value" not in entries and value_source:
            body = replace_or_add_dictionary_entry(body, "value", value_source)
            added.append("value")
        if patch_type == "freestreamVelocity" and "freestreamValue" not in entries and value_source:
            body = replace_or_add_dictionary_entry(body, "freestreamValue", value_source)
            added.append("freestreamValue")
        if patch_type == "freestreamPressure" and "freestreamValue" not in entries and value_source:
            body = replace_or_add_dictionary_entry(body, "freestreamValue", value_source)
            added.append("freestreamValue")
        if patch_type == "inletOutlet" and "inletValue" not in entries and value_source:
            body = replace_or_add_dictionary_entry(body, "inletValue", value_source)
            added.append("inletValue")
        if patch_type == "inletOutlet" and "value" not in entries and value_source:
            body = replace_or_add_dictionary_entry(body, "value", value_source)
            added.append("value")
        if (
            patch_type == "uniformFixedValue"
            and "uniformValue" not in entries
            and find_named_block(body, "uniformValue") is None
            and value_source
        ):
            body = replace_or_add_dictionary_entry(body, "uniformValue", _uniform_value_from_field_value(value_source))
            added.append("uniformValue")
        if patch_type == "totalPressure":
            if "p0" not in entries and value_source:
                body = replace_or_add_dictionary_entry(body, "p0", value_source)
                added.append("p0")
            if "value" not in entries and value_source:
                body = replace_or_add_dictionary_entry(body, "value", value_source)
                added.append("value")
            if root is not None and _case_has_thermophysical_model(root) and "gamma" not in entries and gamma_source:
                body = replace_or_add_dictionary_entry(body, "gamma", gamma_source)
                added.append("gamma")
        if patch_type == "totalTemperature":
            if "T0" not in entries and value_source:
                body = replace_or_add_dictionary_entry(body, "T0", value_source)
                added.append("T0")
            if "value" not in entries and value_source:
                body = replace_or_add_dictionary_entry(body, "value", value_source)
                added.append("value")
            if root is not None and _case_has_thermophysical_model(root) and "gamma" not in entries and gamma_source:
                body = replace_or_add_dictionary_entry(body, "gamma", gamma_source)
                added.append("gamma")
        if patch_type == "waveTransmissive":
            if root is not None and _case_has_thermophysical_model(root) and "gamma" not in entries and gamma_source:
                body = replace_or_add_dictionary_entry(body, "gamma", gamma_source)
                added.append("gamma")
        if added:
            updates.append((block.name, body, added))
    return updates


def _compressible_gamma_value(root: Path | None, field_text: str) -> str | None:
    boundary = find_named_block(field_text, "boundaryField")
    if boundary:
        for block in named_blocks(boundary.body):
            entries = primitive_entries(re.sub(r";\s*", ";\n", block.body))
            gamma = entries.get("gamma")
            if gamma:
                return gamma
    if root is None:
        return None
    gamma = _perfect_gas_gamma(root)
    if gamma is None:
        return None
    return f"{gamma:.8g}"


def _suggest_air_like_const_transport_mu(text: str) -> float | None:
    thermo_type = find_named_block(text, "thermoType")
    if thermo_type:
        thermo_entries = primitive_entries(re.sub(r";\s*", ";\n", thermo_type.body))
        if thermo_entries.get("transport") != "const":
            return None
        if thermo_entries.get("equationOfState") != "perfectGas":
            return None
    mixture = find_named_block(text, "mixture")
    if not mixture:
        return None
    specie = find_named_block(mixture.body, "specie")
    thermodynamics = find_named_block(mixture.body, "thermodynamics")
    transport = find_named_block(mixture.body, "transport")
    if not specie or not thermodynamics or not transport:
        return None
    mu = _float_literal(primitive_entries(re.sub(r";\s*", ";\n", transport.body)).get("mu"))
    if mu is None or mu > 0:
        return None
    mol_weight = _float_literal(primitive_entries(re.sub(r";\s*", ";\n", specie.body)).get("molWeight"))
    cp = _float_literal(primitive_entries(re.sub(r";\s*", ";\n", thermodynamics.body)).get("Cp"))
    if mol_weight is None or cp is None:
        return None
    if 27.0 <= mol_weight <= 30.5 and 900.0 <= cp <= 1100.0:
        return 1.8e-05
    return None


def _replace_const_transport_mu(text: str, mu: float) -> tuple[str, bool]:
    mixture = find_named_block(text, "mixture")
    if not mixture:
        raise ToolError("thermophysicalProperties mixture block is missing")
    transport = find_named_block(mixture.body, "transport")
    if not transport:
        raise ToolError("thermophysicalProperties mixture/transport block is missing")
    entries = primitive_entries(re.sub(r";\s*", ";\n", transport.body))
    current_mu = _float_literal(entries.get("mu"))
    if current_mu is None or current_mu > 0:
        return text, False
    transport_body = replace_or_add_dictionary_entry(transport.body, "mu", f"{mu:.8g}")
    mixture_body = replace_named_block_body(mixture.body, "transport", transport_body)
    return replace_named_block_body(text, "mixture", mixture_body), True


def _perfect_gas_gamma(root: Path) -> float | None:
    constant = root / "constant"
    if not constant.is_dir():
        return None
    for thermo_path in sorted(constant.glob("thermophysicalProperties*")):
        if not thermo_path.is_file():
            continue
        text = read_text(thermo_path)
        thermo_type = find_named_block(text, "thermoType")
        if thermo_type:
            thermo_entries = primitive_entries(re.sub(r";\s*", ";\n", thermo_type.body))
            if thermo_entries.get("equationOfState") != "perfectGas":
                continue
            if thermo_entries.get("thermo") not in {None, "hConst"}:
                continue
        elif "perfectGas" not in text:
            continue
        thermodynamics = find_named_block(text, "thermodynamics")
        specie = find_named_block(text, "specie")
        if not thermodynamics or not specie:
            continue
        cp = _float_literal(primitive_entries(re.sub(r";\s*", ";\n", thermodynamics.body)).get("Cp"))
        mol_weight = _float_literal(primitive_entries(re.sub(r";\s*", ";\n", specie.body)).get("molWeight"))
        if cp is None or mol_weight is None or cp <= 0 or mol_weight <= 0:
            continue
        gas_constant = UNIVERSAL_GAS_CONSTANT_BY_KMOL / mol_weight
        cv = cp - gas_constant
        if cv <= 0:
            continue
        return cp / cv
    return None


def _float_literal(raw: str | None) -> float | None:
    if raw is None:
        return None
    value = raw.strip()
    if value.startswith("uniform "):
        value = value.split(None, 1)[1].strip()
    try:
        return float(value)
    except ValueError:
        return None


def _patch_type_requires_value_entry(patch_type: str) -> bool:
    if patch_type in {"calculated", "fixedValue"}:
        return True
    return patch_type.endswith("WallFunction")


def _uniform_value_from_field_value(value: str) -> str:
    stripped = value.strip()
    match = re.fullmatch(r"uniform\s+(.+)", stripped)
    if match:
        return f"constant {match.group(1).strip()}"
    return stripped


def _nonwall_wall_function_updates(
    text: str,
    field_name: str,
    mesh_types: dict[str, str],
) -> list[tuple[str, str, str]]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return []
    internal_field = primitive_entry(text, "internalField")
    updates: list[tuple[str, str, str]] = []
    for block in named_blocks(boundary.body):
        entries = primitive_entries(block.body)
        patch_type = entries.get("type")
        mesh_type = mesh_types.get(block.name)
        alias_replacement = _unregistered_patch_type_alias_replacement(patch_type)
        if alias_replacement:
            body = _replace_patch_type_preserving_entries(block.body, alias_replacement)
            if _patch_type_requires_value_entry(alias_replacement) and "value" not in entries:
                value = entries.get("value") or internal_field or "uniform 0"
                body = replace_or_add_dictionary_entry(body, "value", value)
            updates.append((block.name, body, alias_replacement))
            continue
        if not patch_type or not patch_type.endswith("WallFunction") or mesh_type == "wall":
            continue
        replacement_type = _nonwall_wall_function_replacement_type(field_name)
        body = replace_or_add_dictionary_entry(block.body, "type", replacement_type)
        if _patch_type_requires_value_entry(replacement_type):
            value = entries.get("value") or internal_field or "uniform 0"
            body = replace_or_add_dictionary_entry(body, "value", value)
        updates.append((block.name, body, replacement_type))
    return updates


def _unregistered_patch_type_alias_replacement(patch_type: str | None) -> str | None:
    aliases = {
        "nutWallFunction": "nutUWallFunction",
        "nuTildaWallFunction": "fixedValue",
        "nutSpalartAllmarasWallFunction": "nutUWallFunction",
        "compressible::nutkWallFunction": "nutkWallFunction",
        "compressible::kqRWallFunction": "kqRWallFunction",
        "compressible::epsilonWallFunction": "epsilonWallFunction",
    }
    return aliases.get(str(patch_type or ""))


def _nonwall_wall_function_replacement_type(field_name: str) -> str:
    base = field_name.split(".")[0]
    if base in {"nut", "alphat", "mut", "muEff", "kappaEff"}:
        return "calculated"
    return "zeroGradient"


def _porosity_fvoption_updates(text: str) -> list[tuple[str, str, list[str]]]:
    updates: list[tuple[str, str, list[str]]] = []
    for block in named_blocks(text):
        if block.name == "FoamFile":
            continue
        entries = primitive_entries(block.body)
        block_type = entries.get("type")
        if not _looks_like_porosity_fvoption(block.name, block.body, block_type):
            continue
        body = block.body
        changes: list[str] = []
        if block_type == "explicitFixedCoeff":
            body = replace_or_add_dictionary_entry(body, "type", "explicitPorositySource")
            changes.append("type explicitFixedCoeff -> explicitPorositySource")
        legacy_coeffs = find_named_block(body, "explicitFixedCoeffCoeffs")
        if legacy_coeffs:
            body = replace_named_block_body(body, "explicitPorositySourceCoeffs", legacy_coeffs.body)
            body = remove_named_block(body, "explicitFixedCoeffCoeffs")
            changes.append("renamed explicitFixedCoeffCoeffs")
        coeffs = find_named_block(body, "explicitPorositySourceCoeffs")
        if coeffs:
            coeff_body = coeffs.body
            coeff_entries = _top_level_primitive_entries(coeff_body)
            for key in ("selectionMode", "cellZone", "fields"):
                value = primitive_entry(body, key)
                if value and key not in coeff_entries:
                    coeff_body = _prepend_top_level_primitive_entry(coeff_body, key, value)
                    body = _remove_top_level_primitive_entry(body, key)
                    changes.append(f"moved {key} into explicitPorositySourceCoeffs")
            model_type = _top_level_primitive_entry(coeff_body, "type")
            legacy_fixed_coeffs = _legacy_fixed_coeff_coeffs_block(coeff_body)
            normalized_model = _normalized_openfoam2406_porosity_model(model_type, coeff_body)
            if model_type != normalized_model and normalized_model is not None:
                if model_type is None and legacy_fixed_coeffs:
                    changes.append(f"added {normalized_model} porosity model type")
                else:
                    coeff_body = (
                        _prepend_top_level_primitive_entry(coeff_body, "type", normalized_model)
                        if model_type is None
                        else replace_or_add_dictionary_entry(coeff_body, "type", normalized_model)
                    )
                    if model_type:
                        changes.append(f"normalized porosity model type {model_type} -> {normalized_model}")
                    else:
                        changes.append(f"added {normalized_model} porosity model type")
            if legacy_fixed_coeffs and not find_named_block(coeff_body, "fixedCoeffCoeffs"):
                for key in ("d0", "d1", "d2", "f0", "f1", "f2", "rho", "e1", "e2", "e3"):
                    coeff_body = _remove_top_level_primitive_entry(coeff_body, key)
                coeff_body = remove_named_block(coeff_body, "coordSys")
                coeff_body = remove_named_block(coeff_body, "coordinateSystem")
                coeff_body = coeff_body.rstrip() + "\n\n" + legacy_fixed_coeffs + "\n"
                changes.append("converted legacy d0/d1/d2/f0/f1/f2 rows into fixedCoeffCoeffs")
            if _top_level_primitive_entry(coeff_body, "type") is None and find_named_block(coeff_body, "fixedCoeffCoeffs"):
                coeff_body = _prepend_top_level_primitive_entry(coeff_body, "type", "fixedCoeff")
                changes.append("added fixedCoeff porosity model type")
            normalized_darcy = _normalized_darcy_forchheimer_coeffs_body(coeff_body)
            if normalized_darcy and normalized_darcy != coeff_body:
                coeff_body = normalized_darcy
                changes.append("converted DarcyForchheimer tensor-style d/f coefficients to OpenFOAM vector coefficients")
            body = replace_named_block_body(body, "explicitPorositySourceCoeffs", coeff_body)
        if changes:
            updates.append((block.name, body, changes))
    return updates


def _looks_like_porosity_fvoption(block_name: str, body: str, block_type: str | None) -> bool:
    if block_type in {"explicitFixedCoeff", "explicitPorositySource"}:
        return True
    lowered = f"{block_name}\n{body}".lower()
    return "porosity" in lowered and (
        "explicitfixedcoeffcoeffs" in lowered
        or "explicitporositysourcecoeffs" in lowered
        or "fixedcoeffcoeffs" in lowered
    )


def _normalized_openfoam2406_porosity_model(model_type: str | None, coeff_body: str) -> str | None:
    if model_type == "Darcy-Forchheimer":
        return "DarcyForchheimer"
    if model_type == "explicitFixedCoeff" and find_named_block(coeff_body, "fixedCoeffCoeffs"):
        return "fixedCoeff"
    if model_type:
        return model_type
    if find_named_block(coeff_body, "fixedCoeffCoeffs"):
        return "fixedCoeff"
    if _legacy_fixed_coeff_coeffs_block(coeff_body):
        return "fixedCoeff"
    entries = _top_level_primitive_entries(coeff_body)
    if {"d", "f"}.issubset(entries):
        return "DarcyForchheimer"
    return None


def _legacy_fixed_coeff_coeffs_block(coeff_body: str) -> str | None:
    entries = _top_level_primitive_entries(coeff_body)
    required = ("d0", "d1", "d2", "f0", "f1", "f2")
    if not all(key in entries for key in required):
        return None
    rows = {key: _last_parenthesized_numbers(entries[key]) for key in required}
    if any(value is None for value in rows.values()):
        return None
    assert all(value is not None for value in rows.values())
    if not _rows_are_diagonal(rows["d0"], rows["d1"], rows["d2"]):
        return None
    if not _rows_are_diagonal(rows["f0"], rows["f1"], rows["f2"]):
        return None
    alpha = (rows["f0"][0], rows["f1"][1], rows["f2"][2])
    beta = (rows["d0"][0], rows["d1"][1], rows["d2"][2])
    rho_ref = entries.get("rho", "1").strip()
    coord = find_named_block(coeff_body, "coordinateSystem") or find_named_block(coeff_body, "coordSys")
    coord_block = ""
    if coord:
        coord_block = (
            "\n\n        coordinateSystem\n"
            "        {\n"
            + _indent_block(coord.body.strip(), 12)
            + "\n        }"
        )
    elif entries.get("e1") and entries.get("e2"):
        coord_block = (
            "\n\n        coordinateSystem\n"
            "        {\n"
            "            type    cartesian;\n"
            "            origin  (0 0 0);\n"
            f"            e1      {entries['e1'].strip()};\n"
            f"            e2      {entries['e2'].strip()};\n"
            "        }"
        )
    return (
        "        fixedCoeffCoeffs\n"
        "        {\n"
        f"            alpha       {_format_vector(alpha)};\n"
        f"            beta        {_format_vector(beta)};\n"
        f"            rhoRef      {rho_ref};"
        f"{coord_block}\n"
        "        }"
    )


def _last_parenthesized_vector(value: str) -> tuple[float, float, float] | None:
    numbers = _last_parenthesized_numbers(value)
    if numbers is None or len(numbers) != 3:
        return None
    return (numbers[0], numbers[1], numbers[2])


def _last_parenthesized_numbers(value: str) -> tuple[float, ...] | None:
    matches = re.findall(r"\(([^()]*)\)", value)
    if not matches:
        return None
    parts = matches[-1].split()
    if len(parts) < 3:
        return None
    try:
        return tuple(float(part) for part in parts)
    except ValueError:
        return None


def _rows_are_diagonal(
    row0: tuple[float, ...],
    row1: tuple[float, ...],
    row2: tuple[float, ...],
) -> bool:
    tolerance = 1e-12
    off_diagonal = (row0[1], row0[2], row1[0], row1[2], row2[0], row2[1])
    return all(abs(value) <= tolerance for value in off_diagonal)


def _format_vector(values: tuple[float, float, float]) -> str:
    return "(" + " ".join(_format_scalar(value) for value in values) + ")"


def _format_scalar(value: float) -> str:
    return f"{value:g}"


def _indent_block(text: str, spaces: int) -> str:
    prefix = " " * spaces
    return "\n".join(prefix + line if line.strip() else line for line in text.splitlines())


def _normalized_darcy_forchheimer_coeffs_body(coeff_body: str) -> str | None:
    model_type = _top_level_primitive_entry(coeff_body, "type")
    if model_type != "DarcyForchheimer":
        return None
    block = find_named_block(coeff_body, "DarcyForchheimerCoeffs")
    if not block:
        return None
    body = block.body
    changed = False
    for key in ("d", "f"):
        value = _top_level_primitive_entry(body, key)
        normalized = _diagonal_tensor_vector_to_vector(value) if value else None
        if normalized:
            body = replace_or_add_dictionary_entry(body, key, normalized)
            changed = True
    if not changed:
        return coeff_body
    return replace_named_block_body(coeff_body, "DarcyForchheimerCoeffs", body)


def _diagonal_tensor_vector_to_vector(value: str | None) -> str | None:
    if not value:
        return None
    numbers = _last_parenthesized_numbers(value)
    if numbers is None or len(numbers) != 9:
        return None
    tolerance = 1e-12
    off_diagonal = (numbers[1], numbers[2], numbers[3], numbers[5], numbers[6], numbers[7])
    if any(abs(item) > tolerance for item in off_diagonal):
        return None
    return _format_vector((numbers[0], numbers[4], numbers[8]))


def _normalize_turbulence_model_text(text: str) -> tuple[str, list[dict[str, object]]]:
    after = text
    normalized_entries: list[dict[str, object]] = []
    for block_name, model_key in (("RAS", "RASModel"), ("LES", "LESModel")):
        block = find_named_block(after, block_name)
        if not block:
            continue
        body = block.body
        for key in (model_key, "model"):
            value = _top_level_primitive_entry(body, key)
            normalized = _normalized_turbulence_model_token(value)
            if normalized and normalized != value:
                body = replace_or_add_dictionary_entry(body, key, normalized)
                normalized_entries.append(
                    {
                        "block_name": block_name,
                        "entry_name": key,
                        "previous_model": value,
                        "new_model": normalized,
                    }
                )
        if body != block.body:
            after = replace_named_block_body(after, block_name, body)
    for key in ("RASModel", "LESModel"):
        value = _top_level_primitive_entry(after, key)
        normalized = _normalized_turbulence_model_token(value)
        if normalized and normalized != value:
            after = replace_or_add_dictionary_entry(after, key, normalized)
            normalized_entries.append(
                {
                    "block_name": None,
                    "entry_name": key,
                    "previous_model": value,
                    "new_model": normalized,
                }
            )
    return after, normalized_entries


def _normalized_turbulence_model_token(value: str | None) -> str | None:
    if not value:
        return None
    compact = re.sub(r"[^A-Za-z0-9]+", "", value).lower()
    aliases = {
        "standardkepsilon": "kEpsilon",
        "kepsilon": "kEpsilon",
        "kespilon": "kEpsilon",
        "rngkepsilon": "RNGkEpsilon",
        "realizablekepsilon": "realizableKE",
        "komegasst": "kOmegaSST",
        "komega": "kOmega",
        "spalartallmaras": "SpalartAllmaras",
        "spalartallmarasdns": "SpalartAllmaras",
        "smagorinsky": "Smagorinsky",
    }
    return aliases.get(compact)


def _infer_pressure_reference_value(case_path: str | Path) -> str:
    p_path = Path(case_path) / "0" / "p"
    if p_path.is_file():
        value = primitive_entry(read_text(p_path), "internalField")
        match = re.fullmatch(r"uniform\s+([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)", str(value or "").strip())
        if match:
            return match.group(1)
    return "0"


def _top_level_primitive_entry(text: str, key: str) -> str | None:
    return _top_level_primitive_entries(text).get(key)


def _top_level_primitive_entries(text: str) -> dict[str, str]:
    masked = _mask_nested_brace_content(text)
    return primitive_entries(re.sub(r";\s*", ";\n", masked))


def _mask_nested_brace_content(text: str) -> str:
    chars = list(text)
    depth = 0
    for index, char in enumerate(chars):
        if char == "{":
            depth += 1
            continue
        if char == "}":
            depth = max(0, depth - 1)
            continue
        if depth > 0 and char != "\n":
            chars[index] = " "
    return "".join(chars)


def _remove_top_level_primitive_entry(text: str, key: str) -> str:
    pattern = re.compile(rf"^[ \t]*{re.escape(key)}[ \t]+[^;{{}}\n]+;[ \t]*$")
    lines = text.splitlines(keepends=True)
    depth = 0
    for index, line in enumerate(lines):
        stripped_line = line.rstrip("\r\n")
        if depth == 0 and pattern.match(stripped_line):
            del lines[index]
            return "".join(lines)
        for char in _strip_foam_line_comments(line):
            if char == "{":
                depth += 1
            elif char == "}":
                depth = max(0, depth - 1)
    return text


def _normalize_duplicate_top_level_primitives(
    text: str,
    *,
    keys: set[str],
) -> tuple[str, list[dict[str, object]]]:
    lines = text.splitlines(keepends=True)
    occurrences: dict[str, list[tuple[int, str]]] = {}
    depth = 0
    key_pattern = r'(?:"[^"\n]+"|[A-Za-z_][\w.\-]*)'
    entry_pattern = re.compile(rf"^\s*({key_pattern})\s+([^;{{}}\n]+);\s*$")
    for index, line in enumerate(lines):
        stripped_for_depth = _strip_foam_line_comments(line)
        if depth == 0:
            match = entry_pattern.match(stripped_for_depth)
            if match:
                key = match.group(1).strip('"')
                if key in keys:
                    occurrences.setdefault(key, []).append((index, match.group(2).strip()))
        depth += stripped_for_depth.count("{")
        depth -= stripped_for_depth.count("}")
        if depth < 0:
            depth = 0
    remove_indices: set[int] = set()
    removed: list[dict[str, object]] = []
    for key, items in sorted(occurrences.items()):
        if len(items) < 2:
            continue
        effective_line, effective_value = items[-1]
        for line_index, value in items[:-1]:
            remove_indices.add(line_index)
            removed.append(
                {
                    "key": key,
                    "removed_line": line_index + 1,
                    "removed_value": value,
                    "effective_line": effective_line + 1,
                    "effective_value": effective_value,
                }
            )
    if not remove_indices:
        return text, []
    return "".join(line for index, line in enumerate(lines) if index not in remove_indices), removed


def _prepend_top_level_primitive_entry(text: str, key: str, value: str) -> str:
    leading = re.match(r"^\s*", text).group(0)
    indent = leading.splitlines()[-1] if "\n" in leading else leading
    return f"{leading}{indent}{key} {value};\n{text[len(leading):]}"


def _strip_single_anonymous_outer_block_preserving_entries(body: str) -> str | None:
    candidate = body.strip()
    if not candidate.startswith("{") or not candidate.endswith("}"):
        return None
    depth = 0
    for index, char in enumerate(candidate):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                if index == len(candidate) - 1:
                    return candidate[1:index].strip()
                return None
    return None


def _strip_foam_line_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return re.sub(r"//.*", "", text)


def _indent(text: str, spaces: int) -> str:
    prefix = " " * spaces
    return "\n".join(prefix + line if line.strip() else line for line in text.splitlines())


def _cell_zone_names(root: Path) -> set[str]:
    path = root / "constant" / "polyMesh" / "cellZones"
    if not path.is_file():
        return set()
    text = read_text(path)
    names = {block.name for block in named_blocks(text) if block.name != "FoamFile"}
    for match in re.finditer(r"\bnames\s+\d+\s*\(([^)]*)\)", text):
        names.update(item for item in re.findall(r"[A-Za-z_][A-Za-z0-9_.-]*", match.group(1)))
    names.update(
        match.group(1)
        for match in re.finditer(
            r"(?:^|[\n(])\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*\{\s*type\s+cellZone\s*;",
            text,
        )
        if match.group(1) != "FoamFile"
    )
    return names


def _normalize_patch_entry_key(relative_path: str, key: str) -> str:
    normalized_key = str(key).strip()
    if Path(relative_path).as_posix() != "system/fvSchemes":
        return normalized_key
    dotted_key = _normalize_fvschemes_dotted_key(normalized_key)
    if dotted_key != normalized_key:
        return dotted_key
    if "/" in normalized_key:
        return normalized_key
    route = _fvschemes_entry_parent(normalized_key)
    if route is None:
        return normalized_key
    return f"{route}/{normalized_key}"


def _normalize_fvschemes_dotted_key(key: str) -> str:
    for parent in (
        "ddtSchemes",
        "gradSchemes",
        "divSchemes",
        "laplacianSchemes",
        "interpolationSchemes",
        "snGradSchemes",
        "fluxRequired",
    ):
        prefix = f"{parent}."
        if key.startswith(prefix):
            child = key[len(prefix) :].strip()
            if child:
                return f"{parent}/{child}"
    return key


def _fvschemes_entry_parent(key: str) -> str | None:
    scheme_routes = (
        (r"^div\s*\(", "divSchemes"),
        (r"^laplacian\s*\(", "laplacianSchemes"),
        (r"^grad\s*\(", "gradSchemes"),
        (r"^ddt\s*\(", "ddtSchemes"),
        (r"^interpolate\s*\(", "interpolationSchemes"),
        (r"^snGrad\s*\(", "snGradSchemes"),
    )
    for pattern, parent in scheme_routes:
        if re.match(pattern, key):
            return parent
    return None


def _write_with_backup(target: Path, content: str) -> Path:
    backup = target.with_name(f"{target.name}.bak")
    backup.write_text(read_text(target), encoding="utf-8")
    target.write_text(content, encoding="utf-8")
    return backup


def _validate_patched_content(
    action_id: str,
    tool_name: str,
    case_path: str | Path,
    relative_path: str | Path,
    content: str,
    relevant_locations: set[str] | None = None,
) -> MCPResult | None:
    result = validate_openfoam_file_content(case_path, relative_path, content, enforce_mesh_coverage=False)
    if result.status == "success":
        return None
    diagnostics = _relevant_post_patch_diagnostics(result.diagnostics, relative_path, relevant_locations)
    if not diagnostics:
        return None
    return MCPResult(
        action_id=action_id,
        tool_name=tool_name,
        status="failed",
        artifacts={
            **result.artifacts,
            "relative_path": Path(relative_path).as_posix(),
            "blocked_write": True,
        },
        diagnostics=[
            {
                **diagnostic,
                "type": f"post_patch_{diagnostic.get('type', 'validation_failed')}",
            }
            for diagnostic in diagnostics
        ],
    )


def _relevant_post_patch_diagnostics(
    diagnostics: list[dict[str, object]],
    relative_path: str | Path,
    relevant_locations: set[str] | None,
) -> list[dict[str, object]]:
    normalized_path = Path(relative_path).as_posix()
    if not normalized_path.startswith("0/"):
        diagnostics = [
            diagnostic
            for diagnostic in diagnostics
            if diagnostic.get("type")
            not in {
                "missing_boundary_field",
                "boundary_field_inconsistent",
                "boundary_field_patch_type_mismatch",
                "boundary_field_patch_count_mismatch",
                "calculated_patch_missing_value",
            }
        ]
    if relevant_locations is None:
        return diagnostics
    global_types = {
        "dictionary_brace_mismatch",
        "dictionary_text_encoding_risk",
        "dictionary_block_path_literal",
        "dictionary_redundant_nested_block",
        "dictionary_anonymous_nested_block",
        "dictionary_line_continuation_artifact",
        "dictionary_quoted_macro_reference",
        "boundary_field_anonymous_nested_patch_body",
    }
    relevant: list[dict[str, object]] = []
    for diagnostic in diagnostics:
        if diagnostic.get("type") in global_types:
            relevant.append(diagnostic)
            continue
        if diagnostic.get("location") in relevant_locations:
            relevant.append(diagnostic)
    return relevant


def _patch_result(
    action_id: str,
    tool_name: str,
    target: Path,
    before: str,
    after: str,
    backup: Path,
) -> MCPResult:
    changed = before != after
    return MCPResult(
        action_id=action_id,
        tool_name=tool_name,
        status="success",
        artifacts={
            "target_path": str(target),
            "backup_path": str(backup),
            "changed": changed,
            "before_sha256": _sha256(before),
            "after_sha256": _sha256(after),
        },
    )


def _invalid(action_id: str, tool_name: str, exc: ToolError) -> MCPResult:
    return MCPResult(
        action_id=action_id,
        tool_name=tool_name,
        status="failed",
        diagnostics=[{"type": "invalid_request", "message": str(exc)}],
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
