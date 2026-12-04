from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from evocfd.contracts import MCPResult

from .common import ToolError, find_mesh_boundary_file, read_text, resolve_case_path
from .field_dimension_contracts import has_perfect_gas_thermo, uniform_scalar_internal_field
from .foam_dict import (
    find_named_block,
    named_blocks,
    normalize_fvsolution_solver_block_body,
    primitive_entries,
    primitive_entry,
    replace_or_add_dictionary_entry,
    replace_named_block_body,
)
from .rans_model_contracts import rans_model_contract
from .thermophysical_contracts import perfect_gas_sensible_internal_energy_for_temperature


@dataclass(frozen=True)
class SolverFieldContract:
    source_file: str
    model_family: str
    phase: str | None
    required_fields: frozenset[str]
    incompatible_fields: frozenset[str]

    def as_artifact(self) -> dict[str, object]:
        return {
            "source_file": self.source_file,
            "model_family": self.model_family,
            "phase": self.phase,
            "required_fields": sorted(self.required_fields),
            "incompatible_fields": sorted(self.incompatible_fields),
        }


def set_simple_numerical_stabilization(
    case_path: str | Path,
    *,
    p_relaxation: float = 0.1,
    equation_relaxation: float = 0.5,
    n_non_orthogonal_correctors: int = 2,
    action_id: str | None = None,
) -> MCPResult:
    """Apply a bounded SIMPLE stabilization patch to system/fvSolution.

    This tool intentionally does not change physical values, turbulence models, or
    discretization schemes. It only tightens relaxation and non-orthogonal
    correction controls that are already mechanical OpenFOAM solver controls.
    """

    tool_name = "set_simple_numerical_stabilization"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        fv_solution = root / "system" / "fvSolution"
        if not fv_solution.is_file():
            raise ToolError("system/fvSolution is missing")
        p_relaxation = _bounded_float(p_relaxation, low=0.05, high=0.3, name="p_relaxation")
        equation_relaxation = _bounded_float(
            equation_relaxation,
            low=0.2,
            high=0.7,
            name="equation_relaxation",
        )
        n_non_orthogonal_correctors = max(1, min(int(n_non_orthogonal_correctors), 4))

        before_text = read_text(fv_solution)
        text = _remove_commented_relaxation_aliases(_expand_active_relaxation_alias(before_text))
        changed: dict[str, dict[str, object | None]] = {}
        text, entry_changed = _set_entry_if_safer(
            text,
            "SIMPLE/nNonOrthogonalCorrectors",
            str(n_non_orthogonal_correctors),
            min_value=n_non_orthogonal_correctors,
            numeric_mode="raise_minimum",
        )
        if entry_changed:
            changed["SIMPLE/nNonOrthogonalCorrectors"] = entry_changed

        text, entry_changed = _set_entry_if_safer(
            text,
            "relaxationFactors/fields/p",
            _format_float(p_relaxation),
            max_value=p_relaxation,
            numeric_mode="lower_maximum",
        )
        if entry_changed:
            changed["relaxationFactors/fields/p"] = entry_changed

        for field in _stabilized_equation_keys(root, text):
            text, entry_changed = _set_entry_if_safer(
                text,
                f"relaxationFactors/equations/{field}",
                _format_float(equation_relaxation),
                max_value=equation_relaxation,
                numeric_mode="lower_maximum",
            )
            if entry_changed:
                changed[f"relaxationFactors/equations/{field}"] = entry_changed

        if text != before_text:
            backup = fv_solution.with_suffix(fv_solution.suffix + ".bak")
            if not backup.exists():
                backup.write_text(before_text, encoding="utf-8")
            fv_solution.write_text(text, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/fvSolution",
                "changed": changed,
                "changed_count": len(changed),
                "backup_path": str(fv_solution.with_suffix(fv_solution.suffix + ".bak"))
                if text != before_text
                else None,
                "bounds": {
                    "p_relaxation": p_relaxation,
                    "equation_relaxation": equation_relaxation,
                    "n_non_orthogonal_correctors": n_non_orthogonal_correctors,
                },
            },
            diagnostics=[] if changed else [{"type": "no_change", "message": "fvSolution was already within requested bounds."}],
        )
    except (ToolError, ValueError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def set_field_relaxation_factors(
    case_path: str | Path,
    *,
    field_relaxations: dict[str, float] | None = None,
    equation_relaxations: dict[str, float] | None = None,
    mirror_blocks: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Lower selected SIMPLE relaxation factors for named fields only.

    This is a narrower startup-stability helper than
    set_simple_numerical_stabilization: it can reduce U, e, rho, or nuTilda
    independently when runtime evidence identifies one field family as the
    runaway variable. It never raises an existing relaxation value.
    """

    tool_name = "set_field_relaxation_factors"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        fv_solution = root / "system" / "fvSolution"
        if not fv_solution.is_file():
            raise ToolError("system/fvSolution is missing")
        field_relaxations = _validated_relaxation_map(
            field_relaxations or {},
            low=0.001,
            high=0.3,
            name="field_relaxations",
        )
        equation_relaxations = _validated_relaxation_map(
            equation_relaxations or {},
            low=0.001,
            high=0.7,
            name="equation_relaxations",
        )
        mirror_blocks = [str(item).strip() for item in (mirror_blocks or []) if str(item).strip()]
        for block in mirror_blocks:
            if not re.fullmatch(r"relaxationFactors(?:-[A-Za-z_][\w.\-]*)?", block):
                raise ToolError(f"unsupported relaxation mirror block: {block}")
        if not field_relaxations and not equation_relaxations:
            raise ToolError("at least one of field_relaxations or equation_relaxations is required")

        before_text = read_text(fv_solution)
        text = _remove_commented_relaxation_aliases(_expand_active_relaxation_alias(before_text))
        changed: dict[str, dict[str, object | None]] = {}
        target_blocks = ["relaxationFactors", *mirror_blocks]
        for block in target_blocks:
            for field, value in field_relaxations.items():
                for key in _relaxation_paths_for_field(text, block, "fields", field):
                    text, entry_changed = _set_entry_if_safer(
                        text,
                        key,
                        _format_float(value),
                        max_value=value,
                        numeric_mode="lower_maximum",
                    )
                    if entry_changed:
                        changed[key] = entry_changed
            for field, value in equation_relaxations.items():
                for key in _relaxation_paths_for_field(text, block, "equations", field):
                    text, entry_changed = _set_entry_if_safer(
                        text,
                        key,
                        _format_float(value),
                        max_value=value,
                        numeric_mode="lower_maximum",
                    )
                    if entry_changed:
                        changed[key] = entry_changed

        if text != before_text:
            backup = fv_solution.with_suffix(fv_solution.suffix + ".bak")
            if not backup.exists():
                backup.write_text(before_text, encoding="utf-8")
            fv_solution.write_text(text, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/fvSolution",
                "changed": changed,
                "changed_count": len(changed),
                "backup_path": str(fv_solution.with_suffix(fv_solution.suffix + ".bak"))
                if text != before_text
                else None,
                "bounds": {
                    "field_relaxations": field_relaxations,
                    "equation_relaxations": equation_relaxations,
                    "mirror_blocks": mirror_blocks,
                },
            },
            diagnostics=[] if changed else [{"type": "no_change", "message": "selected relaxation factors were already within requested bounds."}],
        )
    except (ToolError, ValueError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def raise_field_relaxation_factors(
    case_path: str | Path,
    *,
    field_relaxations: dict[str, float] | None = None,
    equation_relaxations: dict[str, float] | None = None,
    mirror_blocks: list[str] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Raise selected SIMPLE relaxation factors for stable slow convergence.

    This complements set_field_relaxation_factors, which only lowers factors for
    startup stabilization. Use this helper only when logs show no active
    divergence/FPE/NaN and residuals are improving too slowly under overly
    conservative relaxation controls.
    """

    tool_name = "raise_field_relaxation_factors"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        fv_solution = root / "system" / "fvSolution"
        if not fv_solution.is_file():
            raise ToolError("system/fvSolution is missing")
        field_relaxations = _validated_relaxation_map(
            field_relaxations or {},
            low=0.05,
            high=0.5,
            name="field_relaxations",
        )
        equation_relaxations = _validated_relaxation_map(
            equation_relaxations or {},
            low=0.2,
            high=0.8,
            name="equation_relaxations",
        )
        mirror_blocks = [str(item).strip() for item in (mirror_blocks or []) if str(item).strip()]
        for block in mirror_blocks:
            if not re.fullmatch(r"relaxationFactors(?:-[A-Za-z_][\w.\-]*)?", block):
                raise ToolError(f"unsupported relaxation mirror block: {block}")
        if not field_relaxations and not equation_relaxations:
            raise ToolError("at least one of field_relaxations or equation_relaxations is required")

        before_text = read_text(fv_solution)
        text = _remove_commented_relaxation_aliases(_expand_active_relaxation_alias(before_text))
        changed: dict[str, dict[str, object | None]] = {}
        target_blocks = ["relaxationFactors", *mirror_blocks]
        for block in target_blocks:
            for field, value in field_relaxations.items():
                for key in _relaxation_paths_for_field(text, block, "fields", field):
                    text, entry_changed = _set_entry_if_safer(
                        text,
                        key,
                        _format_float(value),
                        min_value=value,
                        numeric_mode="raise_minimum",
                    )
                    if entry_changed:
                        changed[key] = entry_changed
            for field, value in equation_relaxations.items():
                for key in _relaxation_paths_for_field(text, block, "equations", field):
                    text, entry_changed = _set_entry_if_safer(
                        text,
                        key,
                        _format_float(value),
                        min_value=value,
                        numeric_mode="raise_minimum",
                    )
                    if entry_changed:
                        changed[key] = entry_changed

        if text != before_text:
            backup = fv_solution.with_suffix(fv_solution.suffix + ".bak")
            if not backup.exists():
                backup.write_text(before_text, encoding="utf-8")
            fv_solution.write_text(text, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/fvSolution",
                "changed": changed,
                "changed_count": len(changed),
                "backup_path": str(fv_solution.with_suffix(fv_solution.suffix + ".bak"))
                if text != before_text
                else None,
                "bounds": {
                    "field_relaxations": field_relaxations,
                    "equation_relaxations": equation_relaxations,
                    "mirror_blocks": mirror_blocks,
                },
            },
            diagnostics=[] if changed else [{"type": "no_change", "message": "selected relaxation factors were already at or above requested targets."}],
        )
    except (ToolError, ValueError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def set_limit_velocity_startup_guard(
    case_path: str | Path,
    *,
    max_velocity: float = 500.0,
    action_id: str | None = None,
) -> MCPResult:
    """Add an OpenFOAM limitVelocity fvOption as a bounded startup guard.

    This is intended for compressible/high-speed smoke repair when runtime
    evidence shows early velocity/pressure/thermo runaway. It writes only
    constant/fvOptions, leaves physical boundary and initial values unchanged,
    and uses the generic OpenFOAM limitVelocity option.
    """

    tool_name = "set_limit_velocity_startup_guard"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        max_velocity = _bounded_float(float(max_velocity), low=1.0, high=5000.0, name="max_velocity")
        fv_options = root / "constant" / "fvOptions"
        had_fv_options = fv_options.is_file()
        before_text = read_text(fv_options) if fv_options.is_file() else _fvoptions_header()
        requested_body = f"""    type            limitVelocity;
    active          true;
    selectionMode   all;
    max             {_format_float(max_velocity)};
"""
        active_existing = _active_limit_velocity_blocks(before_text)
        for block_name, block_max in active_existing.items():
            if block_max is not None and block_max <= max_velocity:
                return MCPResult(
                    action_id=action_id,
                    tool_name=tool_name,
                    status="success",
                    artifacts={
                        "case_path": str(root),
                        "relative_path": "constant/fvOptions",
                        "changed": {},
                        "changed_count": 0,
                        "existing_active_block": block_name,
                        "existing_max_velocity": block_max,
                        "requested_max_velocity": max_velocity,
                    },
                    diagnostics=[
                        {
                            "type": "no_change",
                            "message": "An active limitVelocity block already provides an equal or stricter startup guard.",
                        }
                    ],
                )
        text = replace_named_block_body(before_text, "limitVelocityStartupGuard", requested_body)
        changed = {}
        if text != before_text:
            fv_options.parent.mkdir(parents=True, exist_ok=True)
            backup_path = fv_options.with_suffix(fv_options.suffix + ".bak")
            if fv_options.exists() and not backup_path.exists():
                backup_path.write_text(before_text, encoding="utf-8")
            fv_options.write_text(text, encoding="utf-8")
            changed["limitVelocityStartupGuard"] = {
                "before": "updated" if had_fv_options else None,
                "after": {"active": True, "selectionMode": "all", "max": max_velocity},
            }
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "constant/fvOptions",
                "changed": changed,
                "changed_count": len(changed),
                "max_velocity": max_velocity,
                "backup_path": str(fv_options.with_suffix(fv_options.suffix + ".bak"))
                if fv_options.exists() and text != before_text
                else None,
            },
            diagnostics=[] if changed else [{"type": "no_change", "message": "limitVelocity startup guard was already present."}],
        )
    except (ToolError, ValueError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def set_limit_temperature_startup_guard(
    case_path: str | Path,
    *,
    min_temperature: float = 101.0,
    max_temperature: float = 1000.0,
    action_id: str | None = None,
) -> MCPResult:
    """Add an OpenFOAM limitTemperature fvOption as a thermophysical startup guard."""

    tool_name = "set_limit_temperature_startup_guard"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        min_temperature = _bounded_float(float(min_temperature), low=1.0, high=5000.0, name="min_temperature")
        max_temperature = _bounded_float(float(max_temperature), low=min_temperature, high=10000.0, name="max_temperature")
        fv_options = root / "system" / "fvOptions"
        had_fv_options = fv_options.is_file()
        before_text = read_text(fv_options) if fv_options.is_file() else _fvoptions_header()
        existing = _active_limit_temperature_blocks(before_text)
        for block_name, bounds in existing.items():
            existing_min, existing_max = bounds
            if existing_min >= min_temperature and existing_max <= max_temperature:
                return MCPResult(
                    action_id=action_id,
                    tool_name=tool_name,
                    status="success",
                    artifacts={
                        "case_path": str(root),
                        "relative_path": "system/fvOptions",
                        "changed": {},
                        "changed_count": 0,
                        "existing_active_block": block_name,
                        "existing_min_temperature": existing_min,
                        "existing_max_temperature": existing_max,
                        "requested_min_temperature": min_temperature,
                        "requested_max_temperature": max_temperature,
                    },
                    diagnostics=[
                        {
                            "type": "no_change",
                            "message": "An active limitTemperature block already provides an equal or stricter startup guard.",
                        }
                    ],
                )

        requested_body = f"""    type            limitTemperature;
    min             {_format_float(min_temperature)};
    max             {_format_float(max_temperature)};
    selectionMode   all;
"""
        text = replace_named_block_body(before_text, "limitTemperatureStartupGuard", requested_body)
        changed: dict[str, object] = {}
        if text != before_text:
            fv_options.parent.mkdir(parents=True, exist_ok=True)
            backup_path = fv_options.with_suffix(fv_options.suffix + ".bak")
            if fv_options.exists() and not backup_path.exists():
                backup_path.write_text(before_text, encoding="utf-8")
            fv_options.write_text(text, encoding="utf-8")
            changed["limitTemperatureStartupGuard"] = {
                "before": "updated" if had_fv_options else None,
                "after": {
                    "selectionMode": "all",
                    "min": min_temperature,
                    "max": max_temperature,
                },
            }
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/fvOptions",
                "changed": changed,
                "changed_count": len(changed),
                "min_temperature": min_temperature,
                "max_temperature": max_temperature,
                "backup_path": str(fv_options.with_suffix(fv_options.suffix + ".bak"))
                if fv_options.exists() and text != before_text
                else None,
            },
            diagnostics=[]
            if changed
            else [{"type": "no_change", "message": "limitTemperature startup guard was already present."}],
        )
    except (ToolError, ValueError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def apply_komega_sst_rans_template(
    case_path: str | Path,
    *,
    omega_value: float = 10.0,
    conservative_startup: bool = True,
    action_id: str | None = None,
) -> MCPResult:
    """Switch a single-phase RAS case to a kOmegaSST-compatible file template."""

    tool_name = "apply_komega_sst_rans_template"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        omega_value = _bounded_float(float(omega_value), low=1e-12, high=1e12, name="omega_value")
        turbulence_path = _single_phase_turbulence_file(root)
        if turbulence_path is None:
            raise ToolError("constant/turbulenceProperties or constant/momentumTransport is missing")
        turbulence_rel = turbulence_path.relative_to(root).as_posix()
        turbulence_before = read_text(turbulence_path)
        cleaned = re.sub(r"/\*.*?\*/|//.*?$", "", turbulence_before, flags=re.S | re.M)
        if primitive_entry(cleaned, "simulationType") != "RAS":
            raise ToolError("apply_komega_sst_rans_template requires simulationType RAS")

        changed: dict[str, dict[str, object | None]] = {}
        backup_paths: list[str] = []

        turbulence_after = replace_or_add_dictionary_entry(turbulence_before, "RAS/RASModel", "kOmegaSST")
        if turbulence_after != turbulence_before:
            backup = turbulence_path.with_suffix(turbulence_path.suffix + ".bak")
            if not backup.exists():
                backup.write_text(turbulence_before, encoding="utf-8")
            turbulence_path.write_text(turbulence_after, encoding="utf-8")
            backup_paths.append(str(backup))
            changed[f"{turbulence_rel}:RAS/RASModel"] = {
                "before": primitive_entry(find_named_block(turbulence_before, "RAS").body, "RASModel")
                if find_named_block(turbulence_before, "RAS")
                else primitive_entry(turbulence_before, "RASModel"),
                "after": "kOmegaSST",
            }

        omega_path = root / "0" / "omega"
        if not omega_path.is_file():
            omega_text = _omega_field_template(root, omega_value)
            omega_path.write_text(omega_text, encoding="utf-8")
            changed["0/omega"] = {"before": None, "after": "created"}

        energy_value = _compressible_sensible_internal_energy_value(root)
        energy_path = root / "0" / "e"
        if energy_value is not None and not energy_path.is_file():
            energy_text = _internal_energy_field_template(root, energy_value)
            energy_path.write_text(energy_text, encoding="utf-8")
            changed["0/e"] = {"before": None, "after": "created", "energy_value": energy_value}

        fv_schemes = root / "system" / "fvSchemes"
        if fv_schemes.is_file():
            before = read_text(fv_schemes)
            text = before
            text = replace_or_add_dictionary_entry(text, "divSchemes/div(phi,omega)", "Gauss upwind")
            text = replace_or_add_dictionary_entry(text, "wallDist/method", "meshWave")
            if conservative_startup:
                text = replace_or_add_dictionary_entry(text, "ddtSchemes/default", "steadyState")
                text = replace_or_add_dictionary_entry(text, "gradSchemes/default", "cellLimited Gauss linear 0.5")
                text = replace_or_add_dictionary_entry(text, "gradSchemes/grad(U)", "cellLimited Gauss linear 0.5")
                for key in (
                    "divSchemes/div(phi,U)",
                    "divSchemes/div(phid,p)",
                    "divSchemes/div(phi,k)",
                    "divSchemes/div(phi,omega)",
                    "divSchemes/div(phi,e)",
                    "divSchemes/div(phi,h)",
                    "divSchemes/div(phi,T)",
                    "divSchemes/div(phi,K)",
                    "divSchemes/div(phi,Ekp)",
                ):
                    text = replace_or_add_dictionary_entry(text, key, "Gauss upwind")
                text = replace_or_add_dictionary_entry(text, "snGradSchemes/default", "limited corrected 0.5")
            if text != before:
                backup = fv_schemes.with_suffix(fv_schemes.suffix + ".bak")
                if not backup.exists():
                    backup.write_text(before, encoding="utf-8")
                fv_schemes.write_text(text, encoding="utf-8")
                backup_paths.append(str(backup))
                changed["system/fvSchemes"] = {"before": "updated", "after": "kOmegaSST transport numerics"}

        fv_solution = root / "system" / "fvSolution"
        if fv_solution.is_file():
            before = read_text(fv_solution)
            text = _add_field_to_parenthesized_regexes(before, "omega")
            text = replace_or_add_dictionary_entry(
                text,
                _quote_dictionary_path_key("SIMPLE/residualControl/(k|epsilon|omega)"),
                "1e-3",
            )
            if conservative_startup:
                text, _ = _set_entry_if_safer(text, "relaxationFactors/fields/p", "0.2", max_value=0.2, numeric_mode="lower_maximum")
                text, _ = _set_entry_if_safer(text, "relaxationFactors/fields/rho", "0.02", max_value=0.02, numeric_mode="lower_maximum")
                text, _ = _set_entry_if_safer(text, "relaxationFactors/equations/U", "0.3", max_value=0.3, numeric_mode="lower_maximum")
                text, _ = _set_entry_if_safer(text, "relaxationFactors/equations/e", "0.2", max_value=0.2, numeric_mode="lower_maximum")
                text, _ = _set_entry_if_safer(text, "relaxationFactors/equations/(k|epsilon|omega)", "0.2", max_value=0.2, numeric_mode="lower_maximum")
            if text != before:
                backup = fv_solution.with_suffix(fv_solution.suffix + ".bak")
                if not backup.exists():
                    backup.write_text(before, encoding="utf-8")
                fv_solution.write_text(text, encoding="utf-8")
                backup_paths.append(str(backup))
                changed["system/fvSolution"] = {"before": "updated", "after": "kOmegaSST solver/relaxation coverage"}

        transport = normalize_turbulence_transport_numerics(root, scheme="Gauss upwind")
        if transport.status == "success" and transport.artifacts.get("changed_count"):
            changed["normalize_turbulence_transport_numerics"] = {
                "before": None,
                "after": transport.artifacts.get("changed"),
            }
            backup_paths.extend(str(item) for item in transport.artifacts.get("backup_paths", []))

        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "changed": changed,
                "changed_count": len(changed),
                "backup_paths": sorted(set(backup_paths)),
                "omega_value": omega_value,
                "energy_value": energy_value,
                "conservative_startup": conservative_startup,
                "model": "kOmegaSST",
            },
            diagnostics=[] if changed else [{"type": "no_change", "message": "kOmegaSST template was already in place."}],
        )
    except (ToolError, ValueError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def set_limited_nonorthogonal_schemes(
    case_path: str | Path,
    *,
    limiter: float = 0.333,
    upwind_velocity: bool = False,
    upwind_turbulence: bool = False,
    upwind_compressible: bool = False,
    action_id: str | None = None,
) -> MCPResult:
    """Limit non-orthogonal correction schemes in system/fvSchemes."""

    tool_name = "set_limited_nonorthogonal_schemes"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        fv_schemes = root / "system" / "fvSchemes"
        if not fv_schemes.is_file():
            raise ToolError("system/fvSchemes is missing")
        limiter = _bounded_float(limiter, low=0.0, high=1.0, name="limiter")
        before_text = read_text(fv_schemes)
        text = before_text
        changed: dict[str, dict[str, object | None]] = {}
        for key, value in {
            "laplacianSchemes/default": f"Gauss linear limited {_format_float(limiter)}",
            "snGradSchemes/default": f"limited {_format_float(limiter)}",
        }.items():
            before = _entry_value(text, key)
            if _normal_value(before) == _normal_value(value):
                continue
            text = replace_or_add_dictionary_entry(text, key, value)
            changed[key] = {"before": before, "after": value}
        if upwind_velocity:
            key = "divSchemes/div(phi,U)"
            value = "bounded Gauss upwind"
            before = _entry_value(text, key)
            if _normal_value(before) != _normal_value(value):
                text = replace_or_add_dictionary_entry(text, key, value)
                changed[key] = {"before": before, "after": value}
        if upwind_turbulence:
            for field in _present_turbulence_transport_fields(root):
                key = f"divSchemes/div(phi,{field})"
                value = "bounded Gauss upwind"
                before = _entry_value(text, key)
                if before is None:
                    continue
                if _normal_value(before) != _normal_value(value):
                    text = replace_or_add_dictionary_entry(text, key, value)
                    changed[key] = {"before": before, "after": value}
        if upwind_compressible:
            for key, value in _compressible_upwind_scheme_entries(text).items():
                before = _entry_value(text, key)
                if _normal_value(before) != _normal_value(value):
                    text = replace_or_add_dictionary_entry(text, key, value)
                    changed[key] = {"before": before, "after": value}
        if text != before_text:
            backup = fv_schemes.with_suffix(fv_schemes.suffix + ".bak")
            if not backup.exists():
                backup.write_text(before_text, encoding="utf-8")
            fv_schemes.write_text(text, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/fvSchemes",
                "changed": changed,
                "changed_count": len(changed),
                "backup_path": str(fv_schemes.with_suffix(fv_schemes.suffix + ".bak"))
                if text != before_text
                else None,
                "bounds": {
                    "limiter": limiter,
                    "upwind_velocity": upwind_velocity,
                    "upwind_turbulence": upwind_turbulence,
                    "upwind_compressible": upwind_compressible,
                },
            },
            diagnostics=[] if changed else [{"type": "no_change", "message": "fvSchemes already used requested limited schemes."}],
        )
    except (ToolError, ValueError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def set_pressure_solver_fallback(
    case_path: str | Path,
    *,
    include_dilu_pressure: bool = False,
    matrix_type: str | None = None,
    action_id: str | None = None,
) -> MCPResult:
    """Switch pressure GAMG blocks to a pressure-safe Krylov fallback.

    This is intended for logs where the FPE stack points into GAMG or its
    smoother before useful residual/continuity evidence is available. It edits
    only numerical linear-solver controls in system/fvSolution.
    """

    tool_name = "set_pressure_solver_fallback"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        fv_solution = root / "system" / "fvSolution"
        if not fv_solution.is_file():
            raise ToolError("system/fvSolution is missing")
        matrix_type = str(matrix_type or "").strip().lower() or None
        if matrix_type not in {None, "symmetric", "asymmetric"}:
            raise ToolError("matrix_type must be 'symmetric', 'asymmetric', or omitted")
        before_text = read_text(fv_solution)
        solvers = find_named_block(before_text, "solvers")
        if not solvers:
            raise ToolError("system/fvSolution has no solvers block")
        replacements: list[tuple[int, int, str, dict[str, object | None]]] = []
        solvers_body_start = before_text.find("{", solvers.start, solvers.end) + 1
        for block in named_blocks(solvers.body):
            if not _solver_block_targets_pressure(block.name):
                continue
            entries = primitive_entries(block.body)
            solver = str(entries.get("solver") or "").strip()
            preconditioner = str(entries.get("preconditioner") or "").strip()
            asymmetric_runtime_retry = matrix_type == "asymmetric" and solver in {"GAMG", "PCG"}
            if (
                solver != "GAMG"
                and not asymmetric_runtime_retry
                and not (include_dilu_pressure and preconditioner == "DILU")
            ):
                continue
            raw_block = _find_solver_subblock(solvers.body, block.name)
            if raw_block is None:
                continue
            replacement = _pressure_solver_fallback_block(block.name, entries, matrix_type=matrix_type)
            after_solver = "PBiCGStab" if matrix_type == "asymmetric" else "PCG"
            after_preconditioner = "DILU" if matrix_type == "asymmetric" else "DIC"
            replacements.append(
                (
                    solvers_body_start + raw_block.start,
                    solvers_body_start + raw_block.end,
                    replacement,
                    {
                        "before_solver": entries.get("solver"),
                        "before_smoother": entries.get("smoother"),
                        "before_preconditioner": entries.get("preconditioner"),
                        "after_solver": after_solver,
                        "after_preconditioner": after_preconditioner,
                        "matrix_type": matrix_type or "symmetric",
                    },
                )
            )
        text = before_text
        changed: dict[str, dict[str, object | None]] = {}
        for start, end, replacement, details in sorted(replacements, reverse=True):
            text = text[:start] + replacement + text[end:]
            changed[f"solvers/{_quote_key_if_needed(_block_name_from_replacement(replacement))}"] = details
        if text != before_text:
            backup = fv_solution.with_suffix(fv_solution.suffix + ".bak")
            if not backup.exists():
                backup.write_text(before_text, encoding="utf-8")
            fv_solution.write_text(text, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/fvSolution",
                "changed": changed,
                "changed_count": len(changed),
                "backup_path": str(fv_solution.with_suffix(fv_solution.suffix + ".bak"))
                if text != before_text
                else None,
            },
            diagnostics=[] if changed else [{"type": "no_change", "message": "No pressure GAMG solver block required fallback."}],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def set_transport_solver_fallback(
    case_path: str | Path,
    *,
    fields: list[str] | None = None,
    tolerance: float = 1e-6,
    rel_tol: float = 0.05,
    action_id: str | None = None,
) -> MCPResult:
    """Switch unstable non-pressure transport smoothSolver blocks to PBiCGStab/DILU.

    The tool is intentionally evidence-scoped: it only patches solver blocks
    that cover existing non-pressure transport fields and currently use
    smoothSolver. Regex solver keys are pruned to existing/requested fields so
    stale turbulence tokens such as R are not preserved for kEpsilon cases.
    """

    tool_name = "set_transport_solver_fallback"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        fv_solution = root / "system" / "fvSolution"
        if not fv_solution.is_file():
            raise ToolError("system/fvSolution is missing")
        tolerance = _bounded_float(float(tolerance), low=1e-12, high=1e-2, name="tolerance")
        rel_tol = _bounded_float(float(rel_tol), low=0.0, high=0.2, name="rel_tol")
        zero_fields = _zero_field_names(root)
        requested = _validated_field_names(fields) if fields is not None else _default_transport_solver_fields(zero_fields)
        if not requested:
            raise ToolError("no transport fields were requested or present")

        before_text = read_text(fv_solution)
        solvers = find_named_block(before_text, "solvers")
        if not solvers:
            raise ToolError("system/fvSolution has no solvers block")
        solvers_body_start = before_text.find("{", solvers.start, solvers.end) + 1
        replacements: list[tuple[int, int, str, dict[str, object | None]]] = []
        for block in named_blocks(solvers.body):
            name = block.name.strip().strip('"')
            if "Final" in name or _solver_block_targets_pressure(name):
                continue
            entries = primitive_entries(block.body)
            if str(entries.get("solver") or "").strip() != "smoothSolver":
                continue
            covered = [
                field for field in requested
                if field in zero_fields and _solver_key_covers_name(name, field)
            ]
            if not covered:
                continue
            preserved = [
                field
                for field in _default_transport_solver_fields(zero_fields)
                if field not in covered and _solver_key_covers_name(name, field)
            ]
            raw_block = _find_solver_subblock(solvers.body, block.name)
            if raw_block is None:
                continue
            replacement_name = _pruned_solver_key_for_fields(name, covered)
            replacement_entries = {
                "solver": "PBiCGStab",
                "preconditioner": "DILU",
                "tolerance": _format_float(tolerance),
                "relTol": _format_float(rel_tol),
            }
            if "minIter" in entries:
                replacement_entries["minIter"] = entries["minIter"]
            replacement = _render_solver_block(replacement_name, replacement_entries)
            if preserved:
                preserved_name = _pruned_solver_key_for_fields(name, preserved)
                replacement = "\n".join(
                    [
                        _render_solver_block(preserved_name, entries),
                        replacement,
                    ]
                )
            replacements.append(
                (
                    solvers_body_start + raw_block.start,
                    solvers_body_start + raw_block.end,
                    replacement,
                    {
                        "before_key": _quote_key_if_needed(name),
                        "after_key": _quote_key_if_needed(replacement_name),
                        "covered_fields": covered,
                        "preserved_fields": preserved,
                        "before_solver": entries.get("solver"),
                        "before_smoother": entries.get("smoother"),
                        "after_solver": "PBiCGStab",
                        "after_preconditioner": "DILU",
                        "after_tolerance": _format_float(tolerance),
                        "after_relTol": _format_float(rel_tol),
                    },
                )
            )
        text = before_text
        changed: dict[str, dict[str, object | None]] = {}
        for start, end, replacement, details in sorted(replacements, reverse=True):
            text = text[:start] + replacement + text[end:]
            changed[f"solvers/{details['after_key']}"] = details
        if text != before_text:
            backup = fv_solution.with_suffix(fv_solution.suffix + ".bak")
            if not backup.exists():
                backup.write_text(before_text, encoding="utf-8")
            fv_solution.write_text(text, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/fvSolution",
                "requested_fields": requested,
                "changed": changed,
                "changed_count": len(changed),
                "backup_path": str(fv_solution.with_suffix(fv_solution.suffix + ".bak"))
                if text != before_text
                else None,
            },
            diagnostics=[] if changed else [{"type": "no_change", "message": "no requested transport smoothSolver block required fallback."}],
        )
    except (ToolError, ValueError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def normalize_fvsolution_solver_blocks(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Normalize clearly invalid fvSolution solver/preconditioner entries.

    This is a structural OpenFOAM compatibility repair. It splits legacy or
    model-generated combined tokens such as DILUPBiCGStab into separate solver
    and preconditioner entries, and replaces DILU on symmetric PCG blocks with
    DIC. It does not change
    relaxation, schemes, field values, or mesh files.
    """

    tool_name = "normalize_fvsolution_solver_blocks"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        fv_solution = root / "system" / "fvSolution"
        if not fv_solution.is_file():
            raise ToolError("system/fvSolution is missing")
        before_text = read_text(fv_solution)
        text = before_text
        solvers = find_named_block(text, "solvers")
        if not solvers:
            raise ToolError("system/fvSolution has no solvers block")

        changed_blocks: dict[str, dict[str, object | None]] = {}
        normalized_body = normalize_fvsolution_solver_block_body(solvers.body)
        if normalized_body != solvers.body and _has_unquoted_regex_solver_key(solvers.body):
            text = text[: solvers.start] + f"solvers\n{{\n{normalized_body.rstrip()}\n}}" + text[solvers.end :]
            changed_blocks["solvers/<regex_keys>"] = {
                "before": "unquoted regex-like solver keys",
                "after": "quoted regex-like solver keys",
            }
            solvers = find_named_block(text, "solvers")
            if not solvers:
                raise ToolError("system/fvSolution solvers block became unparsable after normalization")

        solvers_body_start = text.find("{", solvers.start, solvers.end) + 1
        replacements: list[tuple[int, int, str, dict[str, object | None]]] = []
        for block in named_blocks(solvers.body):
            entries = primitive_entries(block.body)
            solver = entries.get("solver")
            if not solver or solver.startswith("$"):
                continue
            changed = False
            details: dict[str, object | None] = {
                "before_solver": solver,
                "before_preconditioner": entries.get("preconditioner"),
            }
            if solver in COMBINED_PRECONDITIONER_SOLVER_TOKENS:
                new_solver, new_preconditioner = COMBINED_PRECONDITIONER_SOLVER_TOKENS[solver]
                entries["solver"] = new_solver
                entries["preconditioner"] = new_preconditioner
                solver = new_solver
                changed = True
            if solver == "PCG" and entries.get("preconditioner") == "DILU":
                entries["preconditioner"] = "DIC"
                changed = True
            if not changed:
                continue
            raw_block = _find_solver_subblock(solvers.body, block.name)
            if raw_block is None:
                continue
            replacement = _render_solver_block(block.name, entries)
            details.update(
                {
                    "after_solver": entries.get("solver"),
                    "after_preconditioner": entries.get("preconditioner"),
                }
            )
            replacements.append(
                (
                    solvers_body_start + raw_block.start,
                    solvers_body_start + raw_block.end,
                    replacement,
                    details,
                )
            )

        for start, end, replacement, details in sorted(replacements, reverse=True):
            text = text[:start] + replacement + text[end:]
            changed_blocks[f"solvers/{_block_name_from_replacement(replacement)}"] = details
        text, final_changes = _add_missing_final_solver_blocks(text)
        changed_blocks.update(final_changes)
        if text != before_text:
            backup = fv_solution.with_suffix(fv_solution.suffix + ".bak")
            if not backup.exists():
                backup.write_text(before_text, encoding="utf-8")
            fv_solution.write_text(text, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/fvSolution",
                "changed": changed_blocks,
                "changed_count": len(changed_blocks),
                "backup_path": str(fv_solution.with_suffix(fv_solution.suffix + ".bak"))
                if text != before_text
                else None,
            },
            diagnostics=[]
            if changed_blocks
            else [
                {
                    "type": "no_change",
                    "message": "No invalid, unquoted, or missing Final solver block required normalization.",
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


def normalize_rhosimplefoam_pressure_controls(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Normalize rhoSimpleFoam pressure-control entries in system/fvSolution.

    This is a structural repair for OpenFOAM 2406 dictionary contracts. It keeps
    pressure limits as plain scalar entries, converts legacy rhoMin/rhoMax to
    pressure factors when possible, and supplies a pressure reference from the
    existing positive 0/p internalField when factor limits require it.
    """

    tool_name = "normalize_rhosimplefoam_pressure_controls"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        control_dict = root / "system" / "controlDict"
        target = root / "system" / "fvSolution"
        if not control_dict.is_file() or not target.is_file():
            raise ToolError("system/controlDict and system/fvSolution are required")
        if primitive_entries(read_text(control_dict)).get("application") != "rhoSimpleFoam":
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "case_path": str(root),
                    "relative_path": "system/fvSolution",
                    "changed_entries": [],
                    "changed_count": 0,
                    "reason": "not_rhosimplefoam",
                },
                diagnostics=[{"type": "no_change", "message": "controlDict application is not rhoSimpleFoam."}],
            )

        before_text = read_text(target)
        text = before_text
        changed_entries: list[str] = []
        changed_blocks: dict[str, dict[str, object]] = {}

        for block_name in ("SIMPLE", "PIMPLE", "PISO"):
            block = find_named_block(text, block_name)
            if not block:
                continue
            body = block.body
            original_body = body
            block_changes: list[str] = []

            for legacy_entry, factor_entry in {"rhoMin": "pMinFactor", "rhoMax": "pMaxFactor"}.items():
                legacy_values = _top_level_primitive_values(body, legacy_entry)
                if not legacy_values:
                    continue
                if not _top_level_primitive_values(body, factor_entry):
                    scalar = _extract_final_scalar(legacy_values[-1])
                    if scalar:
                        body = _set_top_level_primitive_entry(body, factor_entry, scalar)
                        block_changes.append(factor_entry)
                body = _remove_top_level_primitive_entries(body, legacy_entry)
                block_changes.append(legacy_entry)

            for entry in ("pMin", "pMax", "pMinFactor", "pMaxFactor"):
                values = _top_level_primitive_values(body, entry)
                if not values:
                    continue
                scalar = _extract_final_scalar(values[-1])
                if scalar and (len(values) > 1 or not _is_plain_scalar_token(values[-1])):
                    body = _set_top_level_primitive_entry(body, entry, scalar)
                    block_changes.append(entry)

            if not _top_level_primitive_values(body, "pRefCell") and not _top_level_primitive_values(body, "pRefPoint"):
                body = _set_top_level_primitive_entry(body, "pRefCell", "0")
                block_changes.append("pRefCell")

            factor_entries = [
                name for name in ("pMinFactor", "pMaxFactor") if _top_level_primitive_values(body, name)
            ]
            p_ref_values = _top_level_primitive_values(body, "pRefValue")
            p_ref_value = p_ref_values[-1] if p_ref_values else None
            if not p_ref_value:
                fallback = _infer_nonzero_pressure_reference(root) if factor_entries else "0"
                if fallback is None:
                    return MCPResult(
                        action_id=action_id,
                        tool_name=tool_name,
                        status="skipped",
                        artifacts={
                            "case_path": str(root),
                            "relative_path": "system/fvSolution",
                            "changed_entries": changed_entries + block_changes,
                            "changed_count": len(changed_entries) + len(block_changes),
                            "reason": "missing_nonzero_pressure_reference",
                        },
                    )
                body = _set_top_level_primitive_entry(body, "pRefValue", fallback)
                block_changes.append("pRefValue")
            elif factor_entries and _is_zero_scalar_text(p_ref_value):
                inferred = _infer_nonzero_pressure_reference(root)
                if inferred is None:
                    return MCPResult(
                        action_id=action_id,
                        tool_name=tool_name,
                        status="skipped",
                        artifacts={
                            "case_path": str(root),
                            "relative_path": "system/fvSolution",
                            "changed_entries": changed_entries + block_changes,
                            "changed_count": len(changed_entries) + len(block_changes),
                            "reason": "missing_nonzero_pressure_reference",
                        },
                    )
                body = _set_top_level_primitive_entry(body, "pRefValue", inferred)
                block_changes.append("pRefValue")

            if body != original_body:
                text = replace_named_block_body(text, block_name, body.strip())
                changed_entries.extend(f"{block_name}/{entry}" for entry in block_changes)
                changed_blocks[block_name] = {"changed_entries": block_changes}

        if text != before_text:
            backup = target.with_suffix(target.suffix + ".bak")
            if not backup.exists():
                backup.write_text(before_text, encoding="utf-8")
            target.write_text(text, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/fvSolution",
                "changed_entries": changed_entries,
                "changed_count": len(changed_entries),
                "changed_blocks": changed_blocks,
                "backup_path": str(target.with_suffix(target.suffix + ".bak")) if text != before_text else None,
            },
            diagnostics=[]
            if changed_entries
            else [{"type": "no_change", "message": "rhoSimpleFoam pressure controls already use scalar entries."}],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def normalize_fvsolution_model_solver_fields(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    """Prune model-incompatible missing turbulence fields from fvSolution regex keys.

    This is deliberately narrower than creating fields. It only removes a field
    token from a regex/group solver key when the turbulence model is explicit,
    the field is absent from 0/, and the field belongs to a mutually exclusive
    turbulence variable family for that model.
    """

    tool_name = "normalize_fvsolution_model_solver_fields"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        fv_solution = root / "system" / "fvSolution"
        if not fv_solution.is_file():
            raise ToolError("system/fvSolution is missing")
        before_text = read_text(fv_solution)
        solvers = find_named_block(before_text, "solvers")
        if not solvers:
            raise ToolError("system/fvSolution has no solvers block")
        contracts = _model_solver_field_contracts(root)
        if not contracts:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "case_path": str(root),
                    "relative_path": "system/fvSolution",
                    "changed": {},
                    "changed_count": 0,
                    "contracts": [],
                },
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": "No explicit turbulence model contract was available for solver-field pruning.",
                    }
                ],
            )

        zero_fields = _zero_field_names(root)
        solvers_body_start = before_text.find("{", solvers.start, solvers.end) + 1
        replacements: list[tuple[int, int, str, dict[str, object]]] = []
        changed: dict[str, dict[str, object]] = {}
        for block in named_blocks(solvers.body):
            original_name = block.name.strip('"')
            tokens, suffix = _regex_solver_key_parts(original_name)
            if len(tokens) < 2:
                single_token = _plain_solver_key_token(original_name)
                if not single_token:
                    continue
                removed = _removed_single_solver_token(single_token, contracts, zero_fields)
                if not removed:
                    continue
                raw_block = _find_solver_subblock(solvers.body, block.name)
                if raw_block is None:
                    continue
                replacements.append(
                    (
                        solvers_body_start + raw_block.start,
                        solvers_body_start + raw_block.end,
                        "",
                        {
                            "before_solver_key": _quote_key_if_needed(original_name),
                            "after_solver_key": None,
                            "removed_fields": [removed],
                            "remaining_fields": [],
                            "suffix": suffix,
                        },
                    )
                )
                continue
            pruned_tokens, removed = _prune_solver_tokens(tokens, contracts, zero_fields)
            if not removed:
                continue
            new_name = _render_pruned_solver_key(pruned_tokens, suffix)
            raw_block = _find_solver_subblock(solvers.body, block.name)
            if raw_block is None:
                continue
            replacement = _render_solver_block_with_body(new_name, block.body)
            replacements.append(
                (
                    solvers_body_start + raw_block.start,
                    solvers_body_start + raw_block.end,
                    replacement,
                    {
                        "before_solver_key": _quote_key_if_needed(original_name),
                        "after_solver_key": _quote_key_if_needed(new_name),
                        "removed_fields": removed,
                        "remaining_fields": pruned_tokens,
                        "suffix": suffix,
                    },
                )
            )

        if not replacements:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "case_path": str(root),
                    "relative_path": "system/fvSolution",
                    "changed": {},
                    "changed_count": 0,
                    "contracts": [contract.as_artifact() for contract in contracts],
                },
                diagnostics=[
                    {
                        "type": "no_change",
                        "message": "No fvSolution regex solver key referenced a missing model-incompatible field.",
                    }
                ],
            )

        text = before_text
        for start, end, replacement, details in sorted(replacements, reverse=True):
            text = text[:start] + replacement + text[end:]
            changed[str(details["before_solver_key"])] = details

        backup = fv_solution.with_suffix(fv_solution.suffix + ".bak")
        if not backup.exists():
            backup.write_text(before_text, encoding="utf-8")
        fv_solution.write_text(text, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/fvSolution",
                "changed": changed,
                "changed_count": len(changed),
                "contracts": [contract.as_artifact() for contract in contracts],
                "backup_path": str(backup),
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def normalize_turbulence_transport_numerics(
    case_path: str | Path,
    *,
    scheme: str = "Gauss upwind",
    action_id: str | None = None,
) -> MCPResult:
    """Add missing turbulence transport divSchemes and solver entries.

    This is a structural repair for explicit RAS/LES model contracts. It only
    touches k/epsilon/omega/nuTilda/R/v2/f entries when the selected turbulence model
    requires the field and the corresponding 0/<field> file already exists.
    """

    tool_name = "normalize_turbulence_transport_numerics"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        scheme = str(scheme).strip()
        if not scheme or any(char in scheme for char in "{};\n\r"):
            raise ToolError("scheme must be OpenFOAM scheme tokens without braces or semicolons")
        contracts = _model_solver_field_contracts(root)
        required_fields = _required_existing_turbulence_transport_fields(root, contracts)
        changed: dict[str, dict[str, object | None]] = {}
        backup_paths: list[str] = []

        fv_schemes = root / "system" / "fvSchemes"
        if fv_schemes.is_file() and required_fields:
            before = read_text(fv_schemes)
            text = before
            for field in required_fields:
                key = f"divSchemes/div(phi,{field})"
                if _div_scheme_covers_field(text, field):
                    continue
                before_value = _entry_value(text, key)
                text = replace_or_add_dictionary_entry(text, key, scheme)
                changed[f"system/fvSchemes:{key}"] = {"before": before_value, "after": scheme}
            if text != before:
                backup = fv_schemes.with_suffix(fv_schemes.suffix + ".bak")
                if not backup.exists():
                    backup.write_text(before, encoding="utf-8")
                fv_schemes.write_text(text, encoding="utf-8")
                backup_paths.append(str(backup))

        if fv_schemes.is_file():
            before = read_text(fv_schemes)
            text = before
            for contract in contracts:
                if contract.phase is None and contract.model_family in {"SpalartAllmaras", "kOmegaSST", "v2f"}:
                    wall_dist = find_named_block(text, "wallDist")
                    method = primitive_entry(wall_dist.body, "method") if wall_dist else None
                    if method:
                        continue
                    before_value = _entry_value(text, "wallDist/method")
                    text = replace_or_add_dictionary_entry(text, "wallDist/method", "meshWave")
                    changed["system/fvSchemes:wallDist/method"] = {"before": before_value, "after": "meshWave"}
            if text != before:
                backup = fv_schemes.with_suffix(fv_schemes.suffix + ".bak")
                if not backup.exists():
                    backup.write_text(before, encoding="utf-8")
                fv_schemes.write_text(text, encoding="utf-8")
                backup_paths.append(str(backup))

        fv_solution = root / "system" / "fvSolution"
        if fv_solution.is_file() and required_fields:
            before = read_text(fv_solution)
            text = before
            solvers = find_named_block(text, "solvers")
            if solvers:
                solver_keys = [block.name.strip('"') for block in named_blocks(solvers.body)]
                missing = [
                    field for field in required_fields if not any(_solver_key_covers_field(key, field) for key in solver_keys)
                ]
                if missing:
                    body = solvers.body.rstrip()
                    template = _turbulence_solver_template_entries(solvers.body)
                    for field in missing:
                        body = body.rstrip() + "\n" + _indent(_render_solver_block(field, template), 4) + "\n"
                        changed[f"system/fvSolution:solvers/{field}"] = {
                            "before": None,
                            "after": template.get("solver"),
                            "template": "transport_solver_template",
                        }
                    text = replace_named_block_body(text, "solvers", body)
            if text != before:
                backup = fv_solution.with_suffix(fv_solution.suffix + ".bak")
                if not backup.exists():
                    backup.write_text(before, encoding="utf-8")
                fv_solution.write_text(text, encoding="utf-8")
                backup_paths.append(str(backup))

        if changed:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="success",
                artifacts={
                    "case_path": str(root),
                    "changed": changed,
                    "changed_count": len(changed),
                    "required_fields": required_fields,
                    "backup_paths": backup_paths,
                    "contracts": [contract.as_artifact() for contract in contracts],
                },
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "changed": {},
                "changed_count": 0,
                "required_fields": required_fields,
                "contracts": [contract.as_artifact() for contract in contracts],
            },
            diagnostics=[{"type": "no_change", "message": "Turbulence transport numerics were already covered."}],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def stabilize_spalart_allmaras_nutilda_transport(
    case_path: str | Path,
    *,
    scheme: str = "bounded Gauss upwind",
    nu_tilda_relaxation: float = 0.7,
    include_solver_fallback: bool = False,
    action_id: str | None = None,
) -> MCPResult:
    """Apply bounded numerical controls for Spalart-Allmaras nuTilda transport.

    This tool keeps the physical model, boundary conditions, freestream values,
    and transport properties fixed. It only normalizes the SA turbulence
    transport numerics: required nuTilda scheme/solver coverage, wallDist, an
    explicit nuTilda equation relaxation factor, and optionally a solver
    fallback when runtime evidence justifies it.
    """

    tool_name = "stabilize_spalart_allmaras_nutilda_transport"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        if not (root / "0" / "nuTilda").is_file():
            raise ToolError("0/nuTilda is missing")
        if not _case_uses_spalart_allmaras(root):
            raise ToolError("SpalartAllmaras turbulence model was not detected")
        scheme = str(scheme).strip()
        if not scheme or any(char in scheme for char in "{};\n\r"):
            raise ToolError("scheme must be OpenFOAM scheme tokens without braces or semicolons")
        nu_tilda_relaxation = _bounded_float(
            float(nu_tilda_relaxation),
            low=0.1,
            high=0.7,
            name="nu_tilda_relaxation",
        )

        sub_results: list[MCPResult] = []
        changed: dict[str, object] = {}
        backup_paths: list[str] = []

        normalize_result = normalize_turbulence_transport_numerics(
            root,
            scheme=scheme,
            action_id=f"{action_id}:normalize_turbulence_transport_numerics",
        )
        sub_results.append(normalize_result)
        if normalize_result.status != "success":
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                artifacts={"case_path": str(root), "sub_results": [item.model_dump(mode="json") for item in sub_results]},
                diagnostics=normalize_result.diagnostics,
            )
        if normalize_result.artifacts.get("changed"):
            changed["normalize_turbulence_transport_numerics"] = normalize_result.artifacts["changed"]
        backup_paths.extend(str(item) for item in normalize_result.artifacts.get("backup_paths", []) or [])

        fv_schemes = root / "system" / "fvSchemes"
        if not fv_schemes.is_file():
            raise ToolError("system/fvSchemes is missing")
        before_schemes = read_text(fv_schemes)
        current_scheme = _entry_value(before_schemes, "divSchemes/div(phi,nuTilda)")
        after_schemes = before_schemes
        if _normal_value(current_scheme) != _normal_value(scheme):
            after_schemes = replace_or_add_dictionary_entry(
                after_schemes,
                "divSchemes/div(phi,nuTilda)",
                scheme,
            )
        if after_schemes != before_schemes:
            backup = fv_schemes.with_suffix(fv_schemes.suffix + ".bak")
            if not backup.exists():
                backup.write_text(before_schemes, encoding="utf-8")
            fv_schemes.write_text(after_schemes, encoding="utf-8")
            backup_paths.append(str(backup))
            changed["system/fvSchemes:divSchemes/div(phi,nuTilda)"] = {
                "before": current_scheme,
                "after": scheme,
            }

        relaxation_result = set_field_relaxation_factors(
            root,
            equation_relaxations={"nuTilda": nu_tilda_relaxation},
            action_id=f"{action_id}:set_field_relaxation_factors",
        )
        sub_results.append(relaxation_result)
        if relaxation_result.status != "success":
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                artifacts={"case_path": str(root), "sub_results": [item.model_dump(mode="json") for item in sub_results]},
                diagnostics=relaxation_result.diagnostics,
            )
        if relaxation_result.artifacts.get("changed"):
            changed["set_field_relaxation_factors"] = relaxation_result.artifacts["changed"]
        if relaxation_result.artifacts.get("backup_path"):
            backup_paths.append(str(relaxation_result.artifacts["backup_path"]))

        if include_solver_fallback:
            fallback_result = set_transport_solver_fallback(
                root,
                fields=["nuTilda"],
                tolerance=1e-6,
                rel_tol=0.05,
                action_id=f"{action_id}:set_transport_solver_fallback",
            )
            sub_results.append(fallback_result)
            if fallback_result.status != "success":
                return MCPResult(
                    action_id=action_id,
                    tool_name=tool_name,
                    status="failed",
                    artifacts={"case_path": str(root), "sub_results": [item.model_dump(mode="json") for item in sub_results]},
                    diagnostics=fallback_result.diagnostics,
                )
            if fallback_result.artifacts.get("changed"):
                changed["set_transport_solver_fallback"] = fallback_result.artifacts["changed"]
            if fallback_result.artifacts.get("backup_path"):
                backup_paths.append(str(fallback_result.artifacts["backup_path"]))

        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "changed": changed,
                "changed_count": len(changed),
                "scheme": scheme,
                "nu_tilda_relaxation": nu_tilda_relaxation,
                "include_solver_fallback": include_solver_fallback,
                "backup_paths": sorted(set(backup_paths)),
                "sub_results": [item.model_dump(mode="json") for item in sub_results],
                "physical_values_changed": False,
            },
            diagnostics=[]
            if changed
            else [{"type": "no_change", "message": "Spalart-Allmaras nuTilda transport numerics were already stabilized."}],
        )
    except (ToolError, ValueError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def set_internal_field_from_boundary_value(
    case_path: str | Path,
    *,
    field_name: str,
    patch_name: str,
    value_key: str | None = None,
    allow_zero_value: bool = False,
    action_id: str | None = None,
) -> MCPResult:
    """Initialize one 0/ field from an existing boundary value.

    This is a bounded startup-stability helper. It does not invent physical
    values; it copies an already present patch value from the same field file
    into internalField.
    """

    tool_name = "set_internal_field_from_boundary_value"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        field_name = field_name.strip()
        patch_name = patch_name.strip()
        if not field_name or "/" in field_name or "\\" in field_name:
            raise ToolError("field_name must be a single 0/ field name")
        if not patch_name:
            raise ToolError("patch_name is required")
        field_path = root / "0" / field_name
        if not field_path.is_file():
            raise ToolError(f"field file is missing: 0/{field_name}")
        before_text = read_text(field_path)
        boundary = find_named_block(before_text, "boundaryField")
        if not boundary:
            raise ToolError(f"0/{field_name} has no boundaryField block")
        patch = next((block for block in named_blocks(boundary.body) if block.name == patch_name), None)
        if patch is None:
            raise ToolError(f"patch {patch_name!r} not found in 0/{field_name}")
        entries = _primitive_entries_lenient(patch.body)
        key_order = [value_key] if value_key else ["value", "freestreamValue", "inletValue", "uniformValue"]
        selected_key = None
        selected_value = None
        for key in key_order:
            if not key:
                continue
            value = entries.get(key)
            if value is None:
                continue
            selected_key = key
            selected_value = value.strip()
            break
        if selected_key is None or selected_value is None:
            raise ToolError(
                f"patch {patch_name!r} in 0/{field_name} has no copyable value entry"
            )
        if _uniform_value_is_zero(selected_value) and not allow_zero_value:
            raise ToolError(
                f"refusing to set 0/{field_name} internalField from zero-valued {patch_name}/{selected_key}"
            )
        before_internal = primitive_entry(before_text, "internalField")
        internal_value = _as_internal_field_value(selected_value)
        after_text = replace_or_add_dictionary_entry(before_text, "internalField", internal_value)
        if after_text != before_text:
            backup = field_path.with_suffix(field_path.suffix + ".bak")
            if not backup.exists():
                backup.write_text(before_text, encoding="utf-8")
            field_path.write_text(after_text, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": f"0/{field_name}",
                "field_name": field_name,
                "patch_name": patch_name,
                "source_value_key": selected_key,
                "source_value": selected_value,
                "before_internalField": before_internal,
                "after_internalField": internal_value,
                "allow_zero_value": allow_zero_value,
                "changed_count": 1 if after_text != before_text else 0,
                "backup_path": str(field_path.with_suffix(field_path.suffix + ".bak"))
                if after_text != before_text
                else None,
            },
            diagnostics=[]
            if after_text != before_text
            else [{"type": "no_change", "message": "internalField already matched the selected boundary value."}],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def _top_level_primitive_values(body: str, key: str) -> list[str]:
    values: list[str] = []
    depth = 0
    for line in body.splitlines():
        stripped = line.strip()
        if depth == 0:
            match = re.match(rf"^{re.escape(key)}\s+([^;{{}}\n]+);", stripped)
            if match:
                values.append(match.group(1).strip())
        depth += line.count("{")
        depth -= line.count("}")
        depth = max(0, depth)
    return values


def _remove_top_level_primitive_entries(body: str, key: str) -> str:
    lines: list[str] = []
    depth = 0
    for line in body.splitlines():
        stripped = line.strip()
        if depth == 0 and re.match(rf"^{re.escape(key)}\s+[^;{{}}\n]+;", stripped):
            continue
        lines.append(line)
        depth += line.count("{")
        depth -= line.count("}")
        depth = max(0, depth)
    return "\n".join(lines)


def _set_top_level_primitive_entry(body: str, key: str, value: str) -> str:
    cleaned = _remove_top_level_primitive_entries(body, key).rstrip()
    return f"{cleaned}\n    {key:<16} {value};\n"


def _infer_nonzero_pressure_reference(case_path: Path) -> str | None:
    p_file = case_path / "0" / "p"
    if p_file.is_file():
        value = _extract_scalar_from_pressure_value(primitive_entries(read_text(p_file)).get("internalField"))
        if value and not _is_zero_scalar_text(value):
            return value
    return None


def _extract_scalar_from_pressure_value(value: str | None) -> str | None:
    if not value:
        return None
    stripped = value.strip()
    match = re.match(r"uniform\s+([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)$", stripped)
    if match:
        return match.group(1)
    if _is_plain_scalar_token(stripped):
        return stripped
    return None


def _extract_final_scalar(value: str | None) -> str | None:
    if not value:
        return None
    matches = re.findall(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", value)
    return matches[-1] if matches else None


def _is_plain_scalar_token(value: str | None) -> bool:
    if value is None:
        return False
    stripped = value.strip()
    if not re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", stripped):
        return False
    try:
        float(stripped)
    except ValueError:
        return False
    return True


def _is_zero_scalar_text(value: str | None) -> bool:
    if value is None:
        return False
    try:
        return float(value) == 0.0
    except ValueError:
        return False


def _stabilized_equation_fields(root: Path) -> list[str]:
    zero_dir = root / "0"
    candidates = ["U", "k", "omega", "epsilon", "nuTilda", "R", "f", "v2"]
    if not zero_dir.is_dir():
        return ["U"]
    present = [field for field in candidates if (zero_dir / field).is_file()]
    return present or ["U"]


def _model_solver_field_contracts(root: Path) -> list[SolverFieldContract]:
    contracts: list[SolverFieldContract] = []
    thermo = _thermophysical_energy_contract(root)
    if thermo:
        contracts.append(thermo)
    single = _single_phase_turbulence_contract(root)
    if single:
        contracts.append(single)
    for phase in _phase_names(root):
        phase_contract = _phase_turbulence_contract(root, phase)
        if phase_contract:
            contracts.append(phase_contract)
    return contracts


def _thermophysical_energy_contract(root: Path) -> SolverFieldContract | None:
    rel = "constant/thermophysicalProperties"
    path = root / rel
    if not path.is_file():
        return None
    text = _strip_foam_comments(read_text(path))
    thermo = find_named_block(text, "thermoType")
    energy = primitive_entry(thermo.body, "energy") if thermo else primitive_entry(text, "energy")
    if not energy:
        return None
    normalized = energy.strip().strip(";")
    if normalized in {"sensibleInternalEnergy", "absoluteInternalEnergy"}:
        return SolverFieldContract(
            source_file=rel,
            model_family=normalized,
            phase=None,
            required_fields=frozenset({"e"}),
            incompatible_fields=frozenset({"h"}),
        )
    if normalized in {"sensibleEnthalpy", "absoluteEnthalpy"}:
        return SolverFieldContract(
            source_file=rel,
            model_family=normalized,
            phase=None,
            required_fields=frozenset({"h"}),
            incompatible_fields=frozenset({"e"}),
        )
    return None


def _single_phase_turbulence_contract(root: Path) -> SolverFieldContract | None:
    for rel in ("constant/turbulenceProperties", "constant/momentumTransport"):
        path = root / rel
        if not path.is_file():
            continue
        contract = _turbulence_contract_from_text(read_text(path), source_file=rel, phase=None)
        if contract and _case_uses_compressible_thermo(root) and contract.model_family != "laminar":
            return SolverFieldContract(
                source_file=contract.source_file,
                model_family=contract.model_family,
                phase=contract.phase,
                required_fields=frozenset(set(contract.required_fields) | {"alphat"}),
                incompatible_fields=contract.incompatible_fields,
            )
        return contract
    return None


def _phase_turbulence_contract(root: Path, phase: str) -> SolverFieldContract | None:
    for base in ("turbulenceProperties", "momentumTransport"):
        rel = f"constant/{base}.{phase}"
        path = root / rel
        if not path.is_file():
            continue
        base_contract = _turbulence_contract_from_text(read_text(path), source_file=rel, phase=phase)
        if not base_contract:
            return None
        return SolverFieldContract(
            source_file=base_contract.source_file,
            model_family=base_contract.model_family,
            phase=phase,
            required_fields=frozenset(_phase_field(field, phase) for field in base_contract.required_fields),
            incompatible_fields=frozenset(_phase_field(field, phase) for field in base_contract.incompatible_fields),
        )
    return None


def _turbulence_contract_from_text(
    text: str,
    *,
    source_file: str,
    phase: str | None,
) -> SolverFieldContract | None:
    cleaned = _strip_foam_comments(text)
    simulation_type = primitive_entry(cleaned, "simulationType")
    if not simulation_type:
        return None
    if simulation_type == "laminar" or re.search(r"(?m)^\s*turbulence\s+off\s*;", cleaned):
        return SolverFieldContract(
            source_file=source_file,
            model_family="laminar",
            phase=phase,
            required_fields=frozenset(),
            incompatible_fields=frozenset({"k", "epsilon", "omega", "nuTilda", "R", "v2", "f", "nut", "alphat"}),
        )
    if simulation_type not in {"RAS", "LES"}:
        return None
    model = primitive_entry(cleaned, f"{simulation_type}Model")
    model_block = find_named_block(cleaned, simulation_type)
    if not model and model_block:
        model = primitive_entry(model_block.body, f"{simulation_type}Model")
    model_lc = str(model or "").lower()
    contract = rans_model_contract(model) if simulation_type == "RAS" else None
    if not model_lc:
        return None
    if contract:
        required = set(contract.required_fields)
        incompatible = set(contract.incompatible_fields)
        family = contract.family
    elif simulation_type == "LES" and "keqn" in model_lc:
        required = {"k", "nut"}
        incompatible = {"epsilon", "omega", "nuTilda", "R", "v2", "f"}
        family = "LES-kEqn"
    elif simulation_type == "LES" and ("smagorinsky" in model_lc or model_lc):
        required = {"nut"}
        incompatible = {"k", "epsilon", "omega", "nuTilda", "R", "v2", "f"}
        family = "LES-eddyViscosity"
    elif simulation_type == "RAS":
        required = {"k", "epsilon", "nut"}
        incompatible = {"omega", "nuTilda", "R", "v2", "f"}
        family = "kEpsilon"
    else:
        return None
    return SolverFieldContract(
        source_file=source_file,
        model_family=family,
        phase=phase,
        required_fields=frozenset(required),
        incompatible_fields=frozenset(incompatible),
    )


def _phase_names(root: Path) -> list[str]:
    path = root / "constant" / "phaseProperties"
    if not path.is_file():
        return []
    phases = primitive_entry(read_text(path), "phases")
    if not phases:
        return []
    return re.findall(r"[A-Za-z_][\w.-]*", phases)


def _phase_field(field: str, phase: str) -> str:
    if "." in field:
        return field
    return f"{field}.{phase}"


def _zero_field_names(root: Path) -> set[str]:
    zero_dir = root / "0"
    if not zero_dir.is_dir():
        return set()
    return {path.name for path in zero_dir.iterdir() if path.is_file() and not path.name.endswith(".bak")}


def _case_uses_compressible_thermo(root: Path) -> bool:
    if (root / "constant" / "thermophysicalProperties").is_file():
        return True
    control_dict = root / "system" / "controlDict"
    if not control_dict.is_file():
        return False
    application = primitive_entry(read_text(control_dict), "application")
    return bool(application and str(application).startswith("rho"))


def _regex_solver_tokens(name: str) -> list[str]:
    tokens, _suffix = _regex_solver_key_parts(name)
    return tokens


def _regex_solver_key_parts(name: str) -> tuple[list[str], str]:
    cleaned = name.strip().strip('"')
    suffixed_group = re.fullmatch(r"\(([^(){};\n]*\|[^(){};\n]*)\)(Final)", cleaned)
    if suffixed_group:
        tokens = [item.strip() for item in suffixed_group.group(1).split("|") if item.strip()]
        return tokens, suffixed_group.group(2)
    if cleaned.startswith("(") and cleaned.endswith(")") and "|" in cleaned:
        body = cleaned[1:-1]
        return [item.strip() for item in body.split("|") if item.strip()], ""
    if "|" in cleaned and not any(char in cleaned for char in ".*[]+?"):
        return [item.strip("() ") for item in cleaned.split("|") if item.strip("() ")], ""
    return [], ""


def _plain_solver_key_token(name: str) -> str | None:
    cleaned = name.strip().strip('"')
    base = re.sub(r"Final$", "", cleaned)
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", base):
        return base
    return None


def _render_pruned_solver_key(tokens: list[str], suffix: str) -> str:
    if len(tokens) == 1:
        return f"{tokens[0]}{suffix}"
    return "(" + "|".join(tokens) + ")" + suffix


def _render_solver_block_with_body(name: str, body: str) -> str:
    rendered_name = _quote_key_if_needed(name)
    return f"{rendered_name}\n    {{{body.rstrip()}\n    }}"


def _prune_solver_tokens(
    tokens: list[str],
    contracts: list[SolverFieldContract],
    zero_fields: set[str],
) -> tuple[list[str], list[str]]:
    removed: list[str] = []
    keep: list[str] = []
    for token in tokens:
        contract = _contract_for_solver_token(token, contracts)
        if (
            contract
            and token in contract.incompatible_fields
            and token not in contract.required_fields
            and token not in zero_fields
        ):
            removed.append(token)
            continue
        keep.append(token)
    if not keep:
        return tokens, []
    return keep, removed


def _removed_single_solver_token(
    token: str,
    contracts: list[SolverFieldContract],
    zero_fields: set[str],
) -> str | None:
    contract = _contract_for_solver_token(token, contracts)
    if (
        contract
        and token in contract.incompatible_fields
        and token not in contract.required_fields
        and token not in zero_fields
    ):
        return token
    return None


def _contract_for_solver_token(
    token: str,
    contracts: list[SolverFieldContract],
) -> SolverFieldContract | None:
    matching = [
        contract
        for contract in contracts
        if token in contract.incompatible_fields or token in contract.required_fields
    ]
    if len(matching) != 1:
        return None
    return matching[0]


def _strip_foam_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return re.sub(r"//.*", "", text)


def _required_existing_turbulence_transport_fields(
    root: Path,
    contracts: list[SolverFieldContract],
) -> list[str]:
    zero_fields = _zero_field_names(root)
    candidates = {"k", "epsilon", "omega", "nuTilda", "R", "v2", "f"}
    required: set[str] = set()
    for contract in contracts:
        if contract.phase is not None:
            continue
        required.update(field for field in contract.required_fields if field in candidates and field in zero_fields)
    return sorted(required)


def _div_scheme_covers_field(fv_schemes_text: str, field: str) -> bool:
    div_schemes = find_named_block(fv_schemes_text, "divSchemes")
    if not div_schemes:
        return False
    default = primitive_entry(div_schemes.body, "default")
    if default and default.strip() != "none":
        return True
    return _entry_value(fv_schemes_text, f"divSchemes/div(phi,{field})") is not None


def _solver_key_covers_field(key: str, field: str) -> bool:
    candidate = key.strip().strip('"')
    if candidate == field:
        return True
    if not any(char in candidate for char in "().*|"):
        return False
    try:
        return re.fullmatch(candidate, field) is not None
    except re.error:
        return False


def _turbulence_solver_template_entries(solvers_body: str) -> dict[str, str]:
    preferred_templates = ("U", "e", "h", "T")
    for preferred in preferred_templates:
        block = _find_solver_subblock(solvers_body, preferred)
        if not block:
            continue
        entries = primitive_entries(block.body)
        if entries.get("solver"):
            return dict(entries)
    for block in named_blocks(solvers_body):
        entries = primitive_entries(block.body)
        if entries.get("solver") and block.name.strip('"') not in {"p", "pFinal", "rho", "rhoFinal"}:
            return dict(entries)
    return {
        "solver": "PBiCGStab",
        "preconditioner": "DILU",
        "tolerance": "1e-08",
        "relTol": "0.1",
    }


def _indent(text: str, spaces: int) -> str:
    prefix = " " * spaces
    return "\n".join(prefix + line if line.strip() else line for line in text.splitlines())


def _present_turbulence_transport_fields(root: Path) -> list[str]:
    zero_dir = root / "0"
    candidates = ["k", "epsilon", "omega", "nuTilda", "R", "v2", "f"]
    if not zero_dir.is_dir():
        return []
    return [field for field in candidates if (zero_dir / field).is_file()]


def _expand_active_relaxation_alias(text: str) -> str:
    match = re.search(r"(?m)^([ \t]*)relaxationFactors[ \t]*\{[ \t]*\$([A-Za-z_][\w.\-]*)[ \t]*\}[ \t]*$", text)
    if not match:
        return text
    alias_name = match.group(2)
    alias_block = find_named_block(text, alias_name)
    if not alias_block:
        return text
    indent = match.group(1)
    replacement = f"{indent}relaxationFactors\n{indent}{{\n{alias_block.body.rstrip()}\n{indent}}}"
    return text[: match.start()] + replacement + text[match.end() :]


def _remove_commented_relaxation_aliases(text: str) -> str:
    return re.sub(
        r"(?m)^[ \t]*//[ \t]*relaxationFactors[ \t]*\{[ \t]*\$[A-Za-z_][\w.\-]*[ \t]*\}[ \t]*(?:\r?\n)?",
        "",
        text,
    )


def _stabilized_equation_keys(root: Path, fv_solution_text: str) -> list[str]:
    fields = _stabilized_equation_fields(root)
    current = _current_equation_relaxation_entries(fv_solution_text)
    matching_existing = [
        key
        for key in current
        if "Final" not in key and any(_relaxation_key_covers_field(key, field) for field in fields)
    ]
    return matching_existing or fields


def _current_equation_relaxation_entries(text: str) -> dict[str, str]:
    relaxation = find_named_block(text, "relaxationFactors")
    if not relaxation:
        return {}
    equations = find_named_block(relaxation.body, "equations")
    if not equations:
        return {}
    return primitive_entries(equations.body)


def _relaxation_key_covers_field(key: str, field: str) -> bool:
    cleaned = key.strip().strip('"')
    if cleaned == field:
        return True
    if "|" in cleaned or "(" in cleaned:
        tokens = [item.strip("() ") for item in cleaned.replace("(", "").replace(")", "").split("|")]
        return field in tokens
    return False


def _relaxation_paths_for_field(text: str, block_name: str, group_name: str, field: str) -> list[str]:
    block = find_named_block(text, block_name)
    if not block:
        return [f"{block_name}/{group_name}/{field}"]
    group = find_named_block(block.body, group_name)
    if not group:
        return [f"{block_name}/{group_name}/{field}"]
    entries = primitive_entries(group.body)
    matching = [
        f"{block_name}/{group_name}/{_quote_key_if_needed(key)}"
        for key in entries
        if _relaxation_key_covers_field(key, field)
    ]
    return matching or [f"{block_name}/{group_name}/{field}"]


def _set_entry_if_safer(
    text: str,
    key: str,
    value: str,
    *,
    numeric_mode: str,
    min_value: float | None = None,
    max_value: float | None = None,
) -> tuple[str, dict[str, object | None] | None]:
    before = _entry_value(text, key)
    before_number = _safe_float(before)
    if before_number is not None:
        if numeric_mode == "raise_minimum" and min_value is not None and before_number >= min_value:
            return text, None
        if numeric_mode == "lower_maximum" and max_value is not None and before_number <= max_value:
            return text, None
    after_text = replace_or_add_dictionary_entry(text, _quote_dictionary_path_key(key), value)
    if after_text == text:
        return text, None
    return after_text, {"before": before, "after": value}


def _entry_value(text: str, key: str) -> str | None:
    parts = [part.strip() for part in key.split("/") if part.strip()]
    if not parts:
        return None
    body = text
    for block_name in parts[:-1]:
        block = find_named_block(body, block_name)
        if not block:
            return None
        body = block.body
    return primitive_entry(body, parts[-1]) or primitive_entry(body, _quote_key_if_needed(parts[-1]))


def _quote_dictionary_path_key(key: str) -> str:
    parts = [part.strip() for part in key.split("/") if part.strip()]
    if not parts:
        return key
    parts[-1] = _quote_key_if_needed(parts[-1])
    return "/".join(parts)


def _quote_key_if_needed(key: str) -> str:
    if key.startswith('"') and key.endswith('"'):
        return key
    if any(char in key for char in "()|*"):
        return f'"{key}"'
    return key


def _bounded_float(value: float, *, low: float, high: float, name: str) -> float:
    number = float(value)
    if number < low or number > high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return number


def _validated_relaxation_map(
    values: dict[str, float],
    *,
    low: float,
    high: float,
    name: str,
) -> dict[str, float]:
    result: dict[str, float] = {}
    for key, value in values.items():
        field = str(key).strip().strip('"')
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", field):
            raise ValueError(f"{name} contains invalid field key: {key!r}")
        result[field] = _bounded_float(float(value), low=low, high=high, name=f"{name}/{field}")
    return result


def _validated_field_names(fields: list[str]) -> list[str]:
    result: list[str] = []
    for item in fields:
        field = str(item).strip().strip('"')
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", field):
            raise ValueError(f"invalid field name: {item!r}")
        if field in result:
            continue
        result.append(field)
    return result


def _default_transport_solver_fields(zero_fields: set[str]) -> list[str]:
    candidates = ["U", "k", "epsilon", "omega", "nuTilda", "R", "v2", "f", "e", "h", "T"]
    return [field for field in candidates if field in zero_fields]


def _fvoptions_header() -> str:
    return """FoamFile
{
    version     2.0;
    format      ascii;
    class       dictionary;
    object      fvOptions;
}
"""


def _active_limit_temperature_blocks(text: str) -> dict[str, tuple[float, float]]:
    result: dict[str, tuple[float, float]] = {}
    for block in named_blocks(text):
        entries = primitive_entries(block.body)
        if str(entries.get("type") or "").strip() != "limitTemperature":
            continue
        active = str(entries.get("active") or "true").strip().lower()
        if active not in {"true", "yes", "on"}:
            continue
        min_value = _safe_float(entries.get("min"))
        max_value = _safe_float(entries.get("max"))
        if min_value is None or max_value is None:
            continue
        result[block.name] = (min_value, max_value)
    return result


def _active_limit_velocity_blocks(text: str) -> dict[str, float | None]:
    result: dict[str, float | None] = {}
    for block in named_blocks(text):
        entries = primitive_entries(block.body)
        if str(entries.get("type") or "").strip() != "limitVelocity":
            continue
        active = str(entries.get("active") or "true").strip().lower()
        if active not in {"true", "yes", "on"}:
            continue
        result[block.name] = _safe_float(entries.get("max"))
    return result


def _single_phase_turbulence_file(root: Path) -> Path | None:
    for rel in ("constant/turbulenceProperties", "constant/momentumTransport"):
        path = root / rel
        if path.is_file():
            return path
    return None


def _case_uses_spalart_allmaras(root: Path) -> bool:
    turbulence_path = _single_phase_turbulence_file(root)
    if turbulence_path is None:
        return False
    text = read_text(turbulence_path)
    ras = find_named_block(text, "RAS")
    model = primitive_entry(ras.body, "RASModel") if ras else primitive_entry(text, "RASModel")
    return str(model or "").strip().strip(";") == "SpalartAllmaras"


def _omega_field_template(root: Path, omega_value: float) -> str:
    patches = _mesh_patch_types(root)
    if not patches:
        raise ToolError("constant/polyMesh/boundary is missing or contains no patches")
    patch_blocks = "\n".join(
        _render_omega_patch_block(name, mesh_type, omega_value)
        for name, mesh_type in patches
    )
    return f"""FoamFile
{{
    version     2.0;
    format      ascii;
    class       volScalarField;
    object      omega;
}}
dimensions      [0 0 -1 0 0 0 0];
internalField   uniform {_format_float(omega_value)};
boundaryField
{{
{patch_blocks}
}}
"""


def _compressible_sensible_internal_energy_value(root: Path) -> float | None:
    if not has_perfect_gas_thermo(root):
        return None
    temperature = 300.0
    t_path = root / "0" / "T"
    if t_path.is_file():
        current = uniform_scalar_internal_field(read_text(t_path))
        if current is not None and current > 0:
            temperature = current
    energy = perfect_gas_sensible_internal_energy_for_temperature(root, temperature)
    if energy is None:
        return 1e-9
    return max(float(energy), 1e-9)


def _internal_energy_field_template(root: Path, energy_value: float) -> str:
    patches = _mesh_patch_types(root)
    if not patches:
        raise ToolError("constant/polyMesh/boundary is missing or contains no patches")
    patch_blocks = "\n".join(
        _render_internal_energy_patch_block(name, mesh_type, energy_value)
        for name, mesh_type in patches
    )
    return f"""FoamFile
{{
    version     2.0;
    format      ascii;
    class       volScalarField;
    object      e;
}}
dimensions      [0 2 -2 0 0 0 0];
internalField   uniform {_format_float(energy_value)};
boundaryField
{{
{patch_blocks}
}}
"""


def _render_internal_energy_patch_block(name: str, mesh_type: str, energy_value: float) -> str:
    constraint_types = {
        "empty",
        "symmetry",
        "symmetryPlane",
        "wedge",
        "cyclic",
        "cyclicAMI",
        "cyclicACMI",
        "processor",
        "processorCyclic",
    }
    if mesh_type == "wall":
        body = "        type zeroGradient;"
    elif mesh_type in constraint_types:
        body = f"        type {mesh_type};"
    else:
        body = f"""        type inletOutlet;
        inletValue uniform {_format_float(energy_value)};
        value uniform {_format_float(energy_value)};"""
    return f"""    {name}
    {{
{body}
    }}"""


def _mesh_patch_types(root: Path) -> list[tuple[str, str]]:
    boundary_file = find_mesh_boundary_file(root)
    if boundary_file is None:
        return []
    text = read_text(boundary_file)
    patches: list[tuple[str, str]] = []
    for block in named_blocks(text):
        if block.name == "FoamFile":
            continue
        entries = primitive_entries(block.body)
        if "nFaces" not in entries or "startFace" not in entries:
            continue
        patches.append((block.name, str(entries.get("type") or "patch")))
    return patches


def _render_omega_patch_block(name: str, mesh_type: str, omega_value: float) -> str:
    constraint_types = {
        "empty",
        "symmetry",
        "symmetryPlane",
        "wedge",
        "cyclic",
        "cyclicAMI",
        "cyclicACMI",
        "processor",
        "processorCyclic",
    }
    if mesh_type == "wall":
        body = f"""        type omegaWallFunction;
        value uniform {_format_float(omega_value)};"""
    elif mesh_type in constraint_types:
        body = f"        type {mesh_type};"
    else:
        body = f"""        type inletOutlet;
        inletValue uniform {_format_float(omega_value)};
        value uniform {_format_float(omega_value)};"""
    return f"""    {name}
    {{
{body}
    }}"""


def _add_field_to_parenthesized_regexes(text: str, field: str) -> str:
    def replace(match: re.Match[str]) -> str:
        quote = match.group(1) or ""
        body = match.group(2)
        suffix = match.group(3) or ""
        tokens = body.split("|")
        if field in tokens or "k" not in tokens:
            return match.group(0)
        insert_at = tokens.index("k") + 1
        if "epsilon" in tokens:
            insert_at = tokens.index("epsilon") + 1
        tokens.insert(insert_at, field)
        return f"{quote}({'|'.join(tokens)}){suffix}{quote}"

    return re.sub(r'("?)\(([A-Za-z0-9_|]+)\)(Final)?\1', replace, text)


def _pruned_solver_key_for_fields(name: str, fields: list[str]) -> str:
    cleaned = name.strip().strip('"')
    tokens, suffix = _regex_solver_key_parts(cleaned)
    if tokens:
        kept = [token for token in tokens if token in fields]
        if kept:
            return _render_pruned_solver_key(kept, suffix)
    if len(fields) == 1:
        return fields[0]
    return "(" + "|".join(fields) + ")"


def _compressible_upwind_scheme_entries(text: str) -> dict[str, str]:
    entries: dict[str, str] = {
        "divSchemes/div(phid,p)": "Gauss upwind",
        "divSchemes/div((phi|interpolate(rho)),p)": "bounded Gauss upwind",
    }
    for field in ("e", "h", "K", "Ekp", "T"):
        key = f"divSchemes/div(phi,{field})"
        if _entry_value(text, key) is not None:
            entries[key] = "bounded Gauss upwind"
    return entries


def _format_float(value: float) -> str:
    return f"{value:g}"


def _uniform_value_is_zero(value: str) -> bool:
    text = value.strip().rstrip(";")
    vector_match = re.search(r"\(([^\)]*)\)", text)
    if vector_match:
        parts = vector_match.group(1).split()
        if not parts:
            return False
        try:
            return all(abs(float(part)) <= 1e-15 for part in parts)
        except ValueError:
            return False
    scalar_match = re.fullmatch(r"(?:uniform\s+)?([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)", text)
    if not scalar_match:
        return False
    return abs(float(scalar_match.group(1))) <= 1e-15


def _as_internal_field_value(value: str) -> str:
    text = value.strip().rstrip(";")
    if text.startswith(("uniform ", "nonuniform ")):
        return text
    if re.fullmatch(r"\([^\)]*\)", text) or re.fullmatch(
        r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?",
        text,
    ):
        return f"uniform {text}"
    return text


def _primitive_entries_lenient(text: str) -> dict[str, str]:
    entries = primitive_entries(text)
    key_pattern = r'(?:"[^"\n]+"|[A-Za-z_][\w.\-]*|[A-Za-z_][^\s;{}\n]*)'
    for match in re.finditer(rf"({key_pattern})[ \t]+([^;{{}}][^;{{}}]*);", text):
        key = match.group(1).strip('"')
        entries.setdefault(key, match.group(2).strip())
    return entries


def _safe_float(value: object) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _normal_value(value: object) -> str:
    return " ".join(str(value or "").strip().split())


def _solver_block_targets_pressure(name: str) -> bool:
    cleaned = name.strip().strip('"')
    if cleaned in {"p", "pFinal", "p_rgh", "p_rghFinal", "pd", "pdFinal"}:
        return True
    if "p" not in cleaned:
        return False
    return bool(re.search(r"(^|[|()])p(?:Final)?($|[|()])", cleaned))


COMBINED_PRECONDITIONER_SOLVER_TOKENS = {
    "DILUPBiCGStab": ("PBiCGStab", "DILU"),
    "DILUPBiCG": ("PBiCG", "DILU"),
    "DICPCG": ("PCG", "DIC"),
    "FDICPCG": ("PCG", "FDIC"),
}


def _find_solver_subblock(solvers_body: str, name: str):
    return find_named_block(solvers_body, name) or find_named_block(solvers_body, _quote_key_if_needed(name))


def _render_solver_block(name: str, entries: dict[str, str]) -> str:
    ordered_keys = ["solver", "preconditioner", "smoother", "tolerance", "relTol", "minIter", "maxIter", "nSweeps"]
    rendered_name = _quote_key_if_needed(name)
    lines = [rendered_name, "    {"]
    emitted: set[str] = set()
    for key in ordered_keys:
        if key not in entries:
            continue
        lines.append(f"        {key:<15} {entries[key]};")
        emitted.add(key)
    for key, value in entries.items():
        if key in emitted:
            continue
        lines.append(f"        {_quote_key_if_needed(key):<15} {value};")
    lines.append("    }")
    return "\n".join(lines)


def _pressure_solver_fallback_block(name: str, entries: dict[str, str], *, matrix_type: str | None = None) -> str:
    rendered_name = _quote_key_if_needed(name)
    tolerance = entries.get("tolerance") or "1e-07"
    rel_tol = entries.get("relTol") or "0.01"
    min_iter = entries.get("minIter")
    min_iter_line = f"\n        minIter         {min_iter};" if min_iter is not None else ""
    if matrix_type == "asymmetric":
        return f"""{rendered_name}
    {{
        solver          PBiCGStab;
        preconditioner  DILU;
        tolerance       {tolerance};
        relTol          {rel_tol};{min_iter_line}
    }}"""
    return f"""{rendered_name}
    {{
        solver          PCG;
        preconditioner  DIC;
        tolerance       {tolerance};
        relTol          {rel_tol};{min_iter_line}
    }}"""


def _block_name_from_replacement(block_text: str) -> str:
    return block_text.strip().splitlines()[0].strip().strip('"')


def _add_missing_final_solver_blocks(text: str) -> tuple[str, dict[str, dict[str, object | None]]]:
    if not (find_named_block(text, "PIMPLE") or find_named_block(text, "PISO")):
        return text, {}
    solvers = find_named_block(text, "solvers")
    if not solvers:
        return text, {}
    blocks = named_blocks(solvers.body)
    if not blocks:
        return text, {}
    existing_names = [block.name.strip('"') for block in blocks]
    changed: dict[str, dict[str, object | None]] = {}
    additions: list[str] = []
    for block in blocks:
        name = block.name.strip('"')
        targets = _missing_final_targets_for_solver_key(name, existing_names)
        if not targets:
            continue
        entries = primitive_entries(block.body)
        if not entries:
            continue
        final_entries = dict(entries)
        final_entries["relTol"] = "0"
        final_name = targets[0] if len(targets) == 1 else _combined_final_regex(targets)
        additions.append(_render_solver_block(final_name, final_entries))
        existing_names.append(final_name)
        changed[f"solvers/{_quote_key_if_needed(final_name)}"] = {
            "source_solver_block": _quote_key_if_needed(name),
            "covered_final_fields": targets,
            "after_relTol": "0",
        }
    if not additions:
        return text, {}
    insertion = "\n" + "\n".join(additions) + "\n"
    return text[: solvers.end - 1] + insertion + text[solvers.end - 1 :], changed


def _missing_final_targets_for_solver_key(name: str, existing_names: list[str]) -> list[str]:
    cleaned = name.strip().strip('"')
    if not cleaned or "Final" in cleaned:
        return []
    candidate_fields = ["p", "p_rgh", "pd", "pcorr", "U", "k", "epsilon", "omega", "R", "nuTilda", "v2", "f"]
    targets: list[str] = []
    for field in candidate_fields:
        if not _solver_key_covers_name(cleaned, field):
            continue
        final_name = f"{field}Final"
        if any(_solver_key_covers_name(existing, final_name) for existing in existing_names):
            continue
        targets.append(final_name)
    return targets


def _combined_final_regex(final_names: list[str]) -> str:
    return "(" + "|".join(final_names) + ")"


def _solver_key_covers_name(key: str, target: str) -> bool:
    candidate = key.strip().strip('"')
    if candidate == target:
        return True
    if not any(char in candidate for char in "().*|"):
        return False
    try:
        return re.fullmatch(candidate, target) is not None
    except re.error:
        return False


def _has_unquoted_regex_solver_key(body: str) -> bool:
    key_pattern = r'([A-Za-z_][\w.\-]*(?:\|[A-Za-z_][\w.\-]*)+|\([^){};\n]+\)[A-Za-z_][\w.\-]*|\([^){};\n]+\))'
    inline_pattern = re.compile(rf"(?m)^[ \t]*{key_pattern}[ \t]*\{{")
    split_pattern = re.compile(rf"(?m)^[ \t]*{key_pattern}[ \t]*\r?\n[ \t]*\{{")
    return bool(inline_pattern.search(body) or split_pattern.search(body))
