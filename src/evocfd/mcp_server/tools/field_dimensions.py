from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from evocfd.contracts import MCPResult

from .common import read_text
from .field_dimension_contracts import (
    candidate_field_files,
    case_field_contract_violations,
    contract_source,
    field_dimension_contract,
    field_dimensions,
    normalize_dimensions,
)
from .patching import patch_dictionary_entry


def reconcile_field_dimensions(
    case_path: str | Path,
    found_dimensions: str,
    expected_dimensions: str,
    *,
    field_relative_path: str | None = None,
    repair_case_contract_violations: bool = False,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "reconcile_field_dimensions"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    root = Path(case_path)
    found = normalize_dimensions(found_dimensions)
    expected = normalize_dimensions(expected_dimensions)
    if not root.is_dir() or found is None or expected is None:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[
                {
                    "type": "invalid_request",
                    "message": "case_path and two valid seven-component dimension sets are required",
                }
            ],
        )

    files = candidate_field_files(root, field_relative_path)
    inspected: list[dict[str, str | None]] = []
    repair_candidates: list[dict[str, str]] = []
    contract_violations: list[dict[str, str]] = []
    for path in files:
        text = read_text(path)
        current = field_dimensions(text)
        contract = field_dimension_contract(root, path.name, text)
        relative_path = path.relative_to(root).as_posix()
        inspected.append(
            {
                "field": path.name,
                "relative_path": relative_path,
                "current_dimensions": current,
                "contract_dimensions": contract,
            }
        )
        if current and contract and current != contract:
            contract_violations.append(
                {
                    "field": path.name,
                    "relative_path": relative_path,
                    "current_dimensions": current,
                    "contract_dimensions": contract,
                }
            )
        if current == found and contract == expected and current != contract:
            repair_candidates.append(
                {
                    "field": path.name,
                    "relative_path": relative_path,
                    "current_dimensions": current,
                    "contract_dimensions": contract,
                }
            )

    if len(repair_candidates) != 1:
        reason = "no_contract_match" if not repair_candidates else "ambiguous_contract_match"
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="skipped",
            artifacts={
                "found_dimensions": found,
                "expected_dimensions": expected,
                "repair_candidates": repair_candidates,
                "inspected_fields": inspected,
            },
            diagnostics=[
                {
                    "type": reason,
                    "message": (
                        "Dimension repair requires exactly one field whose current dimensions match the log's found "
                        "dimensions and whose deterministic contract matches the log's expected dimensions."
                    ),
                }
            ],
        )

    candidate = repair_candidates[0]
    targets = contract_violations if repair_case_contract_violations else [candidate]
    patched_fields: list[dict[str, str]] = []
    patch_results: list[MCPResult] = []
    for index, target in enumerate(targets):
        patched = patch_dictionary_entry(
            root,
            target["relative_path"],
            "dimensions",
            target["contract_dimensions"],
            validation_locations={"dimensions"},
            action_id=action_id if len(targets) == 1 else f"{action_id}:{index}",
        )
        patch_results.append(patched)
        if patched.status != "success":
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                artifacts={"patched_fields": patched_fields, "failed_field": target},
                diagnostics=patched.diagnostics,
                log=patched.log,
            )
        patched_fields.append(
            {
                **target,
                "contract_source": contract_source(root, target["field"]),
            }
        )
    patched = patch_results[0]
    artifacts = {
        **patched.artifacts,
        "field": candidate["field"],
        "relative_path": candidate["relative_path"],
        "before_dimensions": candidate["current_dimensions"],
        "after_dimensions": candidate["contract_dimensions"],
        "contract_source": contract_source(root, candidate["field"]),
        "found_dimensions": found,
        "expected_dimensions": expected,
        "patched_fields": patched_fields,
    }
    return MCPResult(
        action_id=action_id,
        tool_name=tool_name,
        status=patched.status,
        artifacts=artifacts,
        diagnostics=patched.diagnostics,
        log=patched.log,
    )


def reconcile_case_field_dimensions(
    case_path: str | Path,
    *,
    action_id: str | None = None,
) -> MCPResult:
    tool_name = "reconcile_case_field_dimensions"
    action_id = action_id or f"{tool_name}:{uuid4().hex}"
    root = Path(case_path)
    if not root.is_dir():
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="failed",
            diagnostics=[{"type": "invalid_request", "message": "case_path must be an existing directory"}],
        )
    violations = case_field_contract_violations(root)
    if not violations:
        return MCPResult(
            action_id=action_id,
            tool_name=tool_name,
            status="skipped",
            artifacts={"patched_fields": []},
            diagnostics=[{"type": "no_dimension_contract_violations"}],
        )
    patched_fields: list[dict[str, str]] = []
    for index, target in enumerate(violations):
        patched = patch_dictionary_entry(
            root,
            target["relative_path"],
            "dimensions",
            target["contract_dimensions"],
            validation_locations={"dimensions"},
            action_id=f"{action_id}:{index}",
        )
        if patched.status != "success":
            return MCPResult(
                action_id=action_id,
                tool_name=tool_name,
                status="failed",
                artifacts={"patched_fields": patched_fields, "failed_field": target},
                diagnostics=patched.diagnostics,
            )
        patched_fields.append(target)
    return MCPResult(
        action_id=action_id,
        tool_name=tool_name,
        status="success",
        artifacts={"patched_fields": patched_fields, "changed_count": len(patched_fields)},
    )
