from __future__ import annotations

import re
from pathlib import Path
from uuid import uuid4

from evocfd.contracts import MCPResult

from .common import ToolError, read_text, tail_text


def summarize_check_mesh_log(log_path: str | Path, *, action_id: str | None = None) -> MCPResult:
    tool_name = "summarize_check_mesh_log"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    try:
        path = Path(log_path).expanduser().resolve()
        if not path.is_file():
            raise ToolError(f"checkMesh log does not exist: {path}")
        text = read_text(path)
        summary = parse_check_mesh_text(text)
        status = "success" if summary["mesh_status"] in {"ok", "warning", "failed"} else "failed"
        diagnostics = []
        if summary["mesh_status"] == "failed":
            diagnostics.append(
                {
                    "type": "checkmesh_failed",
                    "message": "checkMesh reported failed mesh checks",
                    "failed_checks": summary.get("failed_checks"),
                    "risk_flags": summary.get("risk_flags", []),
                }
            )
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status=status,
            artifacts=summary,
            diagnostics=diagnostics,
        )
    except ToolError as exc:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": str(exc)}],
        )


def parse_check_mesh_text(text: str) -> dict[str, object]:
    metrics: dict[str, object] = {
        "max_aspect_ratio": _last_float(r"Max aspect ratio\s*=\s*(" + _NUMBER + r")", text),
        "max_non_orthogonality": _last_float(
            r"(?:Max non-orthogonality\s*=\s*|Mesh non-orthogonality\s+Max:\s*)(" + _NUMBER + r")",
            text,
        ),
        "average_non_orthogonality": _last_float(
            r"average:?\s*(" + _NUMBER + r")",
            _line_with_any(text, ["Max non-orthogonality", "Mesh non-orthogonality"]),
        ),
        "max_skewness": _last_float(r"Max skewness\s*=\s*(" + _NUMBER + r")", text),
        "max_boundary_skewness": _last_float(r"Max boundary skewness\s*=\s*(" + _NUMBER + r")", text),
        "max_internal_skewness": _last_float(r"max internal\s*=\s*(" + _NUMBER + r")", text),
        "min_volume": _last_float(r"(?:minimum cell volume|Min volume)\s*=\s*(" + _NUMBER + r")", text),
        "max_volume": _last_float(r"(?:maximum cell volume|Max volume)\s*=\s*(" + _NUMBER + r")", text),
        "min_face_area": _last_float(r"minimum face area\s*=\s*(" + _NUMBER + r")", text),
        "max_face_area": _last_float(r"maximum face area\s*=\s*(" + _NUMBER + r")", text),
    }
    failed_checks = _failed_check_count(text)
    mesh_status = _mesh_status(text, failed_checks)
    risk_flags = _risk_flags(metrics, failed_checks)
    failed_sections = _failed_section_lines(text)
    return {
        "mesh_status": mesh_status,
        "failed_checks": failed_checks,
        "metrics": metrics,
        "risk_flags": risk_flags,
        "failed_sections": failed_sections,
        "tail": tail_text(text, max_lines=120),
    }


_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def _last_float(pattern: str, text: str) -> float | None:
    values = []
    for match in re.finditer(pattern, text, flags=re.IGNORECASE):
        try:
            values.append(float(match.group(1)))
        except ValueError:
            continue
    return values[-1] if values else None


def _line_with(text: str, phrase: str) -> str:
    for line in text.splitlines():
        if phrase.lower() in line.lower():
            return line
    return ""


def _line_with_any(text: str, phrases: list[str]) -> str:
    for phrase in phrases:
        line = _line_with(text, phrase)
        if line:
            return line
    return ""


def _failed_check_count(text: str) -> int | None:
    match = re.search(r"Failed\s+(\d+)\s+mesh\s+checks?", text, flags=re.IGNORECASE)
    if match:
        return int(match.group(1))
    if re.search(r"\bMesh\s+OK\b", text, flags=re.IGNORECASE):
        return 0
    return None


def _mesh_status(text: str, failed_checks: int | None) -> str:
    if failed_checks is not None and failed_checks > 0:
        return "failed"
    if failed_checks == 0 or re.search(r"\bMesh\s+OK\b", text, flags=re.IGNORECASE):
        return "ok"
    if "warning" in text.lower():
        return "warning"
    return "unknown"


def _risk_flags(metrics: dict[str, object], failed_checks: int | None) -> list[str]:
    flags: list[str] = []
    if failed_checks is not None and failed_checks > 0:
        flags.append("failed_mesh_checks")
    max_non_orth = _as_float(metrics.get("max_non_orthogonality"))
    if max_non_orth is not None and max_non_orth >= 70:
        flags.append("high_non_orthogonality")
    max_skew = max(
        value
        for value in [
            _as_float(metrics.get("max_skewness")),
            _as_float(metrics.get("max_boundary_skewness")),
            _as_float(metrics.get("max_internal_skewness")),
        ]
        if value is not None
    ) if any(_as_float(metrics.get(key)) is not None for key in ("max_skewness", "max_boundary_skewness", "max_internal_skewness")) else None
    if max_skew is not None and max_skew >= 4:
        flags.append("high_skewness")
    max_aspect = _as_float(metrics.get("max_aspect_ratio"))
    if max_aspect is not None and max_aspect >= 1000:
        flags.append("high_aspect_ratio")
    min_volume = _as_float(metrics.get("min_volume"))
    if min_volume is not None and min_volume <= 0:
        flags.append("non_positive_cell_volume")
    min_area = _as_float(metrics.get("min_face_area"))
    if min_area is not None and min_area <= 0:
        flags.append("non_positive_face_area")
    return flags


def _failed_section_lines(text: str) -> list[str]:
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if not stripped:
            continue
        if "failed" in lowered or "severely non-orthogonal" in lowered or "zero or negative" in lowered:
            lines.append(stripped)
    return lines[-20:]


def _as_float(value: object) -> float | None:
    return value if isinstance(value, float) else None
