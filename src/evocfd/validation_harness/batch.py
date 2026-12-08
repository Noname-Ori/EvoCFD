from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from evocfd.contracts import ValidationReport
from evocfd.mcp_server import MCPDispatcher
from evocfd.traces import TraceStore


@dataclass(frozen=True)
class CaseRunRecord:
    case_name: str
    trace_id: str
    static_status: str
    run_status: str | None = None
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


def discover_case_dirs(root: str | Path) -> list[Path]:
    base = Path(root)
    if not base.exists():
        return []
    return sorted(path for path in base.iterdir() if path.is_dir())


def run_static_validation_batch(
    cases_root: str | Path,
    *,
    trace_store: TraceStore,
    dispatcher: MCPDispatcher | None = None,
    dataset_id: str = "local",
    registry_version: str = "none",
) -> tuple[ValidationReport, list[CaseRunRecord]]:
    dispatcher = dispatcher or MCPDispatcher(trace_store=trace_store)
    records: list[CaseRunRecord] = []
    success_count = 0
    for case_dir in discover_case_dirs(cases_root):
        trace_id = f"static-{case_dir.name}-{uuid4().hex[:8]}"
        trace_store.create(trace_id, case_dir.name)
        result = dispatcher.dispatch("validate_case_static", {"case_path": str(case_dir)}, trace_id=trace_id)
        if result.status == "success":
            success_count += 1
        records.append(
            CaseRunRecord(
                case_name=case_dir.name,
                trace_id=trace_id,
                static_status=result.status,
                diagnostics=result.diagnostics,
            )
        )
    report = ValidationReport(
        report_id=f"{dataset_id}-{uuid4().hex[:8]}",
        registry_version=registry_version,
        dataset_id=dataset_id,
        success_count=success_count,
        total_count=len(records),
    )
    return report, records
