from __future__ import annotations

from typing import Any


POSTPROCESS_ITEM_CATALOG: dict[str, dict[str, object]] = {
    "field_extrema": {
        "layer": "during_run",
        "description": "Write min/max diagnostics for existing fields.",
        "requires_inputs": [],
        "function_objects": ["fieldMinMax"],
    },
    "residual_summary": {
        "layer": "post_run",
        "description": "Summarize residual and continuity histories from solver logs.",
        "requires_inputs": ["solver log"],
        "function_objects": [],
    },
    "y_plus": {
        "layer": "during_run",
        "description": "Write near-wall yPlus diagnostics for turbulent wall-bounded cases.",
        "requires_inputs": ["wall patches", "turbulence model"],
        "function_objects": ["yPlus"],
    },
    "wall_shear_stress": {
        "layer": "during_run",
        "description": "Write wallShearStress data on wall patches.",
        "requires_inputs": ["wall patches"],
        "function_objects": ["wallShearStress"],
    },
    "wall_cp_cf": {
        "layer": "post_run",
        "description": "Compute wall pressure and skin-friction coefficient distributions from sampled fields and wall shear.",
        "requires_inputs": ["wall patches", "freestream normalization"],
        "function_objects": ["wallShearStress", "fieldMinMax"],
    },
    "force_coefficients": {
        "layer": "during_run",
        "description": "Write integrated force and moment coefficients.",
        "requires_inputs": ["force patches", "rhoInf", "magUInf", "Aref", "lRef"],
        "function_objects": ["forceCoeffs"],
    },
    "line_profiles": {
        "layer": "during_run",
        "description": "Sample fields along explicit lines or TMR reference stations.",
        "requires_inputs": ["sample stations", "fields"],
        "function_objects": ["sets"],
    },
    "surface_distribution": {
        "layer": "during_run",
        "description": "Sample selected fields on surfaces or boundary patches.",
        "requires_inputs": ["surface or patch selection", "fields"],
        "function_objects": ["surfaces"],
    },
    "probe_timeseries": {
        "layer": "during_run",
        "description": "Write point probe time histories.",
        "requires_inputs": ["probe locations", "fields"],
        "function_objects": ["probes"],
    },
    "reattachment_length": {
        "layer": "post_run",
        "description": "Estimate reattachment from the wall-shear zero crossing.",
        "requires_inputs": ["wall shear distribution"],
        "function_objects": ["wallShearStress"],
    },
    "mass_flow_balance": {
        "layer": "post_run",
        "description": "Compare inlet and outlet mass fluxes.",
        "requires_inputs": ["inlet/outlet patches", "flux field"],
        "function_objects": ["surfaceFieldValue"],
    },
    "tmr_reference_compare": {
        "layer": "visualization_compare",
        "description": "Compare normalized post-processing results against a TMR reference data specification.",
        "requires_inputs": ["reference_case", "postprocess_results"],
        "function_objects": [],
    },
}


POSTPROCESS_ITEM_ALIASES = {
    "wall_cf_cp": "wall_cp_cf",
    "cp_cf": "wall_cp_cf",
    "cp": "wall_cp_cf",
    "cf": "wall_cp_cf",
    "profiles": "line_profiles",
    "profile_sampling": "line_profiles",
    "sampling": "line_profiles",
    "forces": "force_coefficients",
    "forcecoeffs": "force_coefficients",
    "yplus": "y_plus",
    "wall_shear": "wall_shear_stress",
    "wss": "wall_shear_stress",
    "reattachment": "reattachment_length",
    "tmr_compare": "tmr_reference_compare",
    "reference_compare": "tmr_reference_compare",
}


def normalize_postprocess_requests(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    items = raw if isinstance(raw, list) else [raw]
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for item in items:
        if isinstance(item, str):
            record: dict[str, Any] = {"item": item}
        elif isinstance(item, dict):
            record = dict(item)
        else:
            continue
        name = _normalize_item_name(record.get("item") or record.get("target_id") or record.get("quantity"))
        if not name:
            continue
        record["item"] = name
        record["patches"] = _string_list(record.get("patches"))
        record["fields"] = _string_list(record.get("fields"))
        record["options"] = dict(record.get("options")) if isinstance(record.get("options"), dict) else {}
        for key in ("reference_case", "compare_to"):
            if record.get(key) is not None:
                record[key] = str(record[key]).strip() or None
        key = (
            name,
            ",".join(record["patches"]),
            ",".join(record["fields"]),
        )
        if key in seen:
            continue
        seen.add(key)
        normalized.append(record)
    return normalized


def postprocess_item_catalog() -> list[dict[str, object]]:
    return [
        {"item": item, **dict(spec)}
        for item, spec in sorted(POSTPROCESS_ITEM_CATALOG.items())
    ]


def _normalize_item_name(value: Any) -> str | None:
    name = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    name = POSTPROCESS_ITEM_ALIASES.get(name, name)
    return name if name in POSTPROCESS_ITEM_CATALOG else None


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    return [str(item).strip() for item in items if str(item).strip()]
