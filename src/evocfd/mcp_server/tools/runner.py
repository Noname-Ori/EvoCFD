from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import math
from pathlib import Path
from typing import Any
from uuid import uuid4

from evocfd.contracts import MCPResult

from .common import ToolError, compress_repeated_openfoam_warnings, read_text, resolve_case_path, tail_text
from .foam_dict import find_named_block, named_blocks, primitive_entry, primitive_entries, replace_named_block_body


DEFAULT_WSL_OPENFOAM_SOURCE = "source /usr/lib/openfoam/openfoam2406/etc/bashrc >/dev/null 2>&1 || true"
CONTINUITY_ERROR_NUMERICAL_INSTABILITY_THRESHOLD = 1e4
ALLOWED_OPENFOAM_UTILITIES = {
    "blockMesh",
    "checkMesh",
    "makeFaMesh",
    "writeCellCentres",
    "setFields",
}


def probe_openfoam_environment(
    backend: str = "auto",
    *,
    wsl_distro: str | None = None,
    openfoam_source: str | None = None,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "probe_openfoam_environment"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    execution_env = _read_execution_env(wsl_distro=wsl_distro, openfoam_source=openfoam_source)
    if backend not in {"auto", "native", "wsl"}:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_backend", "message": f"unsupported backend: {backend}"}],
        )
    candidates = ["simpleFoam", "pimpleFoam", "icoFoam", "rhoSimpleFoam", "blockMesh"]
    found = {name: shutil.which(name) for name in candidates}
    native_available = any(found.values())
    wsl_probe = _probe_wsl(execution_env) if backend in {"auto", "wsl"} else {"available": False}
    status = "success" if (backend != "wsl" and native_available) or wsl_probe.get("openfoam_available") else "failed"
    if backend == "auto":
        status = "success" if native_available or wsl_probe.get("openfoam_available") else "failed"
    return MCPResult(
        action_id=action_id,
        tool_name=tool_name,
        status=status,
        artifacts={
            "backend": backend,
            "native": {
                "available": {k: v for k, v in found.items() if v},
                "missing": [k for k, v in found.items() if not v],
                "openfoam_available": native_available,
            },
            "wsl": wsl_probe,
        },
        diagnostics=[] if status == "success" else [{"type": "openfoam_environment_missing", "message": "OpenFOAM was not found"}],
    )


