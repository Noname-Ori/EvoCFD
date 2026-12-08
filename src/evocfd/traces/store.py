from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

from evocfd.contracts import (
    CaseIntent,
    ExecutionResult,
    MCPAction,
    MCPResult,
    ModificationDiff,
    ValidationFinding,
    WorkflowTrace,
)


class TraceStore:
    """Persist EvoCFD workflow traces as inspectable JSON evidence."""

    def __init__(self, root: str | Path = "artifacts/traces") -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def create(self, trace_id: str, case_id: str, intent: CaseIntent | None = None) -> WorkflowTrace:
        trace = WorkflowTrace(trace_id=trace_id, case_id=case_id, intent=intent)
        self.save(trace)
        return trace

    def load(self, trace_id: str) -> WorkflowTrace:
        path = self._path(trace_id)
        payload = json.loads(path.read_text(encoding="utf-8"))
        return WorkflowTrace.model_validate(payload)

    def save(self, trace: WorkflowTrace) -> None:
        path = self._path(trace.trace_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = trace.model_dump_json(indent=2)
        temp_path = path.with_name(f"{path.name}.tmp")
        last_error: OSError | None = None
        for attempt in range(3):
            try:
                temp_path.write_text(payload, encoding="utf-8")
                temp_path.replace(path)
                return
            except OSError as exc:
                last_error = exc
                if attempt == 2:
                    break
                time.sleep(0.1 * (attempt + 1))
        if last_error:
            raise last_error

    def append_tool_call(self, trace_id: str, action: MCPAction, result: MCPResult) -> WorkflowTrace:
        trace = self.load(trace_id)
        trace.actions.append(action)
        trace.results.append(result)
        diff = _diff_from_result(result)
        if diff:
            trace.diffs.append(diff)
        execution = _execution_from_result(result)
        if execution:
            trace.execution_results.append(execution)
        for item in result.artifacts.get("findings", []):
            trace.findings.append(ValidationFinding.model_validate(item))
        self.save(trace)
        return trace

    def append_skill_event(self, trace_id: str, event: dict[str, object]) -> WorkflowTrace:
        trace = self.load(trace_id)
        trace.skill_events.append(_timestamped_event(event))
        self.save(trace)
        return trace

    def append_repair_plan(self, trace_id: str, plan) -> WorkflowTrace:
        trace = self.load(trace_id)
        trace.repair_plans.append(plan)
        self.save(trace)
        return trace

    def append_workflow_event(self, trace_id: str, event: dict[str, object]) -> WorkflowTrace:
        trace = self.load(trace_id)
        trace.workflow_events.append(_timestamped_event(event))
        self.save(trace)
        return trace

    def append_llm_call(
        self,
        trace_id: str,
        *,
        agent: str,
        stage: str,
        model: str | None,
        usage: dict[str, object] | None,
        skill_ids: list[str] | None = None,
    ) -> WorkflowTrace:
        if not usage:
            return self.append_workflow_event(
                trace_id,
                {
                    "type": "llm_call",
                    "agent": agent,
                    "stage": stage,
                    "model": model,
                    "usage_available": False,
                    "skill_ids": skill_ids or [],
                },
            )
        return self.append_workflow_event(
            trace_id,
            {
                "type": "llm_call",
                "agent": agent,
                "stage": stage,
                "model": model,
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "total_tokens": usage.get("total_tokens"),
                "usage": usage,
                "skill_ids": skill_ids or [],
            },
        )

    def _path(self, trace_id: str) -> Path:
        return self.root / f"{trace_id}.json"


def _diff_from_result(result: MCPResult) -> ModificationDiff | None:
    target = result.artifacts.get("target_path")
    if not target:
        return None
    return ModificationDiff(
        target_file=str(target),
        operation=result.tool_name,
        before_hash=result.artifacts.get("before_sha256"),
        after_hash=result.artifacts.get("after_sha256"),
        backup_path=Path(result.artifacts["backup_path"]) if result.artifacts.get("backup_path") else None,
    )


def _timestamped_event(event: dict[str, object]) -> dict[str, object]:
    if "timestamp_utc" in event:
        return event
    return {**event, "timestamp_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z")}


def _execution_from_result(result: MCPResult) -> ExecutionResult | None:
    if result.tool_name != "run_openfoam_solver":
        return None
    artifacts = result.artifacts
    case_path = artifacts.get("case_path")
    if not case_path:
        return None
    status = "success" if result.status == "success" else "failed"
    if any(item.get("type") == "timeout" for item in result.diagnostics):
        status = "timeout"
    return ExecutionResult(
        case_path=Path(str(case_path)),
        solver=artifacts.get("solver"),
        status=status,
        log_files=[Path(str(item)) for item in artifacts.get("log_files", [])],
        tail=artifacts.get("tail"),
        diagnostics=result.diagnostics,
        runtime_metadata={
            "backend": artifacts.get("backend"),
            "returncode": artifacts.get("returncode"),
            "runtime_seconds": artifacts.get("runtime_seconds"),
            "last_nonempty_line": artifacts.get("last_nonempty_line"),
            "timeout_seconds": artifacts.get("timeout_seconds"),
        },
    )
