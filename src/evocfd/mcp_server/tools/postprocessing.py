from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
from typing import Any
from uuid import uuid4

from evocfd.contracts import MCPResult
from evocfd.mcp_server.tools.common import (
    ToolError,
    find_mesh_boundary_file,
    read_text,
    resolve_case_path,
    resolve_relative_case_file,
)
from evocfd.mcp_server.tools.foam_dict import (
    find_named_block,
    named_blocks,
    parse_boundary_file,
    replace_named_block_body,
)
from evocfd.postprocessing import infer_postprocess_targets, normalize_postprocess_requests, postprocess_item_catalog


SAFE_FIELD_CANDIDATES = ("p", "U", "T", "e", "h", "rho", "k", "epsilon", "omega", "nuTilda", "nut", "alphat")


def infer_tmr_postprocess_targets(
    case_path: str | Path,
    *,
    description: str | None = None,
    case_id: str | None = None,
    postprocess_requests: list[dict[str, object]] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "infer_tmr_postprocess_targets"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        requests = normalize_postprocess_requests(postprocess_requests)
        targets = _targets_from_requests(requests) if requests else [
            target.as_dict()
            for target in infer_postprocess_targets(description=description, case_id=case_id, case_path=root)
        ]
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "postprocess_item_catalog": postprocess_item_catalog(),
                "postprocess_requests": requests,
                "targets": targets,
                "target_ids": [str(target.get("target_id")) for target in targets],
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def upsert_openfoam_postprocessing(
    case_path: str | Path,
    *,
    targets: list[dict[str, object]] | None = None,
    postprocess_requests: list[dict[str, object]] | None = None,
    description: str | None = None,
    case_id: str | None = None,
    execute_control: str = "writeTime",
    write_control: str = "writeTime",
    reference_values: dict[str, object] | None = None,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "upsert_openfoam_postprocessing"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        control = resolve_relative_case_file(root, "system/controlDict", must_exist=True)
        before = read_text(control)
        requests = normalize_postprocess_requests(postprocess_requests)
        target_records = _normalize_targets(
            targets,
            postprocess_requests=requests,
            description=description,
            case_id=case_id,
            case_path=root,
        )
        plan = _function_object_plan(
            root,
            target_records,
            existing_function_types=_existing_function_object_types(before),
            execute_control=execute_control,
            write_control=write_control,
            reference_values=reference_values or {},
        )
        blocks = plan["blocks"]
        if not blocks:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="skipped",
                artifacts={**_public_plan(plan), "changed": False, "relative_path": "system/controlDict"},
                diagnostics=plan["diagnostics"],
            )

        after = _upsert_function_objects(before, blocks)
        after, cleanup_diagnostics = _remove_invalid_streamline_includes(after, root)
        plan["diagnostics"].extend(cleanup_diagnostics)
        if after == before:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="skipped",
                artifacts={**_public_plan(plan), "changed": False, "relative_path": "system/controlDict"},
                diagnostics=[*plan["diagnostics"], {"type": "no_change", "message": "post-processing objects already present"}],
            )

        from .validation import validate_openfoam_file_content

        validation = validate_openfoam_file_content(root, "system/controlDict", after, enforce_mesh_coverage=False)
        if validation.status != "success":
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                artifacts={**validation.artifacts, **_public_plan(plan), "blocked_write": True},
                diagnostics=[
                    *plan["diagnostics"],
                    *[
                        {**diagnostic, "type": f"postprocessing_{diagnostic.get('type', 'validation_failed')}"}
                        for diagnostic in validation.diagnostics
                    ],
                ],
            )

        backup = _write_with_backup(control, after)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                **_public_plan(plan),
                "relative_path": "system/controlDict",
                "target_path": str(control),
                "backup_path": str(backup),
                "changed": True,
            },
            diagnostics=plan["diagnostics"],
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def apply_flat_plate_recycling_inlet_profile(
    case_path: str | Path,
    *,
    sample_x: float = 1.0,
    alpha: float = 0.3,
    inlet_patch: str = "inlet",
    time_name: str = "latest",
    fields: list[str] | None = None,
    sample_band_width: float = 0.002,
    write_zero_fields: bool = True,
    action_id: str | None = None,
) -> MCPResult:
    """Recycle a developed flat-plate profile from the latest field into inlet BCs."""

    tool_name = "apply_flat_plate_recycling_inlet_profile"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        if not math.isfinite(sample_x):
            raise ToolError("sample_x must be finite")
        if not math.isfinite(alpha) or alpha < 0.0 or alpha > 1.0:
            raise ToolError("alpha must be in [0, 1]")
        if sample_band_width < 0.0:
            raise ToolError("sample_band_width must be non-negative")

        root = resolve_case_path(case_path)
        time_dir = _resolve_time_dir(root, time_name)
        c_path = time_dir / "C"
        if not c_path.is_file():
            raise ToolError(
                f"cell-centre field C is missing at time {time_dir.name}; run postProcess -func writeCellCentres first"
            )

        requested_fields = list(fields or [])
        if not requested_fields:
            requested_fields = ["U"]
            if (time_dir / "nuTilda").is_file():
                requested_fields.append("nuTilda")
        unsupported = [field for field in requested_fields if field not in {"U", "nuTilda"}]
        if unsupported:
            raise ToolError(f"unsupported recycling fields: {', '.join(unsupported)}")
        for field in requested_fields:
            if not (time_dir / field).is_file():
                raise ToolError(f"field {field} is missing at time {time_dir.name}")

        cell_centres = _read_internal_vector_values(c_path)
        inlet_face_centres = _patch_face_centers(root, inlet_patch)
        if not cell_centres:
            raise ToolError("C internalField is empty")
        if not inlet_face_centres:
            raise ToolError(f"inlet patch {inlet_patch} has no faces")
        wall_axis = _detect_profile_axis(inlet_face_centres, streamwise_axis=0)
        sample_indices = _sample_plane_indices(
            cell_centres,
            sample_x=sample_x,
            sample_band_width=sample_band_width,
            minimum_count=max(2, min(len(cell_centres), len(inlet_face_centres))),
        )
        if len(sample_indices) < 2:
            raise ToolError(f"not enough cells found near sample_x={sample_x}")

        changed_paths: list[dict[str, str]] = []
        summaries: dict[str, Any] = {}
        diagnostics: list[dict[str, str]] = []
        for field in requested_fields:
            field_path = time_dir / field
            if field == "U":
                internal_values = _read_internal_vector_values(field_path)
                if len(internal_values) != len(cell_centres):
                    raise ToolError("U internalField length does not match C")
                sampled = _sample_vector_component_to_patch(
                    cell_centres,
                    internal_values,
                    sample_indices=sample_indices,
                    target_points=inlet_face_centres,
                    profile_axis=wall_axis,
                    component=0,
                )
                old_values, old_diagnostic = _read_patch_vector_values_or_uniform(
                    field_path,
                    inlet_patch,
                    len(inlet_face_centres),
                )
                if old_diagnostic:
                    diagnostics.append(old_diagnostic)
                recycled = [
                    [(1.0 - alpha) * old[0] + alpha * value, 0.0, 0.0]
                    for old, value in zip(old_values, sampled)
                ]
                patch_body = _format_vector_patch_body(recycled)
                summaries[field] = {
                    "sampled_streamwise_range": _number_range(sampled),
                    "recycled_streamwise_range": _number_range([item[0] for item in recycled]),
                    "old_streamwise_range": _number_range([item[0] for item in old_values]),
                }
            else:
                internal_scalars = _read_internal_scalar_values(field_path)
                if len(internal_scalars) != len(cell_centres):
                    raise ToolError(f"{field} internalField length does not match C")
                sampled_scalars = _sample_scalar_to_patch(
                    cell_centres,
                    internal_scalars,
                    sample_indices=sample_indices,
                    target_points=inlet_face_centres,
                    profile_axis=wall_axis,
                )
                old_scalars, old_diagnostic = _read_patch_scalar_values_or_uniform(
                    field_path,
                    inlet_patch,
                    len(inlet_face_centres),
                )
                if old_diagnostic:
                    diagnostics.append(old_diagnostic)
                recycled_scalars = [
                    max((1.0 - alpha) * old + alpha * sampled, 0.0)
                    for old, sampled in zip(old_scalars, sampled_scalars)
                ]
                patch_body = _format_scalar_patch_body(recycled_scalars)
                summaries[field] = {
                    "sampled_range": _number_range(sampled_scalars),
                    "recycled_range": _number_range(recycled_scalars),
                    "old_range": _number_range(old_scalars),
                }

            for target in _field_patch_targets(root, time_dir.name, field, write_zero_fields=write_zero_fields):
                before = read_text(target)
                after = _replace_boundary_field_patch(before, inlet_patch, patch_body)
                if after != before:
                    backup = _write_with_backup(target, after)
                    changed_paths.append(
                        {
                            "relative_path": str(target.relative_to(root)).replace("\\", "/"),
                            "backup_path": str(backup),
                        }
                    )

        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success" if changed_paths else "skipped",
            artifacts={
                "case_path": str(root),
                "time_name": time_dir.name,
                "inlet_patch": inlet_patch,
                "sample_x": sample_x,
                "sample_band_width": sample_band_width,
                "sampled_cell_count": len(sample_indices),
                "inlet_face_count": len(inlet_face_centres),
                "profile_axis": ("x", "y", "z")[wall_axis],
                "alpha": alpha,
                "fields": requested_fields,
                "field_summaries": summaries,
                "changed_paths": changed_paths,
                "postprocess_repair_decision": "physical_configuration_continue",
                "repair_run_mode": "continuation_from_latest_time",
                "preserve_time_directories": True,
                "preserve_solver_outputs": True,
                "preserve_solver_controls": True,
                "next_recommended_tool": "prepare_solver_continuation_from_latest_time",
                "changed": bool(changed_paths),
            },
            diagnostics=diagnostics,
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def collect_postprocessing_outputs(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "collect_postprocessing_outputs"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        post_root = root / "postProcessing"
        outputs: list[dict[str, object]] = []
        if post_root.is_dir():
            for path in sorted(item for item in post_root.rglob("*") if item.is_file()):
                rel = path.relative_to(root).as_posix()
                outputs.append(
                    {
                        "relative_path": rel,
                        "bytes": path.stat().st_size,
                        "function_object": path.relative_to(post_root).parts[0],
                    }
                )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "postprocessing_root": str(post_root),
                "exists": post_root.is_dir(),
                "output_count": len(outputs),
                "outputs": outputs,
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def extract_openfoam_postprocessing_results(
    case_path: str | Path,
    *,
    output_relative_path: str = "postprocess_results.json",
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "extract_openfoam_postprocessing_results"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        post_root = root / "postProcessing"
        results: dict[str, Any] = {
            "schema": "evocfd.postprocess_results.v1",
            "case_path": str(root),
            "scalar_metrics": {},
            "series": {},
            "files_parsed": [],
            "files_skipped": [],
        }
        if post_root.is_dir():
            for path in sorted(item for item in post_root.rglob("*") if item.is_file()):
                rel = path.relative_to(root).as_posix()
                parsed = _parse_postprocessing_file(path)
                if parsed is None:
                    results["files_skipped"].append(rel)
                    continue
                results["files_parsed"].append(rel)
                for key, values in parsed.get("series", {}).items():
                    results["series"].setdefault(key, []).extend(values)
                for key, value in parsed.get("scalar_metrics", {}).items():
                    results["scalar_metrics"][key] = value
        surface = _extract_wall_surface_distributions(root)
        for key, values in surface.get("series", {}).items():
            results["series"].setdefault(key, []).extend(values)
        for key, value in surface.get("scalar_metrics", {}).items():
            results["scalar_metrics"][key] = value
        output_path = resolve_relative_case_file(root, output_relative_path, must_exist=False)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(results, indent=2, sort_keys=True), encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "output_relative_path": output_relative_path,
                "output_path": str(output_path),
                "metric_count": len(results["scalar_metrics"]),
                "series_count": len(results["series"]),
                "files_parsed": results["files_parsed"],
                "files_skipped": results["files_skipped"],
                "scalar_metrics": results["scalar_metrics"],
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def compare_postprocessing_results(
    case_path: str | Path,
    *,
    reference_spec: dict[str, Any],
    results_relative_path: str = "postprocess_results.json",
    output_relative_path: str = "postprocess_comparison.json",
    quality_mode: str = "strict",
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "compare_postprocessing_results"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        results_path = resolve_relative_case_file(root, results_relative_path, must_exist=False)
        if not results_path.is_file():
            extracted = extract_openfoam_postprocessing_results(root, output_relative_path=results_relative_path)
            if extracted.status != "success":
                return extracted.model_copy(update={"action_id": action_id, "tool_name": tool_name})
        results = json.loads(results_path.read_text(encoding="utf-8"))
        scalars = dict(results.get("scalar_metrics", {}))
        # Availability applies to any extracted output, including valid zeros;
        # the wall-coefficient-specific finite_nonzero metric is not universal.
        if scalars or any(results.get("series", {}).values()):
            scalars.setdefault("postprocess.output_available", 1.0)
        comparisons = _compare_scalar_metrics(scalars, reference_spec)
        series_comparisons = _compare_reference_series(root, reference_spec)
        quality_mode_normalized = _normalize_postprocess_quality_mode(quality_mode)
        comparisons, series_comparisons = _apply_postprocess_quality_mode(
            comparisons,
            series_comparisons,
            quality_mode=quality_mode_normalized,
        )
        summary = _comparison_summary(comparisons, series_comparisons)
        physical_feedback = _physical_feedback_from_comparison(comparisons, series_comparisons)
        payload = {
            "schema": "evocfd.postprocess_comparison.v1",
            "case_path": str(root),
            "quality_mode": quality_mode_normalized,
            "reference_spec": reference_spec,
            "summary": summary,
            "comparisons": comparisons,
            "series_comparisons": series_comparisons,
            "physical_feedback": physical_feedback,
        }
        output_path = resolve_relative_case_file(root, output_relative_path, must_exist=False)
        _mkdir_long_path_safe(output_path.parent)
        output_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        archive = _archive_postprocess_comparison_outputs(
            root,
            output_path=output_path,
            results_relative_path=results_relative_path,
            series_comparisons=series_comparisons,
            action_id=action_id,
        )
        payload["archive"] = archive
        output_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        archived_comparison = archive.get("files", {}).get("comparison_json")
        if archived_comparison:
            archived_comparison_path = root / archived_comparison
            _mkdir_long_path_safe(archived_comparison_path.parent)
            shutil.copy2(_long_path_safe(output_path), _long_path_safe(archived_comparison_path))
        status = "success" if summary["failed"] == 0 and summary["missing"] == 0 else "failed"
        diagnostics = []
        if summary["missing"]:
            diagnostics.append({"type": "postprocess_comparison_missing_metrics", "missing": summary["missing"]})
        if summary["failed"]:
            diagnostics.append({"type": "postprocess_comparison_tolerance_failed", "failed": summary["failed"]})
        diagnostics.extend(physical_feedback)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status=status,
            artifacts={
                "case_path": str(root),
                "results_relative_path": results_relative_path,
                "output_relative_path": output_relative_path,
                "output_path": str(output_path),
                "quality_mode": quality_mode_normalized,
                "summary": summary,
                "comparisons": comparisons,
                "series_comparisons": series_comparisons,
                "physical_feedback": physical_feedback,
                "archive": archive,
            },
            diagnostics=diagnostics,
        )
    except (ToolError, json.JSONDecodeError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def render_postprocessing_report(
    case_path: str | Path,
    *,
    comparison_relative_path: str = "postprocess_comparison.json",
    results_relative_path: str = "postprocess_results.json",
    output_relative_path: str = "postprocess_report.md",
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "render_postprocessing_report"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        comparison_path = resolve_relative_case_file(root, comparison_relative_path, must_exist=False)
        results_path = resolve_relative_case_file(root, results_relative_path, must_exist=False)
        if comparison_path.is_file():
            payload = json.loads(comparison_path.read_text(encoding="utf-8"))
            report = _comparison_markdown_report(payload)
            source = comparison_relative_path
        elif results_path.is_file():
            payload = json.loads(results_path.read_text(encoding="utf-8"))
            report = _results_markdown_report(payload)
            source = results_relative_path
        else:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                diagnostics=[
                    {
                        "type": "postprocess_report_missing_inputs",
                        "message": "Neither postprocess_comparison.json nor postprocess_results.json exists.",
                    }
                ],
            )
        output_path = resolve_relative_case_file(root, output_relative_path, must_exist=False)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(report, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "source_relative_path": source,
                "output_relative_path": output_relative_path,
                "output_path": str(output_path),
                "bytes": output_path.stat().st_size,
            },
        )
    except (ToolError, json.JSONDecodeError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def assess_openfoam_convergence(
    case_path: str | Path,
    *,
    log_path: str | Path | None = None,
    residual_threshold: float = 1e-6,
    required_fields: list[str] | None = None,
    output_relative_path: str = "convergence_assessment.json",
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "assess_openfoam_convergence"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        selected_log = _resolve_solver_log(root, log_path)
        if selected_log is None:
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                diagnostics=[{"type": "convergence_log_missing", "message": "No solver log was found."}],
            )
        log_text = read_text(selected_log)
        solver_records = _solver_residual_records(log_text)
        continuity_records = _continuity_error_records(log_text)
        required = list(required_fields or [])
        fields = required or sorted({str(record["field"]) for record in solver_records})
        latest_by_field = _latest_solver_records_by_field(solver_records, fields)
        field_status = {}
        for field in fields:
            latest = latest_by_field.get(field)
            latest_initial = latest.get("initial_residual") if latest else None
            field_status[field] = {
                "latest_initial_residual": latest_initial,
                "latest_final_residual": latest.get("final_residual") if latest else None,
                "latest_time": latest.get("time") if latest else None,
                "converged": latest_initial is not None and latest_initial <= residual_threshold,
            }
        converged_line = bool(re.search(r"\b(?:SIMPLE|PIMPLE|PISO)\s+solution\s+converged\b", log_text, re.IGNORECASE))
        residuals_ok = bool(field_status) and all(bool(item["converged"]) for item in field_status.values())
        status = "success" if residuals_ok or converged_line else "failed"
        payload = {
            "schema": "evocfd.convergence_assessment.v1",
            "case_path": str(root),
            "log_path": str(selected_log),
            "residual_threshold": residual_threshold,
            "required_fields": fields,
            "converged": status == "success",
            "converged_line_detected": converged_line,
            "field_status": field_status,
            "solver_records": solver_records,
            "continuity_records": continuity_records,
            "latest_continuity": continuity_records[-1] if continuity_records else None,
        }
        output_path = resolve_relative_case_file(root, output_relative_path, must_exist=False)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        diagnostics = []
        if status != "success":
            diagnostics.append(
                {
                    "type": "solver_not_converged",
                    "message": "Latest initial residuals did not meet the requested threshold and no solver convergence line was detected.",
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status=status,
            artifacts={
                "case_path": str(root),
                "log_path": str(selected_log),
                "output_relative_path": output_relative_path,
                "output_path": str(output_path),
                "residual_threshold": residual_threshold,
                "converged": status == "success",
                "field_status": field_status,
                "latest_continuity": payload["latest_continuity"],
                "record_count": len(solver_records),
            },
            diagnostics=diagnostics,
        )
    except (ToolError, ValueError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def render_postprocessing_visualization(
    case_path: str | Path,
    *,
    results_relative_path: str = "postprocess_results.json",
    comparison_relative_path: str = "postprocess_comparison.json",
    convergence_relative_path: str = "convergence_assessment.json",
    output_relative_path: str = "postprocess_visualization.svg",
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "render_postprocessing_visualization"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        results = _read_optional_json(root, results_relative_path)
        comparison = _read_optional_json(root, comparison_relative_path)
        convergence = _read_optional_json(root, convergence_relative_path)
        if not any((results, comparison, convergence)):
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                diagnostics=[
                    {
                        "type": "postprocess_visualization_missing_inputs",
                        "message": "No standard postprocessing, comparison, or convergence JSON artifact exists.",
                    }
                ],
            )
        svg = _postprocess_svg(results=results, comparison=comparison, convergence=convergence)
        output_path = resolve_relative_case_file(root, output_relative_path, must_exist=False)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(svg, encoding="utf-8")
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "output_relative_path": output_relative_path,
                "output_path": str(output_path),
                "bytes": output_path.stat().st_size,
                "has_results": bool(results),
                "has_comparison": bool(comparison),
                "has_convergence": bool(convergence),
            },
        )
    except (ToolError, json.JSONDecodeError) as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def _normalize_targets(
    targets: list[dict[str, object]] | None,
    *,
    postprocess_requests: list[dict[str, Any]] | None,
    description: str | None,
    case_id: str | None,
    case_path: Path,
) -> list[dict[str, object]]:
    if targets:
        return [dict(item) for item in targets]
    if postprocess_requests:
        return _targets_from_requests(postprocess_requests)
    inferred = infer_postprocess_targets(description=description, case_id=case_id, case_path=case_path)
    return [target.as_dict() for target in inferred]


def _targets_from_requests(requests: list[dict[str, Any]]) -> list[dict[str, object]]:
    targets: list[dict[str, object]] = []
    seen: set[str] = set()
    for request in requests:
        item = str(request.get("item") or "")
        for target in _target_ids_for_item(item):
            if target in seen:
                continue
            seen.add(target)
            targets.append(
                {
                    "target_id": target,
                    "quantity": item,
                    "rationale": "Requested explicitly via postprocess_requests.",
                    "function_objects": [],
                    "required_inputs": [],
                    "tags": ["explicit_postprocess_request"],
                    "request_item": item,
                    "request": request,
                }
            )
    return targets


def _target_ids_for_item(item: str) -> list[str]:
    mapping = {
        "field_extrema": ["field_extrema"],
        "y_plus": ["y_plus"],
        "wall_shear_stress": ["wall_shear_stress"],
        "wall_cp_cf": ["wall_cp_cf"],
        "force_coefficients": ["force_coefficients"],
        "line_profiles": ["profile_sampling"],
        "surface_distribution": ["surface_distribution"],
        "probe_timeseries": ["probe_timeseries"],
        "reattachment_length": ["wall_shear_stress", "reattachment_length"],
        "mass_flow_balance": ["mass_flow_balance"],
        "tmr_reference_compare": ["tmr_reference_compare"],
        "residual_summary": ["residual_summary"],
    }
    return mapping.get(item, [])


def _parse_postprocessing_file(path: Path) -> dict[str, Any] | None:
    name = path.name
    if name == "fieldMinMax.dat":
        return _parse_field_minmax(path)
    if name == "yPlus.dat":
        return _parse_y_plus(path)
    if name == "wallShearStress.dat":
        return _parse_wall_shear_stress(path)
    if name == "forceCoeffs.dat":
        return _parse_force_coeffs(path)
    if path.suffix.lower() in {".xy", ".dat", ".csv"} and "sample" in str(path).lower():
        return _parse_sample_profile(path)
    return None


def _parse_field_minmax(path: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    latest: dict[str, dict[str, float]] = {}
    for line in read_text(path).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.match(
            r"^\s*(\S+)\s+(\S+)\s+(\S+)\s+\(([^)]*)\)\s+(\S+)\s+\(([^)]*)\)",
            line,
        )
        if not match:
            continue
        time_value = _safe_float(match.group(1))
        field = match.group(2)
        min_value = _safe_float(match.group(3))
        max_value = _safe_float(match.group(5))
        row = {
            "time": time_value,
            "field": field,
            "min": min_value,
            "max": max_value,
            "location_min": _vector(match.group(4)),
            "location_max": _vector(match.group(6)),
        }
        rows.append(row)
        latest[field] = {"min": min_value, "max": max_value}
    metrics: dict[str, float] = {}
    for field, values in latest.items():
        metrics[f"field_extrema.{field}.min"] = values["min"]
        metrics[f"field_extrema.{field}.max"] = values["max"]
    return {"series": {"field_extrema": rows}, "scalar_metrics": metrics}


def _parse_y_plus(path: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    latest: dict[str, dict[str, float]] = {}
    for line in read_text(path).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        patch = parts[1]
        row = {
            "time": _safe_float(parts[0]),
            "patch": patch,
            "min": _safe_float(parts[2]),
            "max": _safe_float(parts[3]),
            "average": _safe_float(parts[4]),
        }
        rows.append(row)
        latest[patch] = {"min": row["min"], "max": row["max"], "average": row["average"]}
    metrics: dict[str, float] = {}
    for patch, values in latest.items():
        for key, value in values.items():
            metrics[f"y_plus.{patch}.{key}"] = value
    return {"series": {"y_plus": rows}, "scalar_metrics": metrics}


def _parse_wall_shear_stress(path: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    latest: dict[str, dict[str, float]] = {}
    for line in read_text(path).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.match(r"^\s*(\S+)\s+(\S+)\s+\(([^)]*)\)\s+\(([^)]*)\)", line)
        if not match:
            continue
        patch = match.group(2)
        min_vec = _vector(match.group(3))
        max_vec = _vector(match.group(4))
        row = {
            "time": _safe_float(match.group(1)),
            "patch": patch,
            "min": min_vec,
            "max": max_vec,
            "min_magnitude": _magnitude(min_vec),
            "max_magnitude": _magnitude(max_vec),
        }
        rows.append(row)
        latest[patch] = {"min_magnitude": row["min_magnitude"], "max_magnitude": row["max_magnitude"]}
    metrics: dict[str, float] = {}
    for patch, values in latest.items():
        for key, value in values.items():
            metrics[f"wall_shear_stress.{patch}.{key}"] = value
    return {"series": {"wall_shear_stress": rows}, "scalar_metrics": metrics}


def _parse_force_coeffs(path: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    latest: dict[str, float] = {}
    headers: list[str] = []
    for line in read_text(path).splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            tokens = stripped.lstrip("#").split()
            if tokens and tokens[0] == "Time" and len(tokens) > 1:
                headers = tokens
            continue
        parts = stripped.split()
        if len(parts) < 2:
            continue
        names = headers if len(headers) == len(parts) else ["Time", *[f"coeff_{index}" for index in range(1, len(parts))]]
        try:
            row = {names[index]: _safe_float(parts[index]) for index in range(len(parts))}
        except ValueError:
            continue
        rows.append(row)
        for name, value in row.items():
            if name == "Time":
                continue
            latest[name] = value
    metrics = {f"force_coefficients.{name}": value for name, value in latest.items()}
    return {"series": {"force_coefficients": rows}, "scalar_metrics": metrics}


def _parse_sample_profile(path: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for line in read_text(path).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        values = [float(item) for item in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", stripped)]
        if len(values) < 2:
            continue
        row: dict[str, Any] = {
            "x": values[0],
            "values": values[1:],
            "source_file": str(path),
        }
        if len(values) >= 4:
            vector = values[1:4]
            row["U"] = vector
            row["magU"] = _magnitude(vector)
        else:
            row["value"] = values[1]
        rows.append(row)
    if not rows:
        return {"series": {"profile_sampling": []}, "scalar_metrics": {}}
    return {
        "series": {
            "profile_sampling": rows,
            f"profile_sampling.{path.stem}": rows,
        },
        "scalar_metrics": {},
    }


def _compare_scalar_metrics(scalars: dict[str, Any], reference_spec: dict[str, Any]) -> list[dict[str, Any]]:
    metrics = reference_spec.get("metrics", [])
    if not isinstance(metrics, list):
        raise ToolError("reference_spec.metrics must be a list")
    comparisons: list[dict[str, Any]] = []
    for item in metrics:
        if not isinstance(item, dict):
            continue
        metric = str(item.get("metric") or item.get("name") or "")
        expected = item.get("expected", item.get("reference", item.get("value")))
        if not metric:
            continue
        actual = scalars.get(metric)
        record: dict[str, Any] = {
            "metric": metric,
            "expected": expected,
            "actual": actual,
            "status": "missing" if actual is None else "evaluated",
        }
        if actual is None or expected is None:
            comparisons.append(record)
            continue
        actual_f = _safe_float(actual)
        expected_f = _safe_float(expected)
        abs_error = abs(actual_f - expected_f)
        rel_error = abs_error / abs(expected_f) if expected_f else None
        tol_abs = item.get("tolerance_abs")
        tol_rel = item.get("tolerance_rel")
        pass_abs = tol_abs is None or abs_error <= _safe_float(tol_abs)
        pass_rel = tol_rel is None or (rel_error is not None and rel_error <= _safe_float(tol_rel))
        passed = pass_abs and pass_rel
        record.update(
            {
                "actual": actual_f,
                "expected": expected_f,
                "abs_error": abs_error,
                "rel_error": rel_error,
                "tolerance_abs": tol_abs,
                "tolerance_rel": tol_rel,
                "status": "pass" if passed else "fail",
            }
        )
        comparisons.append(record)
    return comparisons


def _compare_reference_series(root: Path, reference_spec: dict[str, Any]) -> list[dict[str, Any]]:
    series_specs = reference_spec.get("series", [])
    if not isinstance(series_specs, list):
        raise ToolError("reference_spec.series must be a list")
    comparisons: list[dict[str, Any]] = []
    for item in series_specs:
        if not isinstance(item, dict):
            continue
        series_id = str(item.get("series_id") or item.get("reference_id") or item.get("quantity") or "series")
        quantity = str(item.get("quantity") or "").strip()
        reference_points = _reference_series_points(root, item)
        actual_spec = item.get("actual") if isinstance(item.get("actual"), dict) else {}
        try:
            actual_points = _actual_series_points(root, item, actual_spec)
        except ToolError as exc:
            context = _series_postprocess_context(root, item, actual_spec, reason=str(exc))
            comparisons.append(
                {
                    "series_id": series_id,
                    "quantity": quantity,
                    "status": "missing",
                    "reason": str(exc),
                    "reference_points": len(reference_points),
                    "actual_points": 0,
                    **context,
                }
            )
            continue
        if not reference_points or not actual_points:
            if not reference_points:
                missing_reason = "reference series has no numeric points; postprocess_reference_spec is incomplete"
            else:
                missing_reason = "actual postprocess series has no numeric points"
            context = _series_postprocess_context(
                root,
                item,
                actual_spec,
                reason=missing_reason,
            )
            comparisons.append(
                {
                    "series_id": series_id,
                    "quantity": quantity,
                    "status": "missing",
                    "reason": missing_reason,
                    "reference_points": len(reference_points),
                    "actual_points": len(actual_points),
                    **context,
                }
            )
            continue
        paired = _pair_series_by_interpolation(actual_points, reference_points)
        if not paired:
            context = _series_postprocess_context(
                root,
                item,
                actual_spec,
                reason="actual and reference x-ranges do not overlap",
            )
            comparisons.append(
                {
                    "series_id": series_id,
                    "quantity": quantity,
                    "status": "missing",
                    "reason": "actual and reference x-ranges do not overlap",
                    "reference_points": len(reference_points),
                    "actual_points": len(actual_points),
                    "actual_x_range": [actual_points[0][0], actual_points[-1][0]],
                    "reference_x_range": [reference_points[0][0], reference_points[-1][0]],
                    **context,
                }
            )
            continue
        errors = [actual - expected for _, actual, expected in paired]
        abs_errors = [abs(value) for value in errors]
        actual_values = [value for _, value in actual_points]
        reference_values = [value for _, value in reference_points]
        tol_rmse = item.get("tolerance_rmse")
        tol_rel = item.get("tolerance_mean_abs_relative", item.get("tolerance_rel"))
        relative_floor = _series_relative_error_reference_floor(item)
        rel_pairs = [
            (actual, expected)
            for _, actual, expected in paired
            if abs(expected) > relative_floor
        ]
        rel_errors = [abs(actual - expected) / abs(expected) for actual, expected in rel_pairs]
        signed_rel = [(actual - expected) / abs(expected) for actual, expected in rel_pairs]
        rmse = math.sqrt(sum(value * value for value in errors) / len(errors))
        mae = sum(abs_errors) / len(abs_errors)
        mean_abs_relative_error = sum(rel_errors) / len(rel_errors) if rel_errors else None
        mean_signed_relative_error = sum(signed_rel) / len(signed_rel) if signed_rel else None
        bias = _series_bias_summary(mean_signed_relative_error)
        shape = _series_shape_summary(actual_points, reference_points)
        pass_rmse = tol_rmse is None or rmse <= _safe_float(tol_rmse)
        pass_rel = tol_rel is None or (
            mean_abs_relative_error is not None and mean_abs_relative_error <= _safe_float(tol_rel)
        )
        quality_primary_metric = _series_quality_primary_metric(
            item,
            quantity=quantity,
            series_id=series_id,
            reference_values=reference_values,
            tolerance_rmse=tol_rmse,
        )
        status = "pass" if pass_rmse and pass_rel else "fail"
        context = _series_postprocess_context(root, item, actual_spec, reason="")
        curve_files = _write_series_curve_exports(root, series_id, quantity, actual_points, reference_points, paired)
        comparisons.append(
            {
                "series_id": series_id,
                "quantity": quantity,
                "status": status,
                "actual_kind": actual_spec.get("kind"),
                "reference_points": len(reference_points),
                "actual_points": len(actual_points),
                "paired_points": len(paired),
                "curve_files": curve_files,
                "x_range": [paired[0][0], paired[-1][0]],
                "actual_range": [min(actual_values), max(actual_values)],
                "reference_range": [min(reference_values), max(reference_values)],
                "rmse": rmse,
                "mae": mae,
                "mean_abs_relative_error": mean_abs_relative_error,
                "mean_signed_relative_error": mean_signed_relative_error,
                "quality_primary_metric": quality_primary_metric,
                "pass_rmse": pass_rmse,
                "pass_relative": pass_rel,
                "relative_error_reference_floor": relative_floor,
                "relative_error_paired_points": len(rel_pairs),
                "relative_error_excluded_points": len(paired) - len(rel_pairs),
                "bias": bias,
                "shape": shape,
                "tolerance_rmse": tol_rmse,
                "tolerance_mean_abs_relative": tol_rel,
                "sample": [
                    {"x": x, "actual": actual, "expected": expected, "error": actual - expected}
                    for x, actual, expected in paired[: min(10, len(paired))]
                ],
                **context,
            }
        )
    return comparisons


def _write_series_curve_exports(
    root: Path,
    series_id: str,
    quantity: str,
    actual_points: list[tuple[float, float]],
    reference_points: list[tuple[float, float]],
    paired: list[tuple[float, float, float]],
) -> dict[str, str]:
    stem = _safe_series_file_stem(series_id or quantity or "series")
    output_dir = root / "postprocess_curves"
    _mkdir_long_path_safe(output_dir)
    actual_rel = Path("postprocess_curves") / f"{stem}_actual.csv"
    reference_rel = Path("postprocess_curves") / f"{stem}_reference.csv"
    paired_rel = Path("postprocess_curves") / f"{stem}_paired.csv"
    _write_numeric_csv(root / actual_rel, ("x", "actual"), actual_points)
    _write_numeric_csv(root / reference_rel, ("x", "reference"), reference_points)
    _write_numeric_csv(
        root / paired_rel,
        ("x", "actual", "reference", "error"),
        [(x, actual, expected, actual - expected) for x, actual, expected in paired],
    )
    return {
        "actual_csv": _posix_relative_path(actual_rel),
        "reference_csv": _posix_relative_path(reference_rel),
        "paired_csv": _posix_relative_path(paired_rel),
    }


def _archive_postprocess_comparison_outputs(
    root: Path,
    *,
    output_path: Path,
    results_relative_path: str,
    series_comparisons: list[dict[str, Any]],
    action_id: str,
) -> dict[str, Any]:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    action_hash = hashlib.sha1(action_id.encode("utf-8", errors="replace")).hexdigest()[:12]
    archive_rel = Path("postprocess_history") / f"cmp_{timestamp}_{action_hash}"
    archive_dir = root / archive_rel
    _mkdir_long_path_safe(archive_dir)
    files: dict[str, str] = {}
    skipped_files: dict[str, dict[str, str]] = {}

    def copy_file(label: str, source: Path, dest_name: str) -> None:
        safe_source = _long_path_safe(source)
        if not safe_source.is_file():
            skipped_files[label] = {
                "source": str(source),
                "reason": "source file is missing",
            }
            return
        dest_rel = archive_rel / dest_name
        dest_path = root / dest_rel
        _mkdir_long_path_safe(dest_path.parent)
        try:
            shutil.copy2(safe_source, _long_path_safe(dest_path))
        except OSError as exc:
            skipped_files[label] = {
                "source": str(source),
                "destination": str(dest_path),
                "reason": f"{exc.__class__.__name__}: {exc}",
            }
            return
        files[label] = _posix_relative_path(dest_rel)

    copy_file("comparison_json", output_path, output_path.name)
    results_path = resolve_relative_case_file(root, results_relative_path, must_exist=False)
    copy_file("postprocess_results", results_path, results_path.name)
    for index, comparison in enumerate(series_comparisons):
        curve_files = comparison.get("curve_files") if isinstance(comparison, dict) else None
        if not isinstance(curve_files, dict):
            continue
        series_stem = _safe_series_file_stem(str(comparison.get("series_id") or f"series_{index}"))
        for key, relative in sorted(curve_files.items()):
            if not isinstance(relative, str):
                continue
            source = root / Path(relative)
            suffix = key[:-4] if key.endswith("_csv") else key
            copy_file(f"series_{index}_{key}", source, f"{series_stem}_{suffix}.csv")

    return {
        "schema": "evocfd.postprocess_archive.v1",
        "directory": _posix_relative_path(archive_rel),
        "created_at_utc": timestamp,
        "file_count": len(files),
        "files": files,
        "skipped_files": skipped_files,
    }


def _mkdir_long_path_safe(path: Path) -> None:
    _long_path_safe(path).mkdir(parents=True, exist_ok=True)


def _long_path_safe(path: Path) -> Path:
    if os.name != "nt":
        return path
    text = str(path.resolve(strict=False))
    if text.startswith("\\\\?\\"):
        return Path(text)
    if text.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + text.lstrip("\\"))
    return Path("\\\\?\\" + text)


def _safe_series_file_stem(value: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", value.strip())
    return stem.strip("._-") or "series"


def _write_numeric_csv(path: Path, headers: tuple[str, ...], rows: list[tuple[float, ...]]) -> None:
    with _long_path_safe(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        for row in rows:
            writer.writerow([_format_csv_float(value) for value in row])


def _format_csv_float(value: float) -> str:
    return f"{value:.12g}"


def _posix_relative_path(path: Path) -> str:
    return path.as_posix()


def _comparison_summary(
    comparisons: list[dict[str, Any]],
    series_comparisons: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    series = series_comparisons or []
    total = len(comparisons) + len(series)
    return {
        "total": total,
        "passed": sum(1 for item in [*comparisons, *series] if item.get("status") == "pass"),
        "failed": sum(1 for item in [*comparisons, *series] if item.get("status") == "fail"),
        "missing": sum(1 for item in [*comparisons, *series] if item.get("status") == "missing"),
    }


def _normalize_postprocess_quality_mode(value: str) -> str:
    normalized = str(value or "strict").strip().lower().replace("-", "_")
    if normalized in {"trend", "qualitative", "trend_only", "convergence_trend"}:
        return "trend"
    return "strict"


def _apply_postprocess_quality_mode(
    comparisons: list[dict[str, Any]],
    series_comparisons: list[dict[str, Any]],
    *,
    quality_mode: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if quality_mode != "trend":
        return comparisons, series_comparisons
    return (
        [_trend_mode_scalar_comparison(item) for item in comparisons],
        [_trend_mode_series_comparison(item) for item in series_comparisons],
    )


def _trend_mode_scalar_comparison(item: dict[str, Any]) -> dict[str, Any]:
    updated = dict(item)
    updated["strict_status"] = item.get("status")
    updated["quality_mode"] = "trend"
    if item.get("status") == "missing":
        updated["quality_reason"] = "scalar target metric is missing"
        return updated
    updated["status"] = "pass"
    updated["quality_reason"] = "scalar tolerance mismatch is advisory in trend quality mode"
    return updated


def _trend_mode_series_comparison(item: dict[str, Any]) -> dict[str, Any]:
    updated = dict(item)
    updated["strict_status"] = item.get("status")
    updated["quality_mode"] = "trend"
    if item.get("status") == "missing":
        updated["quality_reason"] = item.get("reason") or "target result curve is missing"
        return updated
    shape = item.get("shape") if isinstance(item.get("shape"), dict) else {}
    trend_failed = bool(
        shape.get("trend_mismatch")
        or shape.get("constant_like_actual")
        or shape.get("downstream_constant_like_actual")
    )
    updated["status"] = "fail" if trend_failed else "pass"
    updated["quality_reason"] = (
        "computed result curve trend/shape differs qualitatively from the reference"
        if trend_failed
        else "computed result curve trend/shape is qualitatively consistent with the reference"
    )
    return updated


def _safe_float(value: Any) -> float:
    return float(str(value).strip())


def _series_relative_error_reference_floor(spec: dict[str, Any]) -> float:
    for key in (
        "relative_error_reference_floor",
        "relative_error_min_abs_reference",
        "mean_abs_relative_reference_floor",
    ):
        if spec.get(key) in (None, ""):
            continue
        try:
            return max(0.0, _safe_float(spec.get(key)))
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def _series_quality_primary_metric(
    spec: dict[str, Any],
    *,
    quantity: str,
    series_id: str,
    reference_values: list[float],
    tolerance_rmse: Any,
) -> str:
    configured = (
        str(spec.get("quality_primary_metric") or spec.get("primary_metric") or "")
        .strip()
        .lower()
    )
    aliases = {
        "relative": "mean_abs_relative_error",
        "mare": "mean_abs_relative_error",
        "mean_relative": "mean_abs_relative_error",
        "mean_abs_relative": "mean_abs_relative_error",
        "mean_abs_relative_error": "mean_abs_relative_error",
        "rmse": "rmse",
        "all": "all_tolerances",
        "both": "all_tolerances",
        "strict": "all_tolerances",
        "all_tolerances": "all_tolerances",
    }
    if configured in aliases:
        return aliases[configured]
    if tolerance_rmse not in (None, "") and str(quantity).strip().lower() == "cp":
        values = [abs(value) for value in reference_values if math.isfinite(value)]
        if values:
            span = max(reference_values) - min(reference_values)
            near_zero_threshold = max(abs(span) * 0.02, 1.0e-6)
            label = series_id.lower()
            if "bfstmr" in label or "shifted" in label or min(values) <= near_zero_threshold:
                return "rmse"
    return "all_tolerances"


def _vector(text: str) -> list[float]:
    return [_safe_float(item) for item in str(text).split()]


def _magnitude(values: list[float]) -> float:
    return math.sqrt(sum(value * value for value in values))


def _reference_series_points(root: Path, spec: dict[str, Any]) -> list[tuple[float, float]]:
    points = spec.get("points")
    if isinstance(points, list) and points:
        parsed = []
        for item in points:
            if not isinstance(item, dict):
                continue
            x_value = item.get("x", item.get("station", item.get("time")))
            y_value = item.get("value", item.get("y", item.get("expected")))
            if x_value is None or y_value is None:
                continue
            parsed.append((_safe_float(x_value), _safe_float(y_value)))
        return sorted(parsed)
    file_path = spec.get("file_path") or spec.get("path")
    if file_path:
        path = Path(str(file_path))
        if not path.is_absolute():
            path = root / path
        if not path.is_file():
            raise ToolError(f"reference series file does not exist: {path}")
        return _parse_reference_series_file(path, spec)
    return []


def _parse_reference_series_file(path: Path, spec: dict[str, Any]) -> list[tuple[float, float]]:
    x_column = int(spec.get("x_column", 0))
    y_column = int(spec.get("y_column", spec.get("value_column", 1)))
    points: list[tuple[float, float]] = []
    for line in read_text(path).splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if (
            not stripped
            or stripped.startswith("#")
            or lowered.startswith(("variables", "zone", "title"))
            or not re.match(r"^[+-]?(?:\d|\.)", stripped)
        ):
            continue
        values = [float(item) for item in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", stripped)]
        if len(values) <= max(x_column, y_column):
            continue
        points.append((values[x_column], values[y_column]))
    return sorted(points)


def _actual_series_points(root: Path, spec: dict[str, Any], actual_spec: dict[str, Any]) -> list[tuple[float, float]]:
    kind = str(actual_spec.get("kind") or spec.get("actual_kind") or "").strip()
    quantity = str(spec.get("quantity") or "").strip().lower()
    if kind == "wall_cf_from_wall_shear" or (not kind and quantity in {"cf", "skinfr", "skin_friction"}):
        patch = str(actual_spec.get("patch") or spec.get("patch") or "walls")
        mag_u_inf = actual_spec.get("magUInf", actual_spec.get("U_inf", spec.get("magUInf", spec.get("U_inf"))))
        if mag_u_inf is None:
            normalization = spec.get("normalization") if isinstance(spec.get("normalization"), dict) else {}
            mag_u_inf = normalization.get("magUInf") or normalization.get("U_inf")
        if mag_u_inf is None:
            raise ToolError("wall Cf comparison requires actual.magUInf or normalization.magUInf")
        time_name = str(actual_spec.get("time") or spec.get("time") or "latest")
        axis = str(actual_spec.get("axis") or spec.get("independent_variable") or "x").lower()
        direction = _direction_vector(actual_spec.get("direction") or actual_spec.get("dragDir") or "(1 0 0)")
        return _wall_cf_points_from_field(root, patch=patch, mag_u_inf=_safe_float(mag_u_inf), time_name=time_name, axis=axis, direction=direction)
    if (
        kind
        in {
            "postprocess_series",
            "surface_distribution",
            "wall_cp_cf",
            "wall_cp_from_pressure",
            "wall_cp_from_wall_pressure",
            "wall_cp_from_p",
            "cp",
            "pressure_coefficient",
        }
        or (not kind and quantity in {"cp", "pressure_coefficient"})
    ):
        return _points_from_postprocess_series(root, spec, actual_spec)
    if kind in {"velocity_profile", "profile_sampling", "line_profile"} or quantity in {"velocity_profile", "profile", "u_profile"}:
        return _profile_series_points(root, spec, actual_spec)
    raise ToolError(f"unsupported actual series kind: {kind or quantity or 'unknown'}")


def _points_from_postprocess_series(root: Path, spec: dict[str, Any], actual_spec: dict[str, Any]) -> list[tuple[float, float]]:
    results_path = resolve_relative_case_file(root, "postprocess_results.json", must_exist=False)
    if not results_path.is_file():
        extracted = extract_openfoam_postprocessing_results(root)
        if extracted.status != "success":
            raise ToolError("postprocess series comparison requires postprocess_results.json or extractable results")
    if not results_path.is_file():
        raise ToolError("postprocess_results.json was not created for series comparison")
    results = json.loads(results_path.read_text(encoding="utf-8"))
    series = results.get("series") if isinstance(results.get("series"), dict) else {}
    quantity = str(spec.get("quantity") or "").strip().lower()
    keys = [
        str(actual_spec.get("series_key") or ""),
        str(spec.get("series_key") or ""),
        str(spec.get("series_id") or ""),
    ]
    normalization = spec.get("normalization") if isinstance(spec.get("normalization"), dict) else {}
    patch = str(actual_spec.get("patch") or spec.get("patch") or normalization.get("patch") or "").strip()
    kind = str(actual_spec.get("kind") or "").strip()
    if patch and kind in {
        "surface_distribution",
        "wall_cp_cf",
        "postprocess_series",
        "wall_cp_from_pressure",
        "wall_cp_from_wall_pressure",
        "wall_cp_from_p",
    }:
        keys.extend([f"surface_distribution.{patch}", f"wall_cp_cf.{patch}"])
    rows: list[dict[str, Any]] = []
    for key in keys:
        if key and isinstance(series.get(key), list) and series[key]:
            rows = [item for item in series[key] if isinstance(item, dict)]
            break
    if not rows and patch:
        for key, value in series.items():
            if (
                str(key).endswith(f".{patch}")
                and isinstance(value, list)
                and value
                and str(key).startswith(("surface_distribution", "wall_cp_cf"))
            ):
                rows = [item for item in value if isinstance(item, dict)]
                break
    if not rows:
        raise ToolError("postprocess series comparison found no matching series rows")
    rows = _filter_postprocess_series_rows(rows, actual_spec, quantity=quantity)
    x_key = str(actual_spec.get("x_key") or spec.get("independent_variable") or "x")
    value_key = str(actual_spec.get("value_key") or actual_spec.get("y_key") or spec.get("value_key") or spec.get("quantity") or "value")
    points: list[tuple[float, float]] = []
    for row in rows:
        x_value = row.get(x_key)
        y_value = row.get(value_key)
        if x_value is None or y_value is None:
            continue
        points.append((_safe_float(x_value), _safe_float(y_value)))
    if not points:
        raise ToolError("postprocess series comparison found rows but no numeric x/value pairs")
    return _collapse_duplicate_series_points(points)


def _filter_postprocess_series_rows(
    rows: list[dict[str, Any]],
    actual_spec: dict[str, Any],
    *,
    quantity: str = "",
) -> list[dict[str, Any]]:
    filtered = rows
    patch = str(actual_spec.get("patch") or "").strip()
    if patch:
        filtered = [row for row in filtered if str(row.get("patch") or patch) == patch]
    filter_spec = actual_spec.get("filter") if isinstance(actual_spec.get("filter"), dict) else {}
    exact_spec = filter_spec.get("exact") if isinstance(filter_spec.get("exact"), dict) else {}
    for key, expected in exact_spec.items():
        filtered = [row for row in filtered if str(row.get(str(key))) == str(expected)]
    nearest_spec = filter_spec.get("nearest") if isinstance(filter_spec.get("nearest"), dict) else {}
    nearest_key = str(nearest_spec.get("key") or actual_spec.get("nearest_key") or "").strip()
    kind = str(actual_spec.get("kind") or "").strip().lower()
    if not nearest_key and (
        kind in {"wall_cp_from_pressure", "wall_cp_from_wall_pressure", "wall_cp_from_p", "cp", "pressure_coefficient"}
        or quantity in {"cp", "pressure_coefficient"}
    ):
        nearest_key = "y" if any(row.get("y") is not None for row in filtered) else ""
        nearest_spec = {"key": nearest_key, "value": 0.0} if nearest_key else {}
    if nearest_key:
        target = nearest_spec.get("value", actual_spec.get("nearest_value"))
        if target is not None:
            target_value = _safe_float(target)
            candidates = [row for row in filtered if row.get(nearest_key) is not None]
            if candidates:
                nearest_value = min(
                    (_safe_float(row[nearest_key]) for row in candidates),
                    key=lambda value: abs(value - target_value),
                )
                tolerance = nearest_spec.get("tolerance", actual_spec.get("nearest_tolerance"))
                if tolerance is None:
                    filtered = [
                        row
                        for row in filtered
                        if row.get(nearest_key) is not None and _safe_float(row[nearest_key]) == nearest_value
                    ]
                else:
                    tolerance_value = abs(_safe_float(tolerance))
                    filtered = [
                        row
                        for row in filtered
                        if row.get(nearest_key) is not None
                        and abs(_safe_float(row[nearest_key]) - nearest_value) <= tolerance_value
                    ]
    return filtered


def _collapse_duplicate_series_points(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    buckets: dict[float, list[float]] = {}
    for x_value, y_value in points:
        buckets.setdefault(x_value, []).append(y_value)
    return sorted((x_value, sum(values) / len(values)) for x_value, values in buckets.items())


def _profile_series_points(root: Path, spec: dict[str, Any], actual_spec: dict[str, Any]) -> list[tuple[float, float]]:
    results_path = resolve_relative_case_file(root, "postprocess_results.json", must_exist=False)
    if not results_path.is_file():
        extracted = extract_openfoam_postprocessing_results(root)
        if extracted.status != "success":
            raise ToolError("profile comparison requires postprocess_results.json or readable sampled profile output")
    if not results_path.is_file():
        raise ToolError("postprocess_results.json was not created for profile comparison")
    results = json.loads(results_path.read_text(encoding="utf-8"))
    series = results.get("series") if isinstance(results.get("series"), dict) else {}
    keys = [
        str(actual_spec.get("series_key") or ""),
        str(spec.get("series_key") or ""),
        str(spec.get("series_id") or ""),
        "profile_sampling",
    ]
    rows: list[dict[str, Any]] = []
    for key in keys:
        if key and isinstance(series.get(key), list) and series[key]:
            rows = [item for item in series[key] if isinstance(item, dict)]
            break
    if not rows:
        for key, value in series.items():
            if str(key).startswith("profile_sampling") and isinstance(value, list) and value:
                rows = [item for item in value if isinstance(item, dict)]
                break
    if not rows:
        raise ToolError("profile comparison found no sampled profile series")
    x_key = str(actual_spec.get("x_key") or spec.get("independent_variable") or "x")
    value_key = str(actual_spec.get("value_key") or spec.get("value_key") or "")
    component = str(actual_spec.get("component") or spec.get("component") or "mag").lower()
    points: list[tuple[float, float]] = []
    for row in rows:
        x_value = row.get(x_key, row.get("x"))
        if x_value is None:
            continue
        if value_key and row.get(value_key) is not None:
            y_value = row[value_key]
        elif row.get("magU") is not None:
            y_value = row["magU"]
        elif isinstance(row.get("U"), list):
            vector = [float(item) for item in row["U"]]
            if component in {"x", "u", "ux", "0"}:
                y_value = vector[0]
            elif component in {"y", "v", "uy", "1"} and len(vector) > 1:
                y_value = vector[1]
            elif component in {"z", "w", "uz", "2"} and len(vector) > 2:
                y_value = vector[2]
            else:
                y_value = _magnitude(vector)
        elif isinstance(row.get("values"), list) and row["values"]:
            index = int(actual_spec.get("value_index", spec.get("value_index", 0)))
            values = [float(item) for item in row["values"]]
            if index >= len(values):
                continue
            y_value = values[index]
        else:
            y_value = row.get("value")
        if y_value is None:
            continue
        points.append((_safe_float(x_value), _safe_float(y_value)))
    if not points:
        raise ToolError("profile comparison found sampled rows but no numeric x/value pairs")
    return sorted(points)


def _wall_cf_points_from_field(
    root: Path,
    *,
    patch: str,
    mag_u_inf: float,
    time_name: str,
    axis: str,
    direction: list[float],
) -> list[tuple[float, float]]:
    if mag_u_inf <= 0:
        raise ToolError("magUInf must be positive for wall Cf comparison")
    time_dir = _resolve_time_dir(root, time_name)
    field_path = time_dir / "wallShearStress"
    if not field_path.is_file():
        raise ToolError(f"wallShearStress field is missing at time {time_dir.name}")
    mesh_root = root / "constant" / "polyMesh"
    points = _read_poly_points(mesh_root / "points")
    faces = _read_poly_faces(mesh_root / "faces")
    start_face, _nfaces = _poly_boundary_patch_range(mesh_root / "boundary", patch)
    vectors = _read_patch_vector_values(field_path, patch)
    if start_face + len(vectors) > len(faces):
        raise ToolError("wallShearStress patch size exceeds mesh faces")
    axis_index = {"x": 0, "y": 1, "z": 2}.get(axis, 0)
    result: list[tuple[float, float]] = []
    for index, vector in enumerate(vectors):
        face_points = faces[start_face + index]
        if not face_points:
            continue
        coordinate = sum(points[item][axis_index] for item in face_points) / len(face_points)
        shear_component = abs(sum(vector[i] * direction[i] for i in range(min(3, len(vector), len(direction)))))
        cf = 2.0 * shear_component / (mag_u_inf * mag_u_inf)
        result.append((coordinate, cf))
    return sorted(result)


def _resolve_time_dir(root: Path, time_name: str) -> Path:
    if time_name and time_name != "latest":
        candidate = root / time_name
        if candidate.is_dir():
            return candidate
        raise ToolError(f"time directory does not exist: {time_name}")
    numeric_dirs = []
    for item in root.iterdir():
        if not item.is_dir():
            continue
        try:
            numeric_dirs.append((float(item.name), item))
        except ValueError:
            continue
    if not numeric_dirs:
        raise ToolError("no numeric time directories found")
    return max(numeric_dirs, key=lambda item: item[0])[1]


def _read_poly_points(path: Path) -> list[list[float]]:
    text = read_text(path)
    body = _foam_list_body(text)
    return [
        [_safe_float(match.group(1)), _safe_float(match.group(2)), _safe_float(match.group(3))]
        for match in re.finditer(r"\(([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\)", body)
    ]


def _read_poly_faces(path: Path) -> list[list[int]]:
    body = _foam_list_body(read_text(path))
    faces: list[list[int]] = []
    for line in body.splitlines():
        match = re.match(r"\s*\d+\(([^)]*)\)", line.strip())
        if not match:
            continue
        faces.append([int(item) for item in match.group(1).split()])
    return faces


def _read_poly_owner(path: Path) -> list[int]:
    body = _foam_list_body(read_text(path))
    return [int(item) for item in re.findall(r"\b\d+\b", body)]


def _foam_list_body(text: str) -> str:
    match = re.search(r"\n\s*\d+\s*\n\s*\(", text)
    if not match:
        raise ToolError("OpenFOAM list header not found")
    start = match.end()
    end = text.find("\n)", start)
    if end < 0:
        raise ToolError("OpenFOAM list terminator not found")
    return text[start:end]


def _poly_boundary_patch_range(path: Path, patch: str) -> tuple[int, int]:
    text = read_text(path)
    block = _named_dictionary_block(text, patch)
    start = re.search(r"\bstartFace\s+(\d+)\s*;", block)
    count = re.search(r"\bnFaces\s+(\d+)\s*;", block)
    if not start or not count:
        raise ToolError(f"boundary patch {patch} is missing startFace/nFaces")
    return int(start.group(1)), int(count.group(1))


def _read_patch_vector_values(path: Path, patch: str) -> list[list[float]]:
    text = read_text(path)
    if "format      binary;" in text or "format binary;" in text:
        return _read_binary_patch_vector_values(path, patch)
    block = _named_dictionary_block(text, patch)
    header = re.search(r"value\s+nonuniform\s+List<vector>\s*(\d+)\s*\(", block, re.S)
    if not header:
        raise ToolError(f"patch {patch} has no nonuniform vector value in {path.name}")
    expected = int(header.group(1))
    start = text.find(header.group(0), text.find(patch)) + len(header.group(0))
    body = _field_list_body_from(text, start, label=f"patch {patch} vector value")
    values = [
        [_safe_float(match.group(1)), _safe_float(match.group(2)), _safe_float(match.group(3))]
        for match in re.finditer(r"\(([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\)", body)
    ]
    if len(values) == expected:
        return values
    raise ToolError(f"patch {patch} vector value length mismatch: expected {expected}, found {len(values)}")


def _read_binary_patch_vector_values(path: Path, patch: str) -> list[list[float]]:
    data = path.read_bytes()
    patch_marker = re.escape(patch).encode("ascii")
    patch_match = re.search(rb"\b" + patch_marker + rb"\b", data)
    if not patch_match:
        raise ToolError(f"boundary patch {patch} not found in {path.name}")
    header_re = rb"value\s+nonuniform\s+List<vector>\s*(\d+)\s*\("
    header_match = re.search(header_re, data[patch_match.end() :], re.S)
    if not header_match:
        raise ToolError(f"patch {patch} has no binary nonuniform vector value in {path.name}")
    expected = int(header_match.group(1))
    start = patch_match.end() + header_match.end()
    # OpenFOAM writes binary List<vector> immediately after the ASCII opening
    # parenthesis, commonly separated by one newline. Skip only ASCII whitespace.
    while start < len(data) and data[start] in b" \t\r\n":
        start += 1
    byte_count = expected * 3 * 8
    payload = data[start : start + byte_count]
    if len(payload) != byte_count:
        raise ToolError(f"patch {patch} binary vector value is truncated: expected {byte_count} bytes")
    endian = ">" if b'arch        "MSB;' in data or b'arch "MSB;' in data else "<"
    values = struct.unpack(f"{endian}{expected * 3}d", payload)
    return [[values[index], values[index + 1], values[index + 2]] for index in range(0, len(values), 3)]


def _read_internal_vector_values(path: Path) -> list[list[float]]:
    text = read_text(path)
    header = re.search(r"\binternalField\s+nonuniform\s+List<vector>\s*(\d+)\s*\(", text, re.S)
    if not header:
        raise ToolError(f"{path.name} internalField is not a nonuniform vector list")
    start = header.end()
    body = _field_list_body_from(text, start, label=f"{path.name} internalField")
    values = [
        [_safe_float(match.group(1)), _safe_float(match.group(2)), _safe_float(match.group(3))]
        for match in re.finditer(
            r"\(([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\)",
            body,
        )
    ]
    expected = int(header.group(1))
    if len(values) != expected:
        raise ToolError(f"{path.name} internalField length mismatch: expected {expected}, found {len(values)}")
    return values


def _read_internal_scalar_values(path: Path) -> list[float]:
    text = read_text(path)
    header = re.search(r"\binternalField\s+nonuniform\s+List<scalar>\s*(\d+)\s*\(", text, re.S)
    if not header:
        raise ToolError(f"{path.name} internalField is not a nonuniform scalar list")
    start = header.end()
    body = _field_list_body_from(text, start, label=f"{path.name} internalField")
    values = [_safe_float(item) for item in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", body)]
    expected = int(header.group(1))
    if len(values) != expected:
        raise ToolError(f"{path.name} internalField length mismatch: expected {expected}, found {len(values)}")
    return values


def _extract_wall_surface_distributions(root: Path) -> dict[str, Any]:
    try:
        time_dir = _resolve_time_dir(root, "latest")
    except ToolError:
        return {"series": {}, "scalar_metrics": {}}
    p_path = time_dir / "p"
    wall_shear_path = time_dir / "wallShearStress"
    mesh_root = root / "constant" / "polyMesh"
    required_paths = [
        p_path,
        wall_shear_path,
        mesh_root / "boundary",
        mesh_root / "faces",
        mesh_root / "owner",
        mesh_root / "points",
    ]
    if not all(path.is_file() for path in required_paths):
        return {"series": {}, "scalar_metrics": {}}
    wall_patches = _wall_patches(root)
    if not wall_patches:
        return {"series": {}, "scalar_metrics": {}}
    try:
        p_values = _read_internal_scalar_values(p_path)
        owner = _read_poly_owner(mesh_root / "owner")
    except ToolError:
        return {"series": {}, "scalar_metrics": {}}

    rows_by_patch: dict[str, list[dict[str, Any]]] = {}
    metrics: dict[str, float] = {}
    any_finite_nonzero = False
    for patch in wall_patches:
        try:
            rows = _wall_surface_distribution_rows(
                root,
                patch=patch,
                p_values=p_values,
                owner=owner,
                wall_shear_path=wall_shear_path,
                p_path=p_path,
                time_value=_safe_float(time_dir.name),
            )
        except (ToolError, ValueError):
            continue
        if not rows:
            continue
        rows_by_patch[patch] = rows
        cf_values = [float(row["Cf"]) for row in rows if math.isfinite(float(row["Cf"]))]
        cp_values = [float(row["Cp"]) for row in rows if math.isfinite(float(row["Cp"]))]
        if cf_values:
            metrics[f"wall_cp_cf.{patch}.Cf.min"] = min(cf_values)
            metrics[f"wall_cp_cf.{patch}.Cf.max"] = max(cf_values)
            metrics[f"wall_cp_cf.{patch}.Cf.max_abs"] = max(abs(value) for value in cf_values)
        if cp_values:
            metrics[f"wall_cp_cf.{patch}.Cp.min"] = min(cp_values)
            metrics[f"wall_cp_cf.{patch}.Cp.max"] = max(cp_values)
            metrics[f"wall_cp_cf.{patch}.Cp.max_abs"] = max(abs(value) for value in cp_values)
        finite_nonzero = any(abs(value) > 0.0 for value in [*cf_values, *cp_values])
        any_finite_nonzero = any_finite_nonzero or finite_nonzero
        metrics[f"surface_distribution.{patch}.point_count"] = float(len(rows))
        metrics[f"surface_distribution.{patch}.finite_nonzero"] = 1.0 if finite_nonzero else 0.0

    if not rows_by_patch:
        return {"series": {}, "scalar_metrics": {}}
    all_rows = [row for rows in rows_by_patch.values() for row in rows]
    series: dict[str, list[dict[str, Any]]] = {
        "surface_distribution": all_rows,
        "wall_cp_cf": all_rows,
    }
    for patch, rows in rows_by_patch.items():
        series[f"surface_distribution.{patch}"] = rows
        series[f"wall_cp_cf.{patch}"] = rows
    metrics["finite_nonzero"] = 1.0 if any_finite_nonzero else 0.0
    return {"series": series, "scalar_metrics": metrics}


def _wall_surface_distribution_rows(
    root: Path,
    *,
    patch: str,
    p_values: list[float],
    owner: list[int],
    wall_shear_path: Path,
    p_path: Path,
    time_value: float,
) -> list[dict[str, Any]]:
    mesh_root = root / "constant" / "polyMesh"
    points = _read_poly_points(mesh_root / "points")
    faces = _read_poly_faces(mesh_root / "faces")
    start_face, n_faces = _poly_boundary_patch_range(mesh_root / "boundary", patch)
    if start_face + n_faces > len(faces) or start_face + n_faces > len(owner):
        raise ToolError(f"boundary patch {patch} exceeds mesh face/owner lists")
    shear_values = _read_patch_vector_values(wall_shear_path, patch)
    if len(shear_values) != n_faces:
        raise ToolError(f"wallShearStress patch {patch} length mismatch")
    p_patch_values = _patch_pressure_values(
        p_path,
        patch,
        n_faces,
        p_values=p_values,
        owner=owner[start_face : start_face + n_faces],
    )
    rows: list[dict[str, Any]] = []
    pressure_scale = 2.0 / _surface_distribution_pressure_denominator(p_path)
    for local_index in range(n_faces):
        face = faces[start_face + local_index]
        if not face:
            continue
        center = [sum(points[index][axis] for index in face) / len(face) for axis in range(3)]
        shear = shear_values[local_index]
        cf = 2.0 * shear[0]
        cp = pressure_scale * p_patch_values[local_index]
        rows.append(
            {
                "time": time_value,
                "patch": patch,
                "face_index": local_index,
                "x": center[0],
                "y": center[1],
                "z": center[2],
                "Cp": cp,
                "Cf": cf,
                "Cf_abs": abs(cf),
                "wallShearStress": shear,
            }
        )
    return rows


def _patch_pressure_values(
    path: Path,
    patch: str,
    count: int,
    *,
    p_values: list[float],
    owner: list[int],
) -> list[float]:
    block = _named_dictionary_block(read_text(path), patch)
    if re.search(r"\bvalue\b", block):
        try:
            values, _diagnostic = _read_patch_scalar_values_or_uniform(path, patch, count)
            if len(values) == count:
                return values
        except ToolError:
            pass
    result: list[float] = []
    for cell_index in owner:
        if cell_index < 0 or cell_index >= len(p_values):
            raise ToolError(f"owner cell index {cell_index} is outside pressure internalField")
        result.append(p_values[cell_index])
    return result


def _surface_distribution_pressure_denominator(path: Path) -> float:
    text = read_text(path)
    dimensions = re.search(r"\bdimensions\s+\[([^\]]+)\]\s*;", text)
    if dimensions:
        tokens = [int(float(item)) for item in dimensions.group(1).split()]
        if len(tokens) >= 3 and tokens[:3] == [1, -1, -2]:
            return 1.0
    return 1.0


def _patch_face_centers(root: Path, patch: str) -> list[list[float]]:
    mesh_root = root / "constant" / "polyMesh"
    points = _read_poly_points(mesh_root / "points")
    faces = _read_poly_faces(mesh_root / "faces")
    start_face, n_faces = _poly_boundary_patch_range(mesh_root / "boundary", patch)
    if start_face + n_faces > len(faces):
        raise ToolError(f"boundary patch {patch} exceeds mesh face list")
    centers: list[list[float]] = []
    for face in faces[start_face : start_face + n_faces]:
        if not face:
            continue
        centers.append([sum(points[index][axis] for index in face) / len(face) for axis in range(3)])
    return centers


def _detect_profile_axis(points: list[list[float]], *, streamwise_axis: int) -> int:
    ranges = []
    for axis in range(3):
        values = [point[axis] for point in points]
        ranges.append(max(values) - min(values))
    candidates = [(ranges[axis], axis) for axis in range(3) if axis != streamwise_axis]
    best_range, best_axis = max(candidates, key=lambda item: item[0])
    return best_axis if best_range > 0.0 else 2


def _sample_plane_indices(
    cell_centres: list[list[float]],
    *,
    sample_x: float,
    sample_band_width: float,
    minimum_count: int,
) -> list[int]:
    distances = [abs(point[0] - sample_x) for point in cell_centres]
    if not distances:
        return []
    min_distance = min(distances)
    band = max(sample_band_width, min_distance + 1e-12)
    indices = [index for index, distance in enumerate(distances) if distance <= band]
    if len(indices) < minimum_count:
        take = min(len(cell_centres), max(minimum_count, 4))
        indices = [index for index, _distance in sorted(enumerate(distances), key=lambda item: item[1])[:take]]
    return indices


def _sample_vector_component_to_patch(
    cell_centres: list[list[float]],
    values: list[list[float]],
    *,
    sample_indices: list[int],
    target_points: list[list[float]],
    profile_axis: int,
    component: int,
) -> list[float]:
    profile = [(cell_centres[index][profile_axis], values[index][component]) for index in sample_indices]
    return [_interpolate_profile(profile, target[profile_axis]) for target in target_points]


def _sample_scalar_to_patch(
    cell_centres: list[list[float]],
    values: list[float],
    *,
    sample_indices: list[int],
    target_points: list[list[float]],
    profile_axis: int,
) -> list[float]:
    profile = [(cell_centres[index][profile_axis], values[index]) for index in sample_indices]
    return [_interpolate_profile(profile, target[profile_axis]) for target in target_points]


def _interpolate_profile(profile: list[tuple[float, float]], coordinate: float) -> float:
    collapsed = _collapsed_profile(profile)
    if not collapsed:
        raise ToolError("sample profile is empty")
    if coordinate <= collapsed[0][0]:
        return collapsed[0][1]
    if coordinate >= collapsed[-1][0]:
        return collapsed[-1][1]
    for index in range(1, len(collapsed)):
        x0, y0 = collapsed[index - 1]
        x1, y1 = collapsed[index]
        if coordinate <= x1:
            if abs(x1 - x0) <= 1e-30:
                return y1
            weight = (coordinate - x0) / (x1 - x0)
            return y0 + weight * (y1 - y0)
    return collapsed[-1][1]


def _collapsed_profile(profile: list[tuple[float, float]]) -> list[tuple[float, float]]:
    grouped: dict[float, list[float]] = {}
    for coordinate, value in profile:
        key = round(coordinate, 12)
        grouped.setdefault(key, []).append(value)
    return sorted((key, sum(values) / len(values)) for key, values in grouped.items())


def _read_patch_vector_values_or_uniform(
    path: Path,
    patch: str,
    count: int,
) -> tuple[list[list[float]], dict[str, str] | None]:
    try:
        values = _read_patch_vector_values(path, patch)
        if len(values) == count:
            return values, None
    except ToolError:
        pass
    block = _named_dictionary_block(read_text(path), patch)
    match = re.search(
        r"value\s+uniform\s+\(([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\)\s*;",
        block,
    )
    if match:
        vector = [_safe_float(match.group(1)), _safe_float(match.group(2)), _safe_float(match.group(3))]
        return [vector[:] for _ in range(count)], None
    return (
        [[0.0, 0.0, 0.0] for _ in range(count)],
        {"type": "missing_old_patch_value", "message": f"using sampled U profile without old inlet mixing for {path.name}"},
    )


def _read_patch_scalar_values_or_uniform(
    path: Path,
    patch: str,
    count: int,
) -> tuple[list[float], dict[str, str] | None]:
    block = _named_dictionary_block(read_text(path), patch)
    header = re.search(r"value\s+nonuniform\s+List<scalar>\s*(\d+)\s*\(", block, re.S)
    if header:
        start = block.find(header.group(0)) + len(header.group(0))
        body = _field_list_body_from(block, start, label=f"patch {patch} scalar value in {path.name}")
        values = [_safe_float(item) for item in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", body)]
        if len(values) == count:
            return values, None
    match = re.search(r"value\s+uniform\s+([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s*;", block)
    if match:
        return [_safe_float(match.group(1)) for _ in range(count)], None
    return (
        [0.0 for _ in range(count)],
        {"type": "missing_old_patch_value", "message": f"using sampled scalar profile without old inlet mixing for {path.name}"},
    )


def _field_list_body_from(text: str, start: int, *, label: str) -> str:
    match = re.search(r"(?m)^\s*\)\s*;?", text[start:])
    if not match:
        raise ToolError(f"{label} list is not closed")
    return text[start : start + match.start()]


def _field_patch_targets(root: Path, time_name: str, field: str, *, write_zero_fields: bool) -> list[Path]:
    targets = [root / time_name / field]
    zero = root / "0" / field
    if write_zero_fields and zero.is_file() and zero not in targets:
        targets.append(zero)
    return targets


def _replace_boundary_field_patch(text: str, patch: str, patch_body: str) -> str:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        raise ToolError("boundaryField block not found")
    patch_block = find_named_block(boundary.body, patch)
    replacement = f"\n    {patch}\n    {{\n{patch_body.rstrip()}\n    }}\n"
    if patch_block:
        body = boundary.body[: patch_block.start] + replacement + boundary.body[patch_block.end :]
    else:
        body = boundary.body.rstrip() + replacement + "\n"
    return replace_named_block_body(text, "boundaryField", body)


def _format_vector_patch_body(values: list[list[float]]) -> str:
    lines = [
        "        type fixedValue;",
        "        value nonuniform List<vector>",
        f"        {len(values)}",
        "        (",
    ]
    lines.extend(f"        ({_foam_number(item[0])} {_foam_number(item[1])} {_foam_number(item[2])})" for item in values)
    lines.extend(["        )", "        ;", ""])
    return "\n".join(lines)


def _format_scalar_patch_body(values: list[float]) -> str:
    lines = [
        "        type fixedValue;",
        "        value nonuniform List<scalar>",
        f"        {len(values)}",
        "        (",
    ]
    lines.extend(f"        {_foam_number(item)}" for item in values)
    lines.extend(["        )", "        ;", ""])
    return "\n".join(lines)


def _foam_number(value: float) -> str:
    if abs(value) < 1e-300:
        value = 0.0
    return f"{value:.12g}"


def _number_range(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"min": None, "max": None}
    return {"min": min(values), "max": max(values)}


def _named_dictionary_block(text: str, name: str) -> str:
    match = re.search(r"(?m)^\s*" + re.escape(name) + r"\s*\{", text)
    if not match:
        raise ToolError(f"dictionary block not found: {name}")
    depth = 0
    start = match.end()
    for index in range(match.end() - 1, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start:index]
    raise ToolError(f"dictionary block is not closed: {name}")


def _direction_vector(value: Any) -> list[float]:
    if isinstance(value, list):
        vector = [_safe_float(item) for item in value[:3]]
    else:
        vector = [float(item) for item in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", str(value))]
    if len(vector) < 3:
        vector = [*vector, *([0.0] * (3 - len(vector)))]
    magnitude = _magnitude(vector)
    if magnitude <= 0:
        raise ToolError("direction vector must be non-zero")
    return [item / magnitude for item in vector[:3]]


def _pair_series_by_interpolation(
    actual: list[tuple[float, float]],
    reference: list[tuple[float, float]],
) -> list[tuple[float, float, float]]:
    actual_sorted = sorted(actual)
    reference_sorted = sorted(reference)
    rx = [point[0] for point in reference_sorted]
    ry = [point[1] for point in reference_sorted]
    paired: list[tuple[float, float, float]] = []
    for x_value, actual_value in actual_sorted:
        expected = _interpolate_series(x_value, rx, ry)
        if expected is None:
            continue
        paired.append((x_value, actual_value, expected))
    return paired


def _interpolate_series(x_value: float, xs: list[float], ys: list[float]) -> float | None:
    if not xs or x_value < xs[0] or x_value > xs[-1]:
        return None
    if x_value == xs[0]:
        return ys[0]
    for index in range(1, len(xs)):
        if x_value <= xs[index]:
            x0, x1 = xs[index - 1], xs[index]
            y0, y1 = ys[index - 1], ys[index]
            if x1 == x0:
                return y0
            return y0 + (y1 - y0) * (x_value - x0) / (x1 - x0)
    return ys[-1]


def _series_bias_summary(mean_signed_relative_error: float | None) -> dict[str, Any]:
    if mean_signed_relative_error is None:
        return {"direction": "unknown", "mean_signed_relative_error_percent": None}
    percent = mean_signed_relative_error * 100.0
    if percent > 2.0:
        direction = "computed_high"
        label = "computed curve is higher than reference on average"
    elif percent < -2.0:
        direction = "computed_low"
        label = "computed curve is lower than reference on average"
    else:
        direction = "near_unbiased"
        label = "computed curve has no strong signed bias"
    return {
        "direction": direction,
        "label": label,
        "mean_signed_relative_error_percent": percent,
    }


def _series_shape_summary(
    actual: list[tuple[float, float]],
    reference: list[tuple[float, float]],
) -> dict[str, Any]:
    actual_variation = _relative_series_variation(actual)
    reference_variation = _relative_series_variation(reference)
    actual_tail = _tail_series(actual)
    reference_tail = _tail_series(reference)
    actual_tail_variation = _relative_series_variation(actual_tail)
    reference_tail_variation = _relative_series_variation(reference_tail)
    actual_trend = _series_end_trend(actual)
    reference_trend = _series_end_trend(reference)
    constant_like = actual_variation is not None and actual_variation < 0.02
    downstream_constant_like = (
        actual_tail_variation is not None
        and actual_tail_variation < 0.02
        and (reference_tail_variation is None or reference_tail_variation >= 0.02)
    )
    trend_mismatch = actual_trend != "flat" and reference_trend != "flat" and actual_trend != reference_trend
    if constant_like:
        label = "computed curve is nearly constant over the compared range"
    elif downstream_constant_like:
        label = "computed curve becomes nearly constant downstream while the reference still varies"
    elif trend_mismatch:
        label = "computed curve trend differs from the reference trend"
    else:
        label = "computed curve has a comparable qualitative shape"
    return {
        "label": label,
        "actual_variation_ratio": actual_variation,
        "reference_variation_ratio": reference_variation,
        "actual_downstream_variation_ratio": actual_tail_variation,
        "reference_downstream_variation_ratio": reference_tail_variation,
        "actual_trend": actual_trend,
        "reference_trend": reference_trend,
        "constant_like_actual": constant_like,
        "downstream_constant_like_actual": downstream_constant_like,
        "trend_mismatch": trend_mismatch,
    }


def _relative_series_variation(points: list[tuple[float, float]]) -> float | None:
    if len(points) < 2:
        return None
    values = [point[1] for point in points]
    scale = max(max(abs(value) for value in values), 1e-30)
    return (max(values) - min(values)) / scale


def _tail_series(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(points) < 4:
        return points
    ordered = sorted(points)
    x0, x1 = ordered[0][0], ordered[-1][0]
    cutoff = x0 + 0.5 * (x1 - x0)
    tail = [point for point in ordered if point[0] >= cutoff]
    return tail or ordered[len(ordered) // 2 :]


def _series_end_trend(points: list[tuple[float, float]]) -> str:
    if len(points) < 2:
        return "unknown"
    ordered = sorted(points)
    start = ordered[0][1]
    end = ordered[-1][1]
    scale = max(abs(start), abs(end), 1e-30)
    change = (end - start) / scale
    if change > 0.02:
        return "increasing"
    if change < -0.02:
        return "decreasing"
    return "flat"


def _physical_feedback_from_comparison(
    comparisons: list[dict[str, Any]],
    series_comparisons: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    feedback: list[dict[str, Any]] = []
    for item in comparisons:
        if item.get("status") != "fail":
            continue
        feedback.append(
            {
                "type": "postprocess_physical_mismatch",
                "metric": item.get("metric"),
                "message": "Scalar postprocessing metric differs from the supplied reference beyond tolerance.",
                "actual": item.get("actual"),
                "expected": item.get("expected"),
                "abs_error": item.get("abs_error"),
                "rel_error": item.get("rel_error"),
                "repair_focus": ["normalization constants", "boundary conditions", "model selection", "physical setup assumptions"],
            }
        )
    for item in series_comparisons:
        if item.get("status") == "missing":
            feedback.append(_missing_series_physical_feedback(item))
            continue
        if item.get("status") != "fail":
            continue
        quantity = str(item.get("quantity") or item.get("series_id") or "")
        actual_range = item.get("actual_range") if isinstance(item.get("actual_range"), list) else []
        shape = item.get("shape") if isinstance(item.get("shape"), dict) else {}
        bias = item.get("bias") if isinstance(item.get("bias"), dict) else {}
        constant_like = bool(shape.get("constant_like_actual") or shape.get("downstream_constant_like_actual")) or _range_is_nearly_constant(actual_range)
        mean_signed = item.get("mean_signed_relative_error")
        focus = [
            "normalization constants",
            "reference Reynolds/Mach condition",
            "boundary conditions",
            "RANS model and wall treatment",
        ]
        if item.get("quality_primary_metric") == "rmse" and item.get("pass_relative") is False:
            focus.insert(
                0,
                "relative Cp error is sensitive to small reference values; prioritize RMSE and "
                "curve shape before physical setup repair",
            )
        if constant_like:
            focus.insert(0, "wall shear or sampled quantity is nearly constant; inspect wall patch selection and near-wall boundary conditions")
        elif isinstance(mean_signed, (int, float)) and abs(mean_signed) > 0.02:
            focus.insert(0, "systematic high/low bias; inspect freestream normalization, viscosity/Reynolds number, and farfield constraints")
        intuitive_message = _series_feedback_message(quantity, bias, shape, item)
        feedback.append(
            {
                "type": "postprocess_series_physical_mismatch",
                "series_id": item.get("series_id"),
                "quantity": quantity,
                "message": intuitive_message,
                "bias_direction": bias.get("direction"),
                "bias_percent": bias.get("mean_signed_relative_error_percent"),
                "shape_label": shape.get("label"),
                "rmse": item.get("rmse"),
                "mean_abs_relative_error": item.get("mean_abs_relative_error"),
                "mean_signed_relative_error": mean_signed,
                "quality_primary_metric": item.get("quality_primary_metric"),
                "pass_rmse": item.get("pass_rmse"),
                "pass_relative": item.get("pass_relative"),
                "relative_error_reference_floor": item.get("relative_error_reference_floor"),
                "relative_error_excluded_points": item.get("relative_error_excluded_points"),
                "x_range": item.get("x_range"),
                "actual_range": actual_range,
                "reference_range": item.get("reference_range"),
                "actual_kind": item.get("actual_kind"),
                "actual_patch": item.get("actual_patch"),
                "normalization": item.get("normalization"),
                "available_wall_patches": item.get("available_wall_patches"),
                "constant_like_actual": constant_like,
                "downstream_constant_like_actual": shape.get("downstream_constant_like_actual"),
                "actual_variation_ratio": shape.get("actual_variation_ratio"),
                "reference_variation_ratio": shape.get("reference_variation_ratio"),
                "actual_downstream_variation_ratio": shape.get("actual_downstream_variation_ratio"),
                "reference_downstream_variation_ratio": shape.get("reference_downstream_variation_ratio"),
                "repair_focus": focus,
            }
        )
    return feedback


def _missing_series_physical_feedback(item: dict[str, Any]) -> dict[str, Any]:
    failure_class = str(item.get("postprocess_failure_class") or "postprocess_series_unavailable")
    reason = str(item.get("reason") or "target result curve is unavailable")
    patch = item.get("actual_patch")
    focus = list(item.get("repair_focus") or [])
    if not focus:
        focus = ["postprocess target extraction", "reference-to-result mapping", "functionObject output availability"]
    message = f"Postprocess series {item.get('series_id') or item.get('quantity') or 'series'} is unavailable: {reason}."
    if failure_class == "postprocess_patch_not_found":
        message = (
            f"Postprocess requested patch {patch!r}, but that patch is not present in the mesh or output field. "
            "Map the physical role to an existing mesh wall patch in postprocess references/functionObjects."
        )
    return {
        "type": "postprocess_series_unavailable",
        "failure_class": failure_class,
        "series_id": item.get("series_id"),
        "quantity": item.get("quantity"),
        "message": message,
        "reason": reason,
        "actual_kind": item.get("actual_kind"),
        "actual_patch": patch,
        "requested_patch_exists": item.get("requested_patch_exists"),
        "available_wall_patches": item.get("available_wall_patches"),
        "mesh_patch_names": item.get("mesh_patch_names"),
        "patch_candidates": item.get("patch_candidates"),
        "actual_x_range": item.get("actual_x_range"),
        "reference_x_range": item.get("reference_x_range"),
        "recommended_action": item.get("recommended_action"),
        "repair_scope": item.get("repair_scope"),
        "repair_focus": focus,
    }


def _series_feedback_message(
    quantity: str,
    bias: dict[str, Any],
    shape: dict[str, Any],
    item: dict[str, Any],
) -> str:
    name = quantity or str(item.get("series_id") or "series")
    bias_direction = str(bias.get("direction") or "unknown")
    bias_percent = bias.get("mean_signed_relative_error_percent")
    if isinstance(bias_percent, (int, float)):
        bias_text = {
            "computed_high": f"computed {name} is higher than the reference by {abs(bias_percent):.1f}% on average",
            "computed_low": f"computed {name} is lower than the reference by {abs(bias_percent):.1f}% on average",
            "near_unbiased": f"computed {name} has little signed bias versus the reference",
        }.get(bias_direction, f"computed {name} signed bias is {bias_percent:.1f}%")
    else:
        bias_text = f"computed {name} differs from the reference"
    if shape.get("constant_like_actual"):
        shape_text = "the computed curve is nearly constant over the compared range"
    elif shape.get("downstream_constant_like_actual"):
        shape_text = "the computed curve becomes nearly constant downstream"
    elif shape.get("trend_mismatch"):
        shape_text = "the computed curve trend differs from the reference trend"
    else:
        shape_text = str(shape.get("label") or "the qualitative shape should be inspected")
    rel = item.get("mean_abs_relative_error")
    rel_text = f"; mean absolute relative error is {float(rel) * 100:.1f}%" if isinstance(rel, (int, float)) else ""
    return f"{bias_text}; {shape_text}{rel_text}."


def _series_postprocess_context(
    root: Path,
    spec: dict[str, Any],
    actual_spec: dict[str, Any],
    *,
    reason: str,
) -> dict[str, Any]:
    patch = str(actual_spec.get("patch") or spec.get("patch") or "").strip()
    normalization = spec.get("normalization") if isinstance(spec.get("normalization"), dict) else {}
    if isinstance(actual_spec.get("normalization"), dict):
        normalization = {**normalization, **actual_spec["normalization"]}
    mesh_patches = _mesh_patch_inventory(root)
    patch_names = [str(item["name"]) for item in mesh_patches]
    wall_patches = [str(item["name"]) for item in mesh_patches if str(item.get("type") or "") == "wall"]
    context: dict[str, Any] = {
        "actual_kind": actual_spec.get("kind") or spec.get("actual_kind"),
        "actual_patch": patch or None,
        "normalization": normalization or None,
        "mesh_patch_names": patch_names,
        "available_wall_patches": wall_patches,
    }
    if patch:
        context["requested_patch_exists"] = patch in patch_names
    reason_lower = reason.lower()
    if patch and patch not in patch_names and ("dictionary block not found" in reason_lower or "patch" in reason_lower):
        context.update(
            {
                "postprocess_failure_class": "postprocess_patch_not_found",
                "patch_candidates": _rank_patch_candidates(patch, mesh_patches),
                "recommended_action": (
                    "Repair the postprocess reference/request to use an existing mesh patch name. "
                    "For role names such as plate_wall, choose the matching wall patch from constant/polyMesh/boundary; "
                    "do not rename mesh patches or change solver boundary conditions for this postprocess-only mismatch."
                ),
                "repair_scope": "postprocess_reference_or_function_object",
                "repair_focus": [
                    "map physical patch role to actual mesh patch name",
                    "inspect constant/polyMesh/boundary and wallShearStress boundaryField patch names",
                    "update postprocess reference actual.patch/normalization.patch or functionObject patches",
                ],
            }
        )
    elif "reference series has no numeric points" in reason_lower:
        context.update(
            {
                "postprocess_failure_class": "postprocess_reference_series_empty",
                "recommended_action": (
                    "Repair or regenerate the postprocess reference specification so it contains numeric reference "
                    "points or a readable reference file. Solver controls, boundary conditions, and turbulence model "
                    "changes cannot create missing reference points."
                ),
                "repair_scope": "postprocess_reference_spec",
                "repair_focus": [
                    "populate postprocess_reference_spec.series.points or file_path",
                    "verify the requested reference curve was extracted from the source text or official data",
                    "avoid solver/controlDict edits for reference-only missing data",
                ],
            }
        )
    elif "actual postprocess series has no numeric points" in reason_lower:
        context.update(
            {
                "postprocess_failure_class": "postprocess_actual_series_empty",
                "recommended_action": (
                    "Inspect postprocess functionObject output and extraction settings. Ensure the required field "
                    "was written and the extractor reads the correct time, patch, and series kind."
                ),
                "repair_scope": "postprocess_function_object_or_extractor",
                "repair_focus": [
                    "inspect postProcessing output files",
                    "verify functionObject execute/write controls",
                    "verify extractor time, patch, and series kind",
                ],
            }
        )
    elif "x-ranges do not overlap" in reason_lower:
        context.update(
            {
                "postprocess_failure_class": "postprocess_series_x_range_mismatch",
                "recommended_action": (
                    "Repair the postprocess independent-variable normalization or sampling range so actual and "
                    "reference x coordinates overlap before changing physical setup."
                ),
                "repair_scope": "postprocess_coordinate_mapping",
                "repair_focus": [
                    "inspect x/L or x coordinate normalization",
                    "compare actual_x_range and reference_x_range",
                    "adjust postprocess coordinate mapping or reference station units",
                ],
            }
        )
    elif patch and patch in patch_names:
        context.update(
            {
                "postprocess_failure_class": "postprocess_quantity_or_normalization_mismatch",
                "repair_scope": "postprocess_extraction_or_physical_quality",
            }
        )
    return {key: value for key, value in context.items() if value not in (None, "", [], {})}


def _mesh_patch_inventory(root: Path) -> list[dict[str, str]]:
    boundary = find_mesh_boundary_file(root)
    if not boundary:
        return []
    try:
        patches = parse_boundary_file(read_text(boundary))
    except ToolError:
        return []
    result: list[dict[str, str]] = []
    for item in patches:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        result.append({"name": name, "type": str(item.get("type") or "").strip()})
    return result


def _rank_patch_candidates(requested_patch: str, mesh_patches: list[dict[str, str]]) -> list[dict[str, Any]]:
    requested = requested_patch.lower()
    candidates: list[dict[str, Any]] = []
    for item in mesh_patches:
        name = str(item.get("name") or "")
        mesh_type = str(item.get("type") or "")
        score = 0
        if mesh_type == "wall":
            score += 3
        lowered = name.lower()
        if lowered == requested:
            score += 10
        if lowered in requested or requested in lowered:
            score += 2
        if "wall" in requested and mesh_type == "wall":
            score += 2
        if any(token and token in lowered for token in re.split(r"[_\W]+", requested)):
            score += 1
        if score > 0:
            candidates.append({"patch": name, "type": mesh_type, "score": score})
    candidates.sort(key=lambda item: (-int(item["score"]), str(item["patch"])))
    return candidates[:5]


def _range_is_nearly_constant(value_range: list[Any]) -> bool:
    if len(value_range) != 2:
        return False
    low = _safe_float(value_range[0])
    high = _safe_float(value_range[1])
    scale = max(abs(low), abs(high), 1e-30)
    return abs(high - low) / scale < 0.02


def _comparison_markdown_report(payload: dict[str, Any]) -> str:
    summary = payload.get("summary", {})
    rows = []
    for item in payload.get("comparisons", []):
        if not isinstance(item, dict):
            continue
        rows.append(
            [
                str(item.get("metric", "")),
                str(item.get("status", "")),
                _format_metric_value(item.get("actual")),
                _format_metric_value(item.get("expected")),
                _format_metric_value(item.get("abs_error")),
                _format_metric_value(item.get("rel_error")),
            ]
        )
    series_rows = []
    for item in payload.get("series_comparisons", []):
        if not isinstance(item, dict):
            continue
        series_rows.append(
            [
                str(item.get("series_id", "")),
                str(item.get("quantity", "")),
                str(item.get("status", "")),
                _format_metric_value(item.get("rmse")),
                _format_metric_value(item.get("mean_abs_relative_error")),
                str(item.get("paired_points", "")),
            ]
        )
    lines = [
        "# Postprocessing Reference Comparison",
        "",
        f"- Case: `{payload.get('case_path', '')}`",
        f"- Total: {summary.get('total', 0)}",
        f"- Passed: {summary.get('passed', 0)}",
        f"- Failed: {summary.get('failed', 0)}",
        f"- Missing: {summary.get('missing', 0)}",
        "",
    ]
    if rows:
        lines.extend(
            _markdown_table(
                ["metric", "status", "actual", "expected", "abs_error", "rel_error"],
                rows,
            )
        )
    if series_rows:
        lines.extend(
            [
                "",
                "## Series Comparisons",
                "",
            ]
        )
        lines.extend(
            _markdown_table(
                ["series", "quantity", "status", "rmse", "mean_abs_rel_error", "paired_points"],
                series_rows,
            )
        )
    feedback_rows = []
    for item in payload.get("physical_feedback", []):
        if isinstance(item, dict):
            feedback_rows.append([str(item.get("type", "")), str(item.get("message", ""))])
    if feedback_rows:
        lines.extend(["", "## Physical Feedback", ""])
        lines.extend(_markdown_table(["type", "message"], feedback_rows))
    return "\n".join(lines).rstrip() + "\n"


def _results_markdown_report(payload: dict[str, Any]) -> str:
    scalars = payload.get("scalar_metrics", {})
    rows = []
    if isinstance(scalars, dict):
        for metric, value in sorted(scalars.items()):
            rows.append([str(metric), _format_metric_value(value)])
    lines = [
        "# Postprocessing Results",
        "",
        f"- Case: `{payload.get('case_path', '')}`",
        f"- Scalar metrics: {len(rows)}",
        "",
    ]
    if rows:
        lines.extend(_markdown_table(["metric", "value"], rows))
    return "\n".join(lines).rstrip() + "\n"


def _markdown_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    table = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        escaped = [cell.replace("|", "\\|") for cell in row]
        table.append("| " + " | ".join(escaped) + " |")
    return table


def _format_metric_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.8g}"
    return str(value)


def _resolve_solver_log(root: Path, log_path: str | Path | None) -> Path | None:
    if log_path:
        candidate = Path(log_path)
        if not candidate.is_absolute():
            candidate = root / candidate
        candidate = candidate.resolve()
        if candidate.is_file():
            return candidate
        raise ToolError(f"solver log does not exist: {candidate}")
    log_dir = root / "logs"
    if not log_dir.is_dir():
        return None
    candidates = sorted(log_dir.glob("*.log"), key=lambda item: item.stat().st_mtime, reverse=True)
    return candidates[0] if candidates else None


def _solver_residual_records(text: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    current_time = None
    time_pattern = re.compile(r"^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
    solve_pattern = re.compile(
        r"Solving for\s+([A-Za-z_][\w.\-]*)\s*,\s*Initial residual\s*=\s*([^,]+),\s*"
        r"Final residual\s*=\s*([^,]+),\s*No Iterations\s+([0-9]+)",
        flags=re.IGNORECASE,
    )
    for line in text.splitlines():
        time_match = time_pattern.match(line)
        if time_match:
            current_time = _safe_float(time_match.group(1))
            continue
        solve_match = solve_pattern.search(line)
        if not solve_match:
            continue
        records.append(
            {
                "time": current_time,
                "field": solve_match.group(1),
                "initial_residual": _safe_float(solve_match.group(2)),
                "final_residual": _safe_float(solve_match.group(3)),
                "iterations": int(solve_match.group(4)),
            }
        )
    return records


def _continuity_error_records(text: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    current_time = None
    time_pattern = re.compile(r"^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
    continuity_pattern = re.compile(
        r"time step continuity errors\s*:\s*sum local\s*=\s*([^,]+),\s*global\s*=\s*([^,]+),\s*cumulative\s*=\s*([^\s]+)",
        flags=re.IGNORECASE,
    )
    for line in text.splitlines():
        time_match = time_pattern.match(line)
        if time_match:
            current_time = _safe_float(time_match.group(1))
            continue
        match = continuity_pattern.search(line)
        if not match:
            continue
        records.append(
            {
                "time": current_time,
                "sum_local": _safe_float(match.group(1)),
                "global": _safe_float(match.group(2)),
                "cumulative": _safe_float(match.group(3)),
            }
        )
    return records


def _latest_solver_records_by_field(records: list[dict[str, Any]], fields: list[str]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    allowed = set(fields)
    for record in records:
        field = str(record.get("field") or "")
        if allowed and field not in allowed:
            continue
        latest[field] = record
    return latest


def _read_optional_json(root: Path, relative_path: str) -> dict[str, Any] | None:
    path = resolve_relative_case_file(root, relative_path, must_exist=False)
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else None


def _postprocess_svg(
    *,
    results: dict[str, Any] | None,
    comparison: dict[str, Any] | None,
    convergence: dict[str, Any] | None,
) -> str:
    width = 920
    height = 520
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="OpenFOAM postprocessing visualization">',
        "<title>OpenFOAM postprocessing visualization</title>",
        '<rect x="0" y="0" width="920" height="520" fill="white"/>',
        '<text x="36" y="36" font-family="Arial, sans-serif" font-size="20" fill="#111">Postprocessing and convergence summary</text>',
    ]
    parts.extend(_residual_svg_panel(convergence, x=36, y=62, width=848, height=210))
    parts.extend(_metric_svg_panel(results, comparison, x=36, y=306, width=848, height=170))
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def _residual_svg_panel(
    convergence: dict[str, Any] | None,
    *,
    x: int,
    y: int,
    width: int,
    height: int,
) -> list[str]:
    lines = [
        f'<text x="{x}" y="{y}" font-family="Arial, sans-serif" font-size="14" fill="#111">Residual history</text>',
        f'<rect x="{x}" y="{y + 16}" width="{width}" height="{height}" fill="none" stroke="#ddd"/>',
    ]
    records = convergence.get("solver_records", []) if convergence else []
    if not records:
        lines.append(f'<text x="{x + 16}" y="{y + 78}" font-family="Arial, sans-serif" font-size="12" fill="#666">No convergence records available</text>')
        return lines
    grouped: dict[str, list[tuple[float, float]]] = {}
    for index, record in enumerate(records):
        value = record.get("initial_residual")
        if value is None or value <= 0:
            continue
        grouped.setdefault(str(record.get("field")), []).append((float(index), math.log10(float(value))))
    if not grouped:
        lines.append(f'<text x="{x + 16}" y="{y + 78}" font-family="Arial, sans-serif" font-size="12" fill="#666">Residual records could not be plotted</text>')
        return lines
    all_points = [point for points in grouped.values() for point in points]
    min_i = min(point[0] for point in all_points)
    max_i = max(point[0] for point in all_points)
    min_v = min(point[1] for point in all_points)
    max_v = max(point[1] for point in all_points)
    if min_v == max_v:
        min_v -= 1.0
        max_v += 1.0
    plot_x = x + 54
    plot_y = y + 34
    plot_w = width - 84
    plot_h = height - 58
    lines.extend(
        [
            f'<line x1="{plot_x}" y1="{plot_y}" x2="{plot_x}" y2="{plot_y + plot_h}" stroke="#bbb"/>',
            f'<line x1="{plot_x}" y1="{plot_y + plot_h}" x2="{plot_x + plot_w}" y2="{plot_y + plot_h}" stroke="#bbb"/>',
            f'<text x="{plot_x - 42}" y="{plot_y + 8}" font-family="Arial, sans-serif" font-size="11" fill="#666">1e{math.ceil(max_v)}</text>',
            f'<text x="{plot_x - 42}" y="{plot_y + plot_h}" font-family="Arial, sans-serif" font-size="11" fill="#666">1e{math.floor(min_v)}</text>',
        ]
    )
    colors = ["#2563eb", "#dc2626", "#16a34a", "#7c3aed", "#ea580c", "#0891b2"]
    for color_index, (field, points) in enumerate(sorted(grouped.items())[:6]):
        coords = []
        for index_value, log_value in points:
            px = plot_x + _scale(index_value, min_i, max_i, plot_w)
            py = plot_y + plot_h - _scale(log_value, min_v, max_v, plot_h)
            coords.append(f"{px:.1f},{py:.1f}")
        if len(coords) >= 2:
            lines.append(f'<polyline points="{" ".join(coords)}" fill="none" stroke="{colors[color_index % len(colors)]}" stroke-width="1.8"/>')
        elif coords:
            cx, cy = coords[0].split(",")
            lines.append(f'<circle cx="{cx}" cy="{cy}" r="2.5" fill="{colors[color_index % len(colors)]}"/>')
        label_x = plot_x + 8 + color_index * 92
        label_y = y + height + 4
        lines.append(f'<circle cx="{label_x}" cy="{label_y - 4}" r="3" fill="{colors[color_index % len(colors)]}"/>')
        lines.append(f'<text x="{label_x + 7}" y="{label_y}" font-family="Arial, sans-serif" font-size="11" fill="#333">{_svg_escape(field)}</text>')
    threshold = convergence.get("residual_threshold") if convergence else None
    if threshold and threshold > 0:
        log_threshold = math.log10(float(threshold))
        if min_v <= log_threshold <= max_v:
            ty = plot_y + plot_h - _scale(log_threshold, min_v, max_v, plot_h)
            lines.append(f'<line x1="{plot_x}" y1="{ty:.1f}" x2="{plot_x + plot_w}" y2="{ty:.1f}" stroke="#777" stroke-dasharray="4 4"/>')
            lines.append(f'<text x="{plot_x + plot_w - 88}" y="{ty - 5:.1f}" font-family="Arial, sans-serif" font-size="11" fill="#555">threshold</text>')
    return lines


def _metric_svg_panel(
    results: dict[str, Any] | None,
    comparison: dict[str, Any] | None,
    *,
    x: int,
    y: int,
    width: int,
    height: int,
) -> list[str]:
    lines = [
        f'<text x="{x}" y="{y}" font-family="Arial, sans-serif" font-size="14" fill="#111">Reference comparison and scalar metrics</text>',
        f'<rect x="{x}" y="{y + 16}" width="{width}" height="{height}" fill="none" stroke="#ddd"/>',
    ]
    comparisons = comparison.get("comparisons", []) if comparison else []
    rows = []
    for item in comparisons:
        if isinstance(item, dict) and item.get("abs_error") is not None:
            rows.append((str(item.get("metric")), str(item.get("status")), abs(float(item.get("abs_error")))))
    if not rows and results:
        scalars = results.get("scalar_metrics", {})
        if isinstance(scalars, dict):
            for key, value in list(sorted(scalars.items()))[:8]:
                try:
                    rows.append((str(key), "value", abs(float(value))))
                except (TypeError, ValueError):
                    continue
    if not rows:
        lines.append(f'<text x="{x + 16}" y="{y + 78}" font-family="Arial, sans-serif" font-size="12" fill="#666">No scalar metrics available</text>')
        return lines
    max_value = max(value for _, _, value in rows) or 1.0
    bar_x = x + 290
    bar_y = y + 36
    bar_w = width - 324
    row_h = min(18, max(12, int((height - 42) / max(1, len(rows)))))
    for index, (metric, status, value) in enumerate(rows[:8]):
        yy = bar_y + index * row_h
        color = "#16a34a" if status == "pass" else "#dc2626" if status == "fail" else "#2563eb"
        label = metric if len(metric) <= 42 else "..." + metric[-39:]
        bw = max(1.0, value / max_value * bar_w)
        lines.append(f'<text x="{x + 12}" y="{yy + 11}" font-family="Arial, sans-serif" font-size="11" fill="#333">{_svg_escape(label)}</text>')
        lines.append(f'<rect x="{bar_x}" y="{yy}" width="{bw:.1f}" height="11" fill="{color}" opacity="0.82"/>')
        lines.append(f'<text x="{bar_x + bw + 5:.1f}" y="{yy + 10}" font-family="Arial, sans-serif" font-size="10" fill="#555">{_svg_escape(_format_metric_value(value))}</text>')
    return lines


def _scale(value: float, min_value: float, max_value: float, length: float) -> float:
    if max_value == min_value:
        return length / 2.0
    return (value - min_value) / (max_value - min_value) * length


def _svg_escape(value: object) -> str:
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _function_object_plan(
    root: Path,
    targets: list[dict[str, object]],
    *,
    existing_function_types: set[str],
    execute_control: str,
    write_control: str,
    reference_values: dict[str, object],
) -> dict[str, object]:
    diagnostics: list[dict[str, object]] = []
    blocks: dict[str, str] = {}
    target_ids = {str(item.get("target_id") or "") for item in targets}
    wall_patches = _wall_patches(root)
    existing_fields = _existing_initial_fields(root)
    has_turbulence = _has_turbulence_model(root)

    wants_field_extrema = not target_ids or bool(target_ids & {"field_extrema", "thermal_fields", "wall_cf_cp", "wall_cp_cf"})
    if wants_field_extrema and existing_fields:
        fields = [field for field in SAFE_FIELD_CANDIDATES if field in existing_fields]
        _add_unique_function_block(
            blocks,
            diagnostics,
            existing_function_types,
            name="evoFieldMinMax",
            function_type="fieldMinMax",
            body=_field_minmax_block(fields, execute_control, write_control),
        )
    elif wants_field_extrema:
        diagnostics.append({"type": "postprocess_skipped", "target": "field_extrema", "reason": "no_initial_fields_found"})

    if target_ids & {"wall_cf_cp", "wall_cp_cf", "wall_shear_stress", "surface_distribution", "reattachment_length", "y_plus"}:
        if wall_patches:
            if target_ids & {"wall_cf_cp", "wall_cp_cf", "wall_shear_stress", "surface_distribution", "reattachment_length"}:
                _add_unique_function_block(
                    blocks,
                    diagnostics,
                    existing_function_types,
                    name="evoWallShearStress",
                    function_type="wallShearStress",
                    body=_wall_shear_stress_block(wall_patches, execute_control, write_control),
                )
            if "y_plus" in target_ids and has_turbulence:
                _add_unique_function_block(
                    blocks,
                    diagnostics,
                    existing_function_types,
                    name="evoYPlus",
                    function_type="yPlus",
                    body=_y_plus_block(wall_patches, execute_control, write_control),
                )
            elif "y_plus" in target_ids:
                diagnostics.append(
                    {
                        "type": "postprocess_requires_evidence",
                        "target": "y_plus",
                        "reason": "no active turbulenceProperties evidence found",
                    }
                )
        else:
            diagnostics.append({"type": "postprocess_skipped", "target": "wall_quantities", "reason": "no_wall_patches_found"})

    if "wall_cp_cf" in target_ids:
        diagnostics.append(
            {
                "type": "postprocess_post_run_computation",
                "target": "wall_cp_cf",
                "requires": ["wallShearStress output", "wall pressure values", "freestream normalization"],
                "reason": "Cp/Cf coefficients are computed after the run from written wall data",
            }
        )

    if "surface_distribution" in target_ids:
        diagnostics.append(
            {
                "type": "postprocess_post_run_computation",
                "target": "surface_distribution",
                "requires": ["latest wallShearStress field", "latest pressure field", "mesh wall-face centers"],
                "reason": "3D wall Cp/Cf surface distributions are computed after the run from latest field data",
            }
        )

    if "reattachment_length" in target_ids:
        diagnostics.append(
            {
                "type": "postprocess_post_run_computation",
                "target": "reattachment_length",
                "requires": ["wallShearStress distribution"],
                "reason": "reattachment is computed after the run from wall-shear zero crossing",
            }
        )

    if "force_coefficients" in target_ids:
        force_block, missing = _force_coeffs_block(wall_patches, reference_values, execute_control, write_control)
        if force_block:
            _add_unique_function_block(
                blocks,
                diagnostics,
                existing_function_types,
                name="evoForceCoeffs",
                function_type="forceCoeffs",
                body=force_block,
            )
        else:
            diagnostics.append(
                {
                    "type": "postprocess_requires_inputs",
                    "target": "force_coefficients",
                    "missing_inputs": missing,
                    "reason": "forceCoeffs needs explicit physical reference values",
                }
            )

    if "profile_sampling" in target_ids:
        diagnostics.append(
            {
                "type": "postprocess_requires_inputs",
                "target": "profile_sampling",
                "missing_inputs": ["sample station coordinates", "fields to sample"],
                "reason": "sampling lines/surfaces are geometry-specific and should not be guessed",
            }
        )

    for unsupported in sorted(target_ids & {"probe_timeseries", "mass_flow_balance", "tmr_reference_compare", "residual_summary"}):
        diagnostics.append(
            {
                "type": "postprocess_layer_pending",
                "target": unsupported,
                "reason": "standard request accepted, but deterministic insertion/comparison support is not implemented in this tool yet",
            }
        )

    return {
        "target_ids": sorted(target_ids),
        "wall_patches": wall_patches,
        "existing_fields": existing_fields,
        "has_turbulence_model": has_turbulence,
        "function_object_names": sorted(blocks),
        "blocks": blocks,
        "diagnostics": diagnostics,
    }


def _add_unique_function_block(
    blocks: dict[str, str],
    diagnostics: list[dict[str, object]],
    existing_function_types: set[str],
    *,
    name: str,
    function_type: str,
    body: str,
) -> None:
    if function_type in existing_function_types:
        diagnostics.append(
            {
                "type": "postprocess_existing_function_object_type",
                "function_type": function_type,
                "skipped_function_object": name,
                "reason": "an existing functionObject or includeFunc already provides this type",
            }
        )
        return
    blocks[name] = body
    existing_function_types.add(function_type)


def _existing_function_object_types(control_dict_text: str) -> set[str]:
    functions = find_named_block(control_dict_text, "functions")
    if not functions:
        return set()
    types: set[str] = set()
    for block in named_blocks(functions.body):
        match = re.search(r"(?m)^\s*type\s+([A-Za-z_][\w.\-]*)\s*;", block.body)
        if match:
            types.add(match.group(1))
    for match in re.finditer(r'(?m)^\s*#includeFunc\s+"?([A-Za-z_][\w.\-]*)"?', functions.body):
        types.add(match.group(1))
    return types


def _public_plan(plan: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in plan.items() if key != "blocks"}


def _upsert_function_objects(text: str, blocks: dict[str, str]) -> str:
    functions = find_named_block(text, "functions")
    body = functions.body if functions else ""
    for name, block_body in blocks.items():
        body = replace_named_block_body(body, name, block_body)
    if functions:
        return text[: functions.start] + f"functions\n{{\n{body.strip()}\n}}" + text[functions.end :]
    return text.rstrip() + "\nfunctions\n{\n" + body.strip() + "\n}\n"


def _remove_invalid_streamline_includes(text: str, root: Path) -> tuple[str, list[dict[str, object]]]:
    existing_fields = set(_existing_initial_fields(root))
    diagnostics: list[dict[str, object]] = []

    def replace_include(match: re.Match[str]) -> str:
        include_name = match.group("path")
        include_path = root / "system" / include_name
        missing_fields, reason = _missing_streamline_include_fields(include_path, existing_fields)
        if not missing_fields and reason is None:
            return match.group(0)
        diagnostics.append(
            {
                "type": "postprocess_streamline_include_removed",
                "include": include_name,
                "missing_fields": missing_fields,
                "reason": reason or "streamLine functionObject requested unavailable fields",
            }
        )
        return ""

    cleaned = re.sub(
        r"(?m)^[ \t]*#include[ \t]+\"(?P<path>[^\"]*stream[^\"]*lines?[^\"]*)\"[ \t]*(?://[^\n]*)?\n?",
        replace_include,
        text,
        flags=re.I,
    )
    return cleaned, diagnostics


def _missing_streamline_include_fields(include_path: Path, existing_fields: set[str]) -> tuple[list[str], str | None]:
    if not include_path.is_file():
        return [], "streamLine include file is missing"
    raw = include_path.read_bytes()
    if b"\x00" in raw:
        return [], "streamLine include file is not a readable OpenFOAM dictionary"
    include_text = raw.decode("utf-8", errors="replace")
    requested: set[str] = set()
    for match in re.finditer(r"\bfields\s*\(([^)]*)\)\s*;", include_text, re.S):
        requested.update(re.findall(r"[A-Za-z_][A-Za-z0-9_.-]*", match.group(1)))
    missing = sorted(field for field in requested if field not in existing_fields)
    return missing, None


def _wall_patches(root: Path) -> list[str]:
    boundary = find_mesh_boundary_file(root)
    if not boundary:
        return []
    return [
        str(item["name"])
        for item in parse_boundary_file(read_text(boundary))
        if str(item.get("type") or "").strip() == "wall"
    ]


def _existing_initial_fields(root: Path) -> list[str]:
    zero = root / "0"
    if not zero.is_dir():
        return []
    names = [path.name for path in zero.iterdir() if path.is_file() and not path.name.endswith(".bak")]
    return sorted(name for name in names if name in SAFE_FIELD_CANDIDATES)


def _has_turbulence_model(root: Path) -> bool:
    paths = [root / "constant" / "turbulenceProperties", *sorted((root / "constant").glob("turbulenceProperties.*"))]
    for path in paths:
        if path.is_file():
            text = read_text(path).lower()
            if "simulationtype ras" in text or "rasmodel" in text or "simulationtype les" in text or "lesmodel" in text:
                return True
    return False


def _field_minmax_block(fields: list[str], execute_control: str, write_control: str) -> str:
    return f"""
    type fieldMinMax;
    libs (fieldFunctionObjects);
    fields ({' '.join(fields)});
    mode magnitude;
    executeControl {execute_control};
    writeControl {write_control};
""".strip()


def _wall_shear_stress_block(wall_patches: list[str], execute_control: str, write_control: str) -> str:
    return f"""
    type wallShearStress;
    libs (fieldFunctionObjects);
    patches ({' '.join(wall_patches)});
    executeControl {execute_control};
    writeControl {write_control};
""".strip()


def _y_plus_block(wall_patches: list[str], execute_control: str, write_control: str) -> str:
    return f"""
    type yPlus;
    libs (fieldFunctionObjects);
    patches ({' '.join(wall_patches)});
    executeControl {execute_control};
    writeControl {write_control};
""".strip()


def _force_coeffs_block(
    wall_patches: list[str],
    reference_values: dict[str, object],
    execute_control: str,
    write_control: str,
) -> tuple[str | None, list[str]]:
    required = ("rhoInf", "magUInf", "lRef", "Aref")
    missing = [key for key in required if key not in reference_values]
    if not wall_patches:
        missing.append("force patches")
    if missing:
        return None, missing
    lift_dir = str(reference_values.get("liftDir", "(0 1 0)"))
    drag_dir = str(reference_values.get("dragDir", "(1 0 0)"))
    pitch_axis = str(reference_values.get("pitchAxis", "(0 0 1)"))
    cof_r = str(reference_values.get("CofR", "(0 0 0)"))
    rho_name = str(reference_values.get("rho", "rhoInf"))
    return (
        f"""
    type forceCoeffs;
    libs (forces);
    patches ({' '.join(wall_patches)});
    rho {rho_name};
    rhoInf {reference_values['rhoInf']};
    magUInf {reference_values['magUInf']};
    lRef {reference_values['lRef']};
    Aref {reference_values['Aref']};
    liftDir {lift_dir};
    dragDir {drag_dir};
    pitchAxis {pitch_axis};
    CofR {cof_r};
    executeControl {execute_control};
    writeControl {write_control};
""".strip(),
        [],
    )


def _write_with_backup(target: Path, content: str) -> Path:
    backup = target.with_name(f"{target.name}.bak")
    backup.write_text(read_text(target), encoding="utf-8")
    target.write_text(content, encoding="utf-8")
    return backup