def run_openfoam_solver(
    case_path: str | Path,
    solver: str | None = None,
    timeout_seconds: int = 300,
    backend: str = "auto",
    wsl_distro: str | None = None,
    openfoam_source: str | None = None,
    log_suffix: str = "",
    disable_function_objects: bool = False,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "run_openfoam_solver"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        selected_solver = solver or _solver_from_control_dict(root)
        if not selected_solver:
            raise ToolError("solver not provided and system/controlDict has no application entry")
        log_dir = root / "logs"
        log_dir.mkdir(exist_ok=True)
        log_path = _next_log_path(log_dir, selected_solver, log_suffix)
        execution_env = _read_execution_env(wsl_distro=wsl_distro, openfoam_source=openfoam_source)
        if backend == "native" and not shutil.which(selected_solver):
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                diagnostics=[
                    {
                        "type": "solver_binary_missing",
                        "solver": selected_solver,
                        "message": f"solver executable not found on PATH: {selected_solver}",
                    }
                ],
                artifacts={"case_path": str(root), "solver": selected_solver, "backend": "native"},
            )
        resolved_backend = _resolve_backend(backend, selected_solver, execution_env)
        solver_args = ["-noFunctionObjects"] if disable_function_objects else []
        if resolved_backend == "native":
            command, completed = _run_native(root, selected_solver, log_path, timeout_seconds, solver_args=solver_args)
        else:
            command, completed = _run_wsl(
                root,
                selected_solver,
                log_path,
                timeout_seconds,
                execution_env,
                solver_args=solver_args,
            )
        log_compaction = _compact_openfoam_log_file(log_path)
        log_text = read_text(log_path) if log_path.is_file() else _combined_output(completed)
        terminal_line = _last_nonempty_line(log_text)
        post_end_abort = _post_end_process_abort(log_text, completed.returncode)
        inner_timeout = completed.returncode == 124 and resolved_backend == "wsl"
        status = "success" if (completed.returncode == 0 and terminal_line.lower() == "end") or post_end_abort else "failed"
        if status == "success":
            diagnostics = _numerical_warning_diagnostics(log_text)
            if post_end_abort:
                diagnostics.append(
                    {
                        "type": "post_end_process_abort",
                        "message": "solver reached End, then aborted during post-processing or process teardown",
                    }
                )
        elif inner_timeout:
            progress = _execution_progress(root, log_text)
            diagnostics = [{"type": "timeout", "message": f"solver timed out after {timeout_seconds}s"}]
            if progress.get("timeout_classification") == "progressing":
                diagnostics.append(
                    {
                        "type": "solver_timeout_progressing",
                        "message": "solver timed out while simulation time was still advancing toward endTime",
                        "current_time": progress.get("current_time"),
                        "end_time": progress.get("end_time"),
                        "progress_fraction": progress.get("progress_fraction"),
                    }
                )
        else:
            diagnostics = [{"type": "solver_failed", "message": "solver did not complete successfully"}]
        if status != "success":
            diagnostics.extend(_mesh_boundary_diagnostics(log_text))
            diagnostics.extend(_numerical_instability_diagnostics(log_text))
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status=status,
            artifacts={
                "case_path": str(root),
                "solver": selected_solver,
                "backend": resolved_backend,
                "command": command,
                "disable_function_objects": disable_function_objects,
                "returncode": completed.returncode,
                "log_path": str(log_path),
                "log_files": [str(log_path)] if log_path.is_file() else [],
                "tail": tail_text(log_text),
                "runtime_seconds": getattr(completed, "runtime_seconds", None),
                "timeout_seconds": timeout_seconds,
                "last_nonempty_line": terminal_line,
                "solver_end_reached": _log_reached_end(log_text),
                "log_compaction": log_compaction,
                **(progress if inner_timeout else {}),
            },
            diagnostics=diagnostics,
        )
    except subprocess.TimeoutExpired as exc:
        log_path_value = locals().get("log_path")
        log_compaction = _compact_openfoam_log_file(log_path_value) if isinstance(log_path_value, Path) else {}
        root_value = locals().get("root")
        log_text = read_text(log_path_value) if isinstance(log_path_value, Path) and log_path_value.is_file() else _timeout_output(exc)
        progress = _execution_progress(root_value, log_text) if isinstance(root_value, Path) else {}
        diagnostics = [{"type": "timeout", "message": f"solver timed out after {timeout_seconds}s"}]
        if progress.get("timeout_classification") == "progressing":
            diagnostics.append(
                {
                    "type": "solver_timeout_progressing",
                    "message": "solver timed out while simulation time was still advancing toward endTime",
                    "current_time": progress.get("current_time"),
                    "end_time": progress.get("end_time"),
                    "progress_fraction": progress.get("progress_fraction"),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=diagnostics,
            artifacts={
                "case_path": str(locals().get("root", case_path)),
                "solver": locals().get("selected_solver", solver),
                "backend": locals().get("resolved_backend", backend),
                "log_path": str(log_path_value) if isinstance(log_path_value, Path) else None,
                "log_files": [str(log_path_value)] if isinstance(log_path_value, Path) and log_path_value.is_file() else [],
                "tail": tail_text(log_text),
                "timeout_seconds": timeout_seconds,
                "log_compaction": log_compaction,
                **progress,
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def set_solver_smoke_controls(
    case_path: str | Path,
    *,
    end_time: float | None = None,
    write_interval: float | None = None,
    delta_t: float | None = None,
    max_co: float | None = None,
    max_delta_t: float | None = None,
    max_steps: int | None = None,
    start_time: float | None = 0.0,
    reset_start_from: bool = True,
    residual_threshold: float | None = None,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "set_solver_smoke_controls"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        control_dict = root / "system" / "controlDict"
        if not control_dict.is_file():
            raise ToolError("system/controlDict is missing")
        if (
            end_time is None
            and write_interval is None
            and delta_t is None
            and max_co is None
            and max_delta_t is None
            and max_steps is None
            and start_time is None
            and not reset_start_from
            and residual_threshold is None
        ):
            raise ToolError("at least one smoke-control update must be provided")
        if residual_threshold is not None and residual_threshold <= 0:
            raise ToolError("residual_threshold must be positive")
        text = read_text(control_dict)
        original = {
            "startFrom": (_control_dict_entry_values(text, "startFrom") or [None])[-1],
            "startTime": _control_dict_number(root, "startTime"),
            "endTime": _control_dict_number(root, "endTime"),
            "writeInterval": _control_dict_number(root, "writeInterval"),
            "deltaT": _control_dict_number(root, "deltaT"),
            "maxCo": _control_dict_number(root, "maxCo"),
            "maxDeltaT": _control_dict_number(root, "maxDeltaT"),
        }
        updates: dict[str, float] = {}
        string_updates: dict[str, str] = {}
        if reset_start_from:
            string_updates["startFrom"] = "startTime"
        if max_steps is not None and max_steps <= 0:
            raise ToolError("max_steps must be positive")
        if start_time is not None:
            updates["startTime"] = start_time
        effective_start_time = start_time if start_time is not None else (original.get("startTime") or 0.0)
        effective_delta_t = delta_t if delta_t is not None else original.get("deltaT")
        step_end_time: float | None = None
        if max_steps is not None and effective_delta_t is not None and effective_delta_t > 0:
            step_end_time = effective_start_time + (float(max_steps) * effective_delta_t)
        if end_time is not None:
            if end_time <= 0:
                raise ToolError("end_time must be positive")
            if end_time <= effective_start_time:
                raise ToolError("end_time must be greater than startTime")
        selected_end_time = end_time
        if step_end_time is not None:
            selected_end_time = min(value for value in (end_time, step_end_time) if value is not None)
        if selected_end_time is not None:
            if selected_end_time <= effective_start_time:
                raise ToolError("computed smoke end_time must be greater than startTime")
            updates["endTime"] = selected_end_time
        if write_interval is not None:
            if write_interval <= 0:
                raise ToolError("write_interval must be positive")
            updates["writeInterval"] = write_interval
        if delta_t is not None:
            if delta_t <= 0:
                raise ToolError("delta_t must be positive")
            updates["deltaT"] = delta_t
        if max_co is not None:
            if max_co <= 0:
                raise ToolError("max_co must be positive")
            updates["maxCo"] = max_co
        if max_delta_t is not None:
            if max_delta_t <= 0:
                raise ToolError("max_delta_t must be positive")
            updates["maxDeltaT"] = max_delta_t
        updated = text
        changed: dict[str, dict[str, float | str | None]] = {}
        for key, value in string_updates.items():
            old_value = original.get(key)
            if old_value == value:
                continue
            updated = _replace_control_dict_entry(updated, key, value)
            changed[key] = {"before": old_value, "after": value}
        for key, value in updates.items():
            old_value = original.get(key)
            if old_value == value:
                continue
            updated = _replace_control_dict_entry(updated, key, f"{value:g}")
            changed[key] = {"before": old_value, "after": value}
        if changed:
            backup_path = control_dict.with_suffix(control_dict.suffix + ".bak")
            if not backup_path.exists():
                backup_path.write_text(text, encoding="utf-8")
            control_dict.write_text(updated, encoding="utf-8")
        residual_control, residual_diagnostics = _sync_fvsolution_residual_control(root, residual_threshold)
        solver_tolerances, solver_tolerance_diagnostics = _sync_fvsolution_solver_tolerances(root, residual_threshold)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/controlDict",
                "relative_paths": _changed_relative_paths(changed, residual_control, solver_tolerances),
                "changed": changed,
                "fvSolutionResidualControl": residual_control,
                "fvSolutionSolverTolerances": solver_tolerances,
                "original": original,
                "requested": {
                    "startFrom": "startTime" if reset_start_from else None,
                    "startTime": start_time,
                    "endTime": end_time,
                    "writeInterval": write_interval,
                    "deltaT": delta_t,
                    "maxCo": max_co,
                    "maxDeltaT": max_delta_t,
                    "maxSteps": max_steps,
                    "stepEndTime": step_end_time,
                    "residualThreshold": residual_threshold,
                },
            },
            diagnostics=residual_diagnostics + solver_tolerance_diagnostics,
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def prepare_solver_continuation_from_latest_time(
    case_path: str | Path,
    *,
    end_time: float | None = None,
    additional_time: float | None = None,
    write_interval: float | None = None,
    residual_threshold: float | None = None,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "prepare_solver_continuation_from_latest_time"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        control_dict = root / "system" / "controlDict"
        if not control_dict.is_file():
            raise ToolError("system/controlDict is missing")
        if end_time is None and additional_time is None:
            raise ToolError("end_time or additional_time is required for solver continuation")
        if additional_time is not None and additional_time <= 0:
            raise ToolError("additional_time must be positive")
        if write_interval is not None and write_interval <= 0:
            raise ToolError("write_interval must be positive")
        if residual_threshold is not None and residual_threshold <= 0:
            raise ToolError("residual_threshold must be positive")
        latest_time, skipped_incomplete_times, required_fields = _latest_complete_solver_time_directory(root)
        if latest_time is None or latest_time <= 0:
            requirement = (
                f" containing required field files {', '.join(required_fields)}"
                if required_fields
                else ""
            )
            raise ToolError(f"no positive numeric time directory{requirement} is available for continuation")
        selected_end_time = end_time if end_time is not None else latest_time + float(additional_time)
        if selected_end_time <= latest_time:
            raise ToolError("end_time must be greater than latestTime")
        text = read_text(control_dict)
        original = {
            "startFrom": (_control_dict_entry_values(text, "startFrom") or [None])[-1],
            "startTime": _control_dict_number(root, "startTime"),
            "stopAt": (_control_dict_entry_values(text, "stopAt") or [None])[-1],
            "endTime": _control_dict_number(root, "endTime"),
            "writeInterval": _control_dict_number(root, "writeInterval"),
        }
        continuation_span = selected_end_time - latest_time
        write_control = (_control_dict_entry_values(text, "writeControl") or ["timeStep"])[-1]
        delta_t = _control_dict_number(root, "deltaT")
        # timeStep intervals count steps; runTime intervals count physical time.
        # Comparing both directly with the time span can produce writeInterval < 1.
        interval_scale = delta_t if write_control == "timeStep" else 1.0
        can_align_writes = write_control in {"timeStep", "runTime", "adjustableRunTime"}
        if write_control == "timeStep" and (interval_scale is None or interval_scale <= 0):
            raise ToolError("positive deltaT is required for timeStep continuation")
        interval_limit = continuation_span / interval_scale if can_align_writes else None
        if write_control == "timeStep":
            interval_limit = max(1, math.floor(interval_limit + 1e-9))
        selected_write_interval = write_interval
        if selected_write_interval is None:
            original_write_interval = original.get("writeInterval")
            if interval_limit is not None and (original_write_interval is None or original_write_interval > interval_limit):
                selected_write_interval = interval_limit
        elif interval_limit is not None and selected_write_interval > interval_limit:
            selected_write_interval = interval_limit
        if write_control == "timeStep" and selected_write_interval is not None:
            selected_write_interval = max(1, math.floor(selected_write_interval))
        effective_write_interval = selected_write_interval
        if effective_write_interval is None:
            effective_write_interval = original.get("writeInterval")
        if can_align_writes and effective_write_interval is not None:
            effective_write_interval *= interval_scale
        requested_continuation_span = continuation_span
        aligned_to_write_interval = False
        if (
            end_time is None
            and can_align_writes
            and effective_write_interval is not None
            and effective_write_interval > 0
            and continuation_span > effective_write_interval
        ):
            write_multiple = continuation_span / effective_write_interval
            nearest_multiple = round(write_multiple)
            if not math.isclose(write_multiple, nearest_multiple, rel_tol=1e-9, abs_tol=1e-9):
                aligned_multiple = math.ceil(write_multiple - 1e-12)
                continuation_span = aligned_multiple * effective_write_interval
                selected_end_time = latest_time + continuation_span
                aligned_to_write_interval = True
        updates: dict[str, float | str] = {
            "startFrom": "latestTime",
            "startTime": latest_time,
            "stopAt": "endTime",
            "endTime": selected_end_time,
        }
        if selected_write_interval is not None:
            updates["writeInterval"] = selected_write_interval
        updated = text
        changed: dict[str, dict[str, float | str | None]] = {}
        for key, value in updates.items():
            old_value = original.get(key)
            if old_value == value:
                continue
            updated = _replace_control_dict_entry(updated, key, f"{value:g}" if isinstance(value, float) else str(value))
            changed[key] = {"before": old_value, "after": value}
        if changed:
            backup_path = control_dict.with_suffix(control_dict.suffix + ".bak")
            if not backup_path.exists():
                backup_path.write_text(text, encoding="utf-8")
            control_dict.write_text(updated, encoding="utf-8")
        residual_control, residual_diagnostics = _sync_fvsolution_residual_control(root, residual_threshold)
        solver_tolerances, solver_tolerance_diagnostics = _sync_fvsolution_solver_tolerances(root, residual_threshold)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="success",
            artifacts={
                "case_path": str(root),
                "relative_path": "system/controlDict",
                "relative_paths": _changed_relative_paths(changed, residual_control, solver_tolerances),
                "changed": changed,
                "fvSolutionResidualControl": residual_control,
                "fvSolutionSolverTolerances": solver_tolerances,
                "original": original,
                "latest_time": latest_time,
                "required_solver_fields": required_fields,
                "skipped_incomplete_time_directories": skipped_incomplete_times,
                "requested": {
                    "endTime": end_time,
                    "additionalTime": additional_time,
                    "writeInterval": write_interval,
                    "residualThreshold": residual_threshold,
                },
                "selected": {
                    "startFrom": "latestTime",
                    "startTime": latest_time,
                    "endTime": selected_end_time,
                    "writeInterval": selected_write_interval,
                    "effectiveWriteInterval": effective_write_interval,
                    "requestedAdditionalTime": additional_time,
                    "requestedContinuationSpan": requested_continuation_span,
                    "continuationSpan": continuation_span,
                    "alignedToWriteInterval": aligned_to_write_interval,
                    "residualThreshold": residual_threshold,
                },
            },
            diagnostics=[
                {
                    "type": "solver_continuation_prepared",
                    "message": (
                        "controlDict is prepared to continue from the latest local time directory; "
                        "run run_openfoam_solver next, then reassess convergence/postprocessing."
                    ),
                    "latest_time": latest_time,
                    "end_time": selected_end_time,
                    "residual_threshold": residual_threshold,
                }
            ]
            + residual_diagnostics
            + solver_tolerance_diagnostics,
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def run_openfoam_utility(
    case_path: str | Path,
    utility: str,
    timeout_seconds: int = 120,
    backend: str = "auto",
    wsl_distro: str | None = None,
    openfoam_source: str | None = None,
    log_suffix: str = "",
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "run_openfoam_utility"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        root = resolve_case_path(case_path)
        selected_utility = str(utility).strip()
        if selected_utility not in ALLOWED_OPENFOAM_UTILITIES:
            raise ToolError(
                f"unsupported OpenFOAM utility: {selected_utility}; "
                f"allowed utilities: {', '.join(sorted(ALLOWED_OPENFOAM_UTILITIES))}"
            )
        executable = selected_utility
        utility_args: list[str] = []
        if selected_utility == "writeCellCentres":
            executable = "postProcess"
            utility_args = ["-func", "writeCellCentres", "-latestTime"]
        log_dir = root / "logs"
        log_dir.mkdir(exist_ok=True)
        log_path = _next_log_path(log_dir, selected_utility, log_suffix)
        execution_env = _read_execution_env(wsl_distro=wsl_distro, openfoam_source=openfoam_source)
        if backend == "native" and not shutil.which(executable):
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                diagnostics=[
                    {
                        "type": "utility_binary_missing",
                        "utility": selected_utility,
                        "message": f"OpenFOAM utility executable not found on PATH: {executable}",
                    }
                ],
                artifacts={"case_path": str(root), "utility": selected_utility, "backend": "native"},
            )
        resolved_backend = _resolve_backend(backend, executable, execution_env)
        if resolved_backend == "native":
            command, completed = _run_native(root, executable, log_path, timeout_seconds, solver_args=utility_args)
        else:
            command, completed = _run_wsl(root, executable, log_path, timeout_seconds, execution_env, solver_args=utility_args)
        log_compaction = _compact_openfoam_log_file(log_path)
        log_text = read_text(log_path) if log_path.is_file() else _combined_output(completed)
        status = "success" if completed.returncode == 0 else "failed"
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status=status,
            artifacts={
                "case_path": str(root),
                "utility": selected_utility,
                "backend": resolved_backend,
                "command": command,
                "returncode": completed.returncode,
                "log_path": str(log_path),
                "log_files": [str(log_path)] if log_path.is_file() else [],
                "tail": tail_text(log_text),
                "runtime_seconds": getattr(completed, "runtime_seconds", None),
                "timeout_seconds": timeout_seconds,
                "log_compaction": log_compaction,
            },
            diagnostics=[] if status == "success" else [
                {"type": "utility_failed", "utility": selected_utility, "message": "OpenFOAM utility did not complete successfully"}
            ],
        )
    except subprocess.TimeoutExpired as exc:
        log_path_value = locals().get("log_path")
        log_compaction = _compact_openfoam_log_file(log_path_value) if isinstance(log_path_value, Path) else {}
        log_text = read_text(log_path_value) if isinstance(log_path_value, Path) and log_path_value.is_file() else _timeout_output(exc)
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[
                {
                    "type": "utility_timeout",
                    "utility": locals().get("selected_utility", utility),
                    "message": f"OpenFOAM utility timed out after {timeout_seconds}s",
                }
            ],
            artifacts={
                "case_path": str(locals().get("root", case_path)),
                "utility": locals().get("selected_utility", utility),
                "backend": locals().get("resolved_backend", backend),
                "log_path": str(log_path_value) if isinstance(log_path_value, Path) else None,
                "log_files": [str(log_path_value)] if isinstance(log_path_value, Path) and log_path_value.is_file() else [],
                "tail": tail_text(log_text),
                "timeout_seconds": timeout_seconds,
                "log_compaction": log_compaction,
            },
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def _read_execution_env(*, wsl_distro: str | None = None, openfoam_source: str | None = None) -> dict[str, str]:
    _load_dotenv(Path.cwd() / ".env")
    from evocfd.paths import workspace_root
    _load_dotenv(workspace_root() / ".env")
    return {
        "wsl_distro": (wsl_distro or os.getenv("WSL_DISTRO", "")).strip(),
        "openfoam_source": (openfoam_source or os.getenv("WSL_OPENFOAM_SOURCE", DEFAULT_WSL_OPENFOAM_SOURCE)).strip(),
    }


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _probe_wsl(execution_env: dict[str, str]) -> dict[str, object]:
    distro_args = ["-d", execution_env["wsl_distro"]] if execution_env["wsl_distro"] else []
    command = [
        "wsl",
        *distro_args,
        "bash",
        "-lc",
        (
            f"{execution_env['openfoam_source']}; "
            "command -v foamVersion >/dev/null 2>&1 && echo FOAM_VERSION=$(foamVersion) && exit 0; "
            "command -v simpleFoam >/dev/null 2>&1 && echo OPENFOAM_AVAILABLE && exit 0; "
            "echo OPENFOAM_NOT_FOUND"
        ),
    ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return {
            "wsl_available": False,
            "openfoam_available": False,
            "probe_output": str(exc),
            "wsl_distro": execution_env["wsl_distro"] or "default",
            "openfoam_source": execution_env["openfoam_source"],
        }
    output = ((completed.stdout or "") + ("\n" + completed.stderr if completed.stderr else "")).strip()
    return {
        "wsl_available": completed.returncode == 0,
        "openfoam_available": "OPENFOAM_AVAILABLE" in output or "FOAM_VERSION=" in output,
        "probe_output": output,
        "wsl_distro": execution_env["wsl_distro"] or "default",
        "openfoam_source": execution_env["openfoam_source"],
    }


def _resolve_backend(backend: str, solver: str, execution_env: dict[str, str]) -> str:
    if backend not in {"auto", "native", "wsl"}:
        raise ToolError(f"unsupported backend: {backend}")
    if backend == "native":
        if not shutil.which(solver):
            raise ToolError(f"solver executable not found on PATH: {solver}")
        return "native"
    if backend == "wsl":
        return "wsl"
    return "native" if shutil.which(solver) else "wsl"


def _run_native(
    root: Path,
    solver: str,
    log_path: Path,
    timeout_seconds: int,
    *,
    solver_args: list[str] | None = None,
) -> tuple[str, subprocess.CompletedProcess[str]]:
    executable = shutil.which(solver)
    if not executable:
        raise ToolError(f"solver executable not found on PATH: {solver}")
    command_parts = [executable, *(solver_args or []), "-case", str(root)]
    start = time.time()
    completed = subprocess.run(command_parts, cwd=str(root), capture_output=True, text=True, timeout=timeout_seconds, check=False)
    completed.runtime_seconds = round(time.time() - start, 3)  # type: ignore[attr-defined]
    log_path.write_text(_combined_output(completed), encoding="utf-8", errors="replace")
    return " ".join(command_parts), completed


def _run_wsl(
    root: Path,
    solver: str,
    log_path: Path,
    timeout_seconds: int,
    execution_env: dict[str, str],
    *,
    solver_args: list[str] | None = None,
) -> tuple[str, subprocess.CompletedProcess[str]]:
    distro_args = ["-d", execution_env["wsl_distro"]] if execution_env["wsl_distro"] else []
    wsl_case_path = _windows_to_wsl_path(root)
    wsl_log_path = _windows_to_wsl_path(log_path)
    args = " ".join(solver_args or [])
    solver_command = f"{solver} {args}".strip()
    # Kill the OpenFOAM process inside WSL, not just the outer wsl.exe wrapper.
    # Otherwise a Windows-side timeout can leave a child solver alive and the
    # next continuation may see an empty/locked log with no solver progress.
    inner_timeout = max(1, int(timeout_seconds))
    wrapper_timeout = inner_timeout + 30
    script = (
        f"set -e; {execution_env['openfoam_source']}; cd '{wsl_case_path}'; "
        f"timeout -k 10s {inner_timeout}s {solver_command} > '{wsl_log_path}' 2>&1"
    )
    command_parts = ["wsl", *distro_args, "bash", "-lc", script]
    start = time.time()
    completed = subprocess.run(command_parts, capture_output=True, text=True, timeout=wrapper_timeout, check=False)
    completed.runtime_seconds = round(time.time() - start, 3)  # type: ignore[attr-defined]
    if not log_path.is_file():
        log_path.write_text(_combined_output(completed), encoding="utf-8", errors="replace")
    return " ".join(command_parts), completed


def _windows_to_wsl_path(path: str | Path) -> str:
    path_str = _strip_windows_extended_path_prefix(str(path))
    path_str = str(Path(path_str).resolve())
    drive, rest = os.path.splitdrive(path_str)
    if not drive:
        return path_str.replace("\\", "/")
    rest_path = rest.replace("\\", "/")
    return f"/mnt/{drive.rstrip(':').lower()}{rest_path}"


def _strip_windows_extended_path_prefix(path: str) -> str:
    normalized = path.replace("/", "\\")
    if normalized.startswith("\\\\?\\UNC\\"):
        return "\\\\" + normalized[len("\\\\?\\UNC\\") :]
    if normalized.startswith("\\\\?\\"):
        return normalized[len("\\\\?\\") :]
    return path


def _next_log_path(log_dir: Path, solver: str, suffix: str) -> Path:
    clean_suffix = suffix.strip().replace(" ", "_")
    log_name = f"{solver}.log" if not clean_suffix else f"{solver}_{clean_suffix}.log"
    candidate = log_dir / log_name
    if not candidate.exists():
        return candidate
    counter = 2
    while True:
        next_candidate = log_dir / f"{candidate.stem}_r{counter}{candidate.suffix}"
        if not next_candidate.exists():
            return next_candidate
        counter += 1


def _combined_output(completed: subprocess.CompletedProcess[str]) -> str:
    return (completed.stdout or "") + ("\n" + completed.stderr if completed.stderr else "")


def _compact_openfoam_log_file(
    log_path: Path | None,
    *,
    max_bytes: int | None = None,
    head_bytes: int = 1_000_000,
    tail_bytes: int = 3_000_000,
) -> dict[str, object]:
    if log_path is None or not log_path.is_file():
        return {}
    limit = max_bytes or _openfoam_log_max_bytes()
    if limit <= 0:
        return {}
    original_size = log_path.stat().st_size
    if original_size <= limit:
        return {}
    head_size = max(0, min(head_bytes, limit // 3, original_size))
    tail_size = max(0, min(tail_bytes, limit - head_size, original_size - head_size))
    with log_path.open("rb") as handle:
        head = handle.read(head_size)
        handle.seek(max(0, original_size - tail_size))
        tail = handle.read(tail_size)
    head_text = head.decode("utf-8", errors="replace")
    tail_text_value = tail.decode("utf-8", errors="replace")
    marker = (
        "\n\n"
        f"[EvoCFD log compaction: original_size_bytes={original_size}; "
        f"kept_head_bytes={head_size}; kept_tail_bytes={tail_size}; "
        "middle omitted to keep artifacts bounded.]\n\n"
    )
    compacted = (
        compress_repeated_openfoam_warnings(head_text)
        + marker
        + compress_repeated_openfoam_warnings(tail_text_value)
    )
    encoded = compacted.encode("utf-8", errors="replace")
    if len(encoded) > limit:
        marker_bytes = (
            "\n\n[EvoCFD log compaction: retained text was still larger than the byte limit; middle omitted again.]\n\n"
        ).encode("utf-8")
        keep_head = max(0, min(len(encoded), limit // 4))
        keep_tail = max(0, limit - keep_head - len(marker_bytes))
        tail_fragment = encoded[-keep_tail:].decode("utf-8", errors="ignore") if keep_tail else ""
        compacted = (
            encoded[:keep_head].decode("utf-8", errors="ignore")
            + marker_bytes.decode("utf-8")
            + tail_fragment
        )
    log_path.write_text(compacted, encoding="utf-8", errors="replace")
    return {
        "compacted": True,
        "original_size_bytes": original_size,
        "compacted_size_bytes": log_path.stat().st_size,
        "max_bytes": limit,
    }


def _openfoam_log_max_bytes() -> int:
    raw = os.getenv("EVO_OPENFOAM_LOG_MAX_BYTES", "8000000")
    try:
        return int(raw)
    except ValueError:
        return 8_000_000


def _timeout_output(exc: subprocess.TimeoutExpired) -> str:
    stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else str(exc.stdout or "")
    stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else str(exc.stderr or "")
    return stdout + ("\n" + stderr if stderr else "")


def _solver_from_control_dict(case_root: Path) -> str | None:
    path = case_root / "system" / "controlDict"
    if not path.is_file():
        return None
    return primitive_entry(read_text(path), "application")


def _changed_relative_paths(
    control_dict_changed: dict[str, object],
    residual_control: dict[str, object],
    solver_tolerances: dict[str, object] | None = None,
) -> list[str]:
    paths: list[str] = []
    if control_dict_changed:
        paths.append("system/controlDict")
    if residual_control.get("changed") or (solver_tolerances and solver_tolerances.get("changed")):
        paths.append("system/fvSolution")
    return paths or ["system/controlDict"]


def _sync_fvsolution_residual_control(
    case_root: Path,
    residual_threshold: float | None,
) -> tuple[dict[str, object], list[dict[str, object]]]:
    if residual_threshold is None:
        return {"requested": False, "changed": False}, []
    fv_solution = case_root / "system" / "fvSolution"
    if not fv_solution.is_file():
        return (
            {"requested": True, "changed": False, "reason": "fvSolution_missing"},
            [
                {
                    "type": "fvsolution_residual_control_sync_skipped",
                    "message": "system/fvSolution is missing; only controlDict continuation controls were updated.",
                }
            ],
        )
    before = read_text(fv_solution)
    fields = _residual_control_fields_from_fvsolution(case_root, before)
    if not fields:
        return (
            {"requested": True, "changed": False, "reason": "no_solver_residual_fields_inferred"},
            [
                {
                    "type": "fvsolution_residual_control_sync_skipped",
                    "message": "No solver fields could be inferred for residualControl synchronization.",
                }
            ],
        )
    threshold_text = f"{residual_threshold:g}"
    updated = before
    algorithms_changed: dict[str, dict[str, object]] = {}
    algorithms_seen: list[str] = []
    for algorithm in ("SIMPLE", "PIMPLE", "PISO"):
        algorithm_block = find_named_block(updated, algorithm)
        if not algorithm_block:
            continue
        algorithms_seen.append(algorithm)
        residual_block = find_named_block(algorithm_block.body, "residualControl")
        original_entries = primitive_entries(residual_block.body) if residual_block else {}
        if algorithm == "SIMPLE":
            residual_entries = {field: threshold_text for field in fields}
            residual_body = "\n".join(f"    {field:<15} {threshold_text};" for field in fields)
        else:
            residual_entries = {field: {"tolerance": threshold_text, "relTol": "0"} for field in fields}
            residual_body = "\n".join(
                f"    {field}\n    {{\n        tolerance {threshold_text};\n        relTol 0;\n    }}"
                for field in fields
            )
        algorithm_body = replace_named_block_body(algorithm_block.body, "residualControl", residual_body)
        if algorithm_body == algorithm_block.body:
            continue
        updated = replace_named_block_body(updated, algorithm, algorithm_body)
        algorithms_changed[algorithm] = {
            "before": original_entries,
            "after": residual_entries,
        }
    if not algorithms_seen:
        return (
            {
                "requested": True,
                "changed": False,
                "reason": "no_simple_pimple_piso_block",
                "fields": fields,
            },
            [
                {
                    "type": "fvsolution_residual_control_sync_skipped",
                    "message": "No SIMPLE/PIMPLE/PISO block was found in system/fvSolution.",
                    "fields": fields,
                }
            ],
        )
    if algorithms_changed:
        backup_path = fv_solution.with_suffix(fv_solution.suffix + ".bak")
        if not backup_path.exists():
            backup_path.write_text(before, encoding="utf-8")
        fv_solution.write_text(updated, encoding="utf-8")
    return (
        {
            "requested": True,
            "changed": bool(algorithms_changed),
            "relative_path": "system/fvSolution",
            "threshold": residual_threshold,
            "fields": fields,
            "algorithms": algorithms_changed,
        },
        [
            {
                "type": "fvsolution_residual_control_synced",
                "message": (
                    "SIMPLE/PIMPLE/PISO residualControl was synchronized with the external "
                    "run-to-convergence residual threshold."
                ),
                "threshold": residual_threshold,
                "fields": fields,
                "algorithms": sorted(algorithms_changed),
            }
        ]
        if algorithms_changed
        else [],
    )


def _sync_fvsolution_solver_tolerances(
    case_root: Path,
    residual_threshold: float | None,
) -> tuple[dict[str, object], list[dict[str, object]]]:
    if residual_threshold is None:
        return {"requested": False, "changed": False}, []
    fv_solution = case_root / "system" / "fvSolution"
    if not fv_solution.is_file():
        return {"requested": True, "changed": False, "reason": "fvSolution_missing"}, []
    before = read_text(fv_solution)
    parse_text = before.lstrip("\ufeff")
    fields = _residual_control_fields_from_fvsolution(case_root, parse_text)
    solvers = find_named_block(parse_text, "solvers")
    if not solvers or not fields:
        return (
            {
                "requested": True,
                "changed": False,
                "reason": "no_solver_blocks_or_fields",
                "fields": fields,
            },
            [],
        )

    threshold_text = f"{residual_threshold:g}"
    changed_blocks: dict[str, dict[str, object]] = {}
    rebuilt_blocks: list[str] = []
    for block in named_blocks(solvers.body):
        expanded = _expand_solver_field_key(block.name)
        covered_fields = [field for field in expanded if field in fields]
        body = block.body
        if covered_fields:
            original_entries = primitive_entries(body)
            body = _tighten_solver_block_tolerance(body, residual_threshold)
            if body != block.body:
                changed_blocks[block.name] = {
                    "fields": covered_fields,
                    "before": {
                        "tolerance": original_entries.get("tolerance"),
                        "relTol": original_entries.get("relTol"),
                    },
                    "after": {
                        "tolerance": threshold_text,
                        "relTol": "0",
                    },
                }
        rebuilt_blocks.append(_format_solver_block(block.name, body))

    if not changed_blocks:
        return (
            {
                "requested": True,
                "changed": False,
                "threshold": residual_threshold,
                "fields": fields,
                "blocks": {},
            },
            [],
        )

    updated_solvers_body = "\n\n".join(rebuilt_blocks)
    updated = replace_named_block_body(parse_text, "solvers", updated_solvers_body)
    backup_path = fv_solution.with_suffix(fv_solution.suffix + ".bak")
    if not backup_path.exists():
        backup_path.write_text(before, encoding="utf-8")
    fv_solution.write_text(updated, encoding="utf-8")
    return (
        {
            "requested": True,
            "changed": True,
            "relative_path": "system/fvSolution",
            "threshold": residual_threshold,
            "fields": fields,
            "blocks": changed_blocks,
        },
        [
            {
                "type": "fvsolution_solver_tolerances_synced",
                "message": (
                    "fvSolution solvers tolerance/relTol were synchronized with the external "
                    "run-to-convergence residual threshold."
                ),
                "threshold": residual_threshold,
                "fields": fields,
                "blocks": sorted(changed_blocks),
            }
        ],
    )


def _tighten_solver_block_tolerance(block_body: str, residual_threshold: float) -> str:
    threshold_text = f"{residual_threshold:g}"
    updated = _replace_or_add_solver_primitive(block_body, "tolerance", threshold_text)
    return _replace_or_add_solver_primitive(updated, "relTol", "0")


def _replace_or_add_solver_primitive(block_body: str, key: str, value: str) -> str:
    pattern = re.compile(rf"(?m)^([ \t]*){re.escape(key)}[ \t]+[^;{{}}\n]+;")
    match = pattern.search(block_body)
    if match:
        indent = match.group(1)
        return block_body[: match.start()] + f"{indent}{key:<15} {value};" + block_body[match.end() :]
    return block_body.rstrip() + f"\n        {key:<15} {value};\n"


def _format_solver_block(name: str, body: str) -> str:
    block_name = name if re.match(r"^[A-Za-z_][\w.\-]*$", name) else f'"{name}"'
    indented = "\n".join(("    " + line if line.strip() else line) for line in body.strip().splitlines())
    return f"    {block_name}\n    {{\n{indented}\n    }}"


def _residual_control_fields_from_fvsolution(case_root: Path, fv_solution_text: str) -> list[str]:
    existing_fields = {
        item.name
        for item in (case_root / "0").iterdir()
        if item.is_file()
    } if (case_root / "0").is_dir() else set()
    fields: list[str] = []
    solvers = find_named_block(fv_solution_text, "solvers")
    if solvers:
        for block in named_blocks(solvers.body):
            for field in _expand_solver_field_key(block.name):
                if field in existing_fields or field in _COMMON_RESIDUAL_CONTROL_FIELDS:
                    fields.append(field)
    if not fields:
        for algorithm in ("SIMPLE", "PIMPLE", "PISO"):
            algorithm_block = find_named_block(fv_solution_text, algorithm)
            residual_block = find_named_block(algorithm_block.body, "residualControl") if algorithm_block else None
            if not residual_block:
                continue
            for key in primitive_entries(residual_block.body):
                fields.extend(_expand_solver_field_key(key))
    return _ordered_unique_residual_fields(fields)


_COMMON_RESIDUAL_CONTROL_FIELDS = {
    "p",
    "p_rgh",
    "U",
    "T",
    "h",
    "e",
    "rho",
    "k",
    "epsilon",
    "omega",
    "nuTilda",
    "R",
}


_RESIDUAL_FIELD_ORDER = [
    "p",
    "p_rgh",
    "U",
    "T",
    "h",
    "e",
    "rho",
    "nuTilda",
    "k",
    "epsilon",
    "omega",
    "R",
]


def _expand_solver_field_key(key: str) -> list[str]:
    name = str(key).strip().strip('"')
    if name.endswith("Final"):
        name = name[: -len("Final")]
    if not name:
        return []
    if name.startswith("(") and ")" in name:
        close = name.find(")")
        grouped = name[1:close]
        suffix = name[close + 1 :]
        return [f"{part.strip()}{suffix}" for part in grouped.split("|") if part.strip()]
    if "|" in name:
        grouped = name.strip("()")
        return [part.strip() for part in grouped.split("|") if part.strip()]
    if re.search(r"[^A-Za-z0-9_.]", name):
        return []
    return [name]


def _ordered_unique_residual_fields(fields: list[str]) -> list[str]:
    unique = {field for field in fields if field}
    ordered = [field for field in _RESIDUAL_FIELD_ORDER if field in unique]
    ordered.extend(sorted(unique.difference(ordered)))
    return ordered


def _execution_progress(case_root: Path, log_text: str) -> dict[str, object]:
    current_time = _last_solver_time(log_text)
    end_time = _control_dict_number(case_root, "endTime")
    start_time = _control_dict_number(case_root, "startTime") or 0.0
    progress: dict[str, object] = {
        "current_time": current_time,
        "end_time": end_time,
        "start_time": start_time,
    }
    if current_time is None or end_time is None or end_time <= start_time:
        progress["timeout_classification"] = "unknown"
        return progress
    fraction = max(0.0, min(1.0, (current_time - start_time) / (end_time - start_time)))
    progress["progress_fraction"] = round(fraction, 6)
    progress["timeout_classification"] = "progressing" if 0.0 < fraction < 1.0 else "unknown"
    return progress


def _last_solver_time(log_text: str) -> float | None:
    values = []
    for match in re.finditer(r"(?m)^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$", log_text):
        try:
            values.append(float(match.group(1)))
        except ValueError:
            continue
    return values[-1] if values else None


def _numerical_instability_diagnostics(log_text: str) -> list[dict[str, object]]:
    lowered = log_text.lower()
    has_fpe = (
        "foam::sigfpe::sighandler" in lowered
        or any("floating point exception" in line.lower() and "trapping enabled" not in line.lower() for line in log_text.splitlines())
    )
    has_nan = bool(re.search(r"(?<![A-Za-z0-9_])(?:nan|inf)(?![A-Za-z0-9_])", lowered))
    continuity_values = _continuity_error_values(log_text)
    max_continuity = max((abs(value) for value in continuity_values), default=None)
    continuity_high = (
        max_continuity is not None
        and max_continuity >= CONTINUITY_ERROR_NUMERICAL_INSTABILITY_THRESHOLD
    )
    max_courant = _max_courant_number(log_text)
    negative_temperature = bool(
        re.search(
            r"Negative initial temperature\s+T0:\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?",
            log_text,
            flags=re.IGNORECASE,
        )
    )
    high_courant_negative_temperature = (
        max_courant is not None
        and max_courant >= 1.0
        and negative_temperature
    )
    if not (has_fpe or has_nan or continuity_high or negative_temperature):
        return []
    reasons = []
    if has_fpe:
        reasons.append("floating_point_exception")
    if has_nan:
        reasons.append("nan_or_inf")
    if continuity_high:
        reasons.append("continuity_error_high")
    if high_courant_negative_temperature:
        reasons.append("high_courant_negative_temperature")
    elif negative_temperature:
        reasons.append("negative_initial_temperature")
    return [
        {
            "type": "solver_numerical_instability",
            "message": "solver failed after numerical instability evidence appeared in the log",
            "reasons": reasons,
            "current_time": _last_solver_time(log_text),
            "max_continuity_error": max_continuity,
            "max_courant_number": max_courant,
        }
    ]


def _max_courant_number(log_text: str) -> float | None:
    values: list[float] = []
    for match in re.finditer(
        r"Mean\s+and\s+max\s+Courant\s+Numbers\s*=\s*"
        r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\s+"
        r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)",
        log_text,
        flags=re.IGNORECASE,
    ):
        try:
            values.append(float(match.group(1)))
        except ValueError:
            continue
    return max(values) if values else None


def _mesh_boundary_diagnostics(log_text: str) -> list[dict[str, object]]:
    patch_face = re.search(
        r"Face\s+(\d+)\s+not found in any of the patches\s+\(([^\)]*)\).*?"
        r"The patches appear to be inconsistent with the mesh\s*:\s*internalFaces:(\d+)\s+total number of faces:(\d+)",
        log_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not patch_face:
        return []
    return [
        {
            "type": "mesh_patch_face_not_found",
            "message": "OpenFOAM reported a face that is not covered by any boundary patch",
            "face": int(patch_face.group(1)),
            "patches": patch_face.group(2).split(),
            "internal_faces": int(patch_face.group(3)),
            "total_faces": int(patch_face.group(4)),
        }
    ]


def _numerical_warning_diagnostics(log_text: str) -> list[dict[str, object]]:
    continuity_values = _continuity_error_values(log_text)
    max_continuity = max((abs(value) for value in continuity_values), default=None)
    bounding_records = _bounding_records(log_text)
    pressure_stress_records = _pressure_solver_stress_records(log_text)
    reasons = []
    if max_continuity is not None and max_continuity >= CONTINUITY_ERROR_NUMERICAL_INSTABILITY_THRESHOLD:
        reasons.append("continuity_error_high")
    if bounding_records:
        reasons.append("bounded_field_values")
    if pressure_stress_records:
        reasons.append("pressure_solver_stress")
    if not reasons:
        return []
    return [
        {
            "type": "solver_numerical_warning",
            "message": "solver reached End but numerical-health warning indicators appeared in the log",
            "reasons": reasons,
            "max_continuity_error": max_continuity,
            "bounding_records": bounding_records[-8:],
            "pressure_solver_stress_records": pressure_stress_records[-8:],
            "current_time": _last_solver_time(log_text),
        }
    ]


def _continuity_error_values(log_text: str) -> list[float]:
    values = []
    pattern = re.compile(
        r"time step continuity errors\s*:\s*sum local\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)"
        r"\s*,\s*global\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)",
        flags=re.IGNORECASE,
    )
    for match in pattern.finditer(log_text):
        for group in match.groups():
            try:
                values.append(float(group))
            except ValueError:
                continue
    return values


def _bounding_records(log_text: str) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    pattern = re.compile(
        r"bounding\s+([A-Za-z_][A-Za-z0-9_]*)\s*,\s*min:\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)"
        r"\s+max:\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)"
        r"\s+average:\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)",
        flags=re.IGNORECASE,
    )
    for match in pattern.finditer(log_text):
        try:
            records.append(
                {
                    "field": match.group(1),
                    "min": float(match.group(2)),
                    "max": float(match.group(3)),
                    "average": float(match.group(4)),
                }
            )
        except ValueError:
            continue
    return records


def _pressure_solver_stress_records(log_text: str) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    current_time = None
    time_pattern = re.compile(r"^\s*Time\s*=\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
    solve_pattern = re.compile(
        r"Solving for\s+([A-Za-z_][\w.\-]*)\s*,\s*Initial residual\s*=\s*([^,]+),\s*"
        r"Final residual\s*=\s*([^,]+),\s*No Iterations\s+([0-9]+)",
        flags=re.IGNORECASE,
    )
    for line in log_text.splitlines():
        time_match = time_pattern.match(line)
        if time_match:
            try:
                current_time = float(time_match.group(1))
            except ValueError:
                current_time = None
            continue
        match = solve_pattern.search(line)
        if not match:
            continue
        field = match.group(1)
        iterations = int(match.group(4))
        if field.lower() not in {"p", "p_rgh", "pd", "rho"} or iterations < 1000:
            continue
        records.append(
            {
                "time": current_time,
                "field": field,
                "initial_residual": _safe_float(match.group(2)),
                "final_residual": _safe_float(match.group(3)),
                "iterations": iterations,
            }
        )
    return records


def _safe_float(value: object) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _control_dict_number(case_root: Path, key: str) -> float | None:
    path = case_root / "system" / "controlDict"
    if not path.is_file():
        return None
    values = _control_dict_entry_values(read_text(path), key)
    if not values:
        return None
    try:
        return float(values[-1])
    except ValueError:
        return None


def _latest_numeric_time_directory(case_root: Path) -> float | None:
    values: list[float] = []
    for item in case_root.iterdir():
        if not item.is_dir():
            continue
        name = item.name
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", name):
            continue
        try:
            values.append(float(name))
        except ValueError:
            continue
    return max(values) if values else None


def _latest_complete_solver_time_directory(case_root: Path) -> tuple[float | None, list[dict[str, Any]], list[str]]:
    required_fields = _initial_solver_field_names(case_root)
    candidates: list[tuple[float, Path]] = []
    for item in case_root.iterdir():
        if not item.is_dir():
            continue
        name = item.name
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", name):
            continue
        try:
            candidates.append((float(name), item))
        except ValueError:
            continue
    candidates.sort(key=lambda value: value[0], reverse=True)
    skipped: list[dict[str, Any]] = []
    if required_fields:
        for value, path in candidates:
            missing = [field for field in required_fields if not (path / field).is_file()]
            if not missing:
                return value, skipped, required_fields
            skipped.append({"time": value, "missing_fields": missing})
        return None, skipped, required_fields
    return (candidates[0][0] if candidates else None), skipped, required_fields


def _initial_solver_field_names(case_root: Path) -> list[str]:
    fields_dir = case_root / "0"
    if not fields_dir.is_dir():
        return []
    fields: list[str] = []
    for item in fields_dir.iterdir():
        if not item.is_file():
            continue
        name = item.name
        if name.startswith(".") or name.endswith((".bak", ".orig", ".tmp")):
            continue
        fields.append(name)
    return sorted(fields)


def _replace_control_dict_entry(text: str, key: str, value: str) -> str:
    pattern = re.compile(rf"(?m)^(\s*){re.escape(key)}\s+[^;]+;")
    if pattern.search(text):
        return pattern.sub(lambda match: f"{match.group(1)}{key} {value};", text)
    return text.rstrip() + f"\n{key} {value};\n"


def _control_dict_entry_values(text: str, key: str) -> list[str]:
    pattern = re.compile(rf"(?m)^\s*{re.escape(key)}\s+([^;]+);")
    return [match.group(1).strip() for match in pattern.finditer(text)]


def _last_nonempty_line(text: str) -> str:
    for line in reversed(text.splitlines()):
        if line.strip():
            return line.strip()
    return ""


def _log_reached_end(text: str) -> bool:
    return any(line.strip().lower() == "end" for line in text.splitlines())


def _post_end_process_abort(text: str, returncode: int | None) -> bool:
    if not returncode:
        return False
    if not _log_reached_end(text):
        return False
    tail = tail_text(text, max_lines=120).lower()
    allocator_markers = (
        "malloc_consolidate()",
        "malloc(): unsorted double linked list corrupted",
        "corrupted size vs. prev_size",
        "double free or corruption",
        "free(): invalid",
        "munmap_chunk(): invalid pointer",
        "unaligned fastbin chunk",
    )
    return any(marker in tail for marker in allocator_markers)
