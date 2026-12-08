from __future__ import annotations

import re
from uuid import uuid4

from evocfd.contracts import MCPAction, Skill, SkillProposal, WorkflowTrace
from evocfd.skills.scope_policy import hard_filters_for_scope, normalize_risk, normalize_scope
from evocfd.skills.segmentation import REPAIR_MODIFICATION_TOOLS, TraceSegment, segment_repair_trace, segment_setup_trace
from evocfd.skills.taxonomy import classify_object_from_keys, classify_object_from_segment


def propose_skill_from_trace(
    trace: WorkflowTrace,
    *,
    skill_type: str,
    intent: str,
    skill_id: str | None = None,
    include_tools: set[str] | None = None,
) -> SkillProposal:
    successful = {result.action_id for result in trace.results if result.status == "success"}
    actions = [
        _template_action(action)
        for action in trace.actions
        if action.action_id in successful
        and (include_tools is None or action.tool_name in include_tools)
        and _is_reusable_tool(action.tool_name)
    ]
    candidate = Skill(
        skill_id=skill_id or f"{skill_type}_{uuid4().hex[:10]}",
        skill_type=skill_type,  # type: ignore[arg-type]
        intent=intent,
        retrieval_keys=_retrieval_keys(trace, actions),
        policy={"required_tools": sorted({action.tool_name for action in actions})},
        tool_plan=actions,
        validation_protocol=["replay selected MCP tool plan and require all results to succeed"],
        history=[
            {
                "type": "proposed_from_trace",
                "trace_id": trace.trace_id,
                "source_action_count": len(actions),
            }
        ],
    )
    return SkillProposal(
        proposal_id=f"proposal-{candidate.skill_id}-{uuid4().hex[:8]}",
        source_trace_ids=[trace.trace_id],
        candidate_skill=candidate,
        source_evidence={
            "case_id": trace.case_id,
            "successful_action_count": len(successful),
            "selected_action_count": len(actions),
            "findings_count": len(trace.findings),
        },
    )


def propose_repair_skills_from_trace(trace: WorkflowTrace) -> list[SkillProposal]:
    proposals: list[SkillProposal] = []
    for segment in segment_repair_trace(trace):
        proposal = propose_repair_skill_from_segment(segment)
        if proposal:
            proposals.append(proposal)
    return proposals


def propose_setup_skills_from_trace(trace: WorkflowTrace) -> list[SkillProposal]:
    proposals: list[SkillProposal] = []
    for segment in segment_setup_trace(trace):
        proposal = propose_setup_skill_from_segment(segment)
        if proposal:
            proposals.append(proposal)
    return proposals


def propose_setup_skill_from_segment(segment: TraceSegment) -> SkillProposal | None:
    reusable_tools = {
        "inspect_case",
        "infer_patch_roles",
        "reconcile_boundary_fields",
        "validate_case_static",
        "validate_fill_scope",
    }
    actions = [
        _template_action(action)
        for action in segment.actions
        if action.tool_name in reusable_tools and _is_reusable_tool(action.tool_name)
    ]
    if not actions:
        return None
    keys = _setup_retrieval_keys_from_segment(segment, actions)
    skill_id = f"setup_{_slug_from_setup_keys(keys)}_{uuid4().hex[:6]}"
    candidate = Skill(
        skill_id=skill_id,
        skill_type="setup",
        intent="Reuse a validated setup-stage inspection, boundary reconciliation, and static validation pattern.",
        retrieval_keys=keys,
        policy={
            "required_tools": sorted({action.tool_name for action in actions}),
            "allowed_tools": sorted({action.tool_name for action in actions} | {"read_openfoam_file", "inspect_openfoam_dict"}),
        },
        tool_plan=actions,
        forbidden_actions=["do not edit protected mesh files", "do not override explicit user boundary requirements"],
        validation_protocol=[
            "apply setup-stage MCP actions",
            "validate_case_static returns success",
            "solver execution should be attempted after successful setup validation",
        ],
        history=[
            {
                "type": "proposed_from_setup_segment",
                "trace_id": segment.trace_id,
                "segment_id": segment.segment_id,
                "source_action_count": len(actions),
            }
        ],
    )
    return SkillProposal(
        proposal_id=f"proposal-{candidate.skill_id}-{uuid4().hex[:8]}",
        source_trace_ids=[segment.trace_id],
        candidate_skill=candidate,
        source_evidence={
            "segment_id": segment.segment_id,
            "segment_type": segment.segment_type,
            "stage": "setup",
            "object": classify_object_from_keys(keys),
            "mechanism": _mechanism_from_keys(keys),
            "trigger": segment.trigger,
            "outcome": segment.outcome,
            "mcp_tools": segment.evidence.get("mcp_tools", []),
            "generated_or_modified_files": segment.evidence.get("generated_or_modified_files", []),
        },
    )


def propose_repair_skill_from_segment(segment: TraceSegment) -> SkillProposal | None:
    actions = [
        _template_action(action)
        for action in segment.actions
        if action.tool_name in REPAIR_MODIFICATION_TOOLS and _is_reusable_tool(action.tool_name)
    ]
    if not actions:
        return None
    signature_keys = _retrieval_keys_from_segment(segment, actions)
    policy = {
        "skill_mode": "macro_tool_plan",
        "required_tools": sorted({action.tool_name for action in actions}),
        "allowed_tools": sorted({action.tool_name for action in actions} | {"validate_case_static", "run_openfoam_solver", "analyze_solver_log"}),
    }
    risk = normalize_risk(
        None,
        skill_type="repair",
        retrieval_keys=signature_keys,
        policy=policy,
        tool_plan=actions,
    )
    if _is_structural_dictionary_patch(signature_keys, actions):
        risk = {
            "level": "medium",
            "mutation_type": "patch_dictionary_entry",
            "can_modify_case": True,
            "requires_llm_confirmation": False,
        }
    scope = normalize_scope(
        None,
        skill_type="repair",
        retrieval_keys=signature_keys,
        policy={**policy, "risk": risk},
        tool_plan=actions,
    )
    policy["risk"] = risk
    policy["scope"] = scope
    signature_keys["hard_filters"] = hard_filters_for_scope(scope, risk, skill_type="repair")
    skill_id = f"repair_{_slug_from_keys(signature_keys)}_{uuid4().hex[:6]}"
    candidate = Skill(
        skill_id=skill_id,
        skill_type="repair",
        intent="Reuse a validated repair segment for a similar OpenFOAM failure.",
        retrieval_keys=signature_keys,
        policy=policy,
        tool_plan=actions,
        forbidden_actions=["do not edit protected mesh files", "do not apply without matching current failure evidence"],
        validation_protocol=[
            "apply generated MCP repair actions",
            "validate_case_static returns success",
            "run_openfoam_solver returns success when execution is available",
        ],
        history=[
            {
                "type": "proposed_from_repair_segment",
                "trace_id": segment.trace_id,
                "segment_id": segment.segment_id,
                "source_action_count": len(actions),
            }
        ],
    )
    return SkillProposal(
        proposal_id=f"proposal-{candidate.skill_id}-{uuid4().hex[:8]}",
        source_trace_ids=[segment.trace_id],
        candidate_skill=candidate,
        source_evidence={
            "segment_id": segment.segment_id,
            "segment_type": segment.segment_type,
            "stage": "repair",
            "object": classify_object_from_keys(signature_keys),
            "mechanism": _mechanism_from_keys(signature_keys),
            "trigger": segment.trigger,
            "outcome": segment.outcome,
            "modification_tools": segment.evidence.get("modification_tools", []),
        },
    )


def _template_action(action: MCPAction) -> MCPAction:
    arguments = dict(action.arguments)
    if "case_path" in arguments:
        arguments["case_path"] = "${case_path}"
    return MCPAction(
        action_id=f"template-{action.tool_name}",
        tool_name=action.tool_name,
        arguments=arguments,
        preconditions=action.preconditions,
        constraints=action.constraints,
    )


def _retrieval_keys(trace: WorkflowTrace, actions: list[MCPAction]) -> dict[str, object]:
    solvers = []
    if trace.intent and trace.intent.solver_hint:
        solvers.append(trace.intent.solver_hint)
    return {
        "task_tags": sorted(set(trace.intent.physics_tags if trace.intent else [])),
        "solvers": sorted(set(solvers)),
        "tools": sorted({action.tool_name for action in actions}),
    }


def _retrieval_keys_from_segment(segment: TraceSegment, actions: list[MCPAction]) -> dict[str, object]:
    trigger = segment.trigger
    error_types = []
    files = []
    log_patterns = []
    target_entries = []
    fields = []
    for signature in trigger.get("failure_signatures", []):
        if signature.get("error_type"):
            error_types.append(signature["error_type"])
        files.extend(_normalize_case_file_signal(str(item)) for item in signature.get("mentioned_files", []))
        log_patterns.extend(_normalize_log_pattern(str(item)) for item in signature.get("log_patterns", []))
        fields.extend(_fields_from_signature(signature))
        target_entries.extend(_target_entries_from_signature(signature))
    for finding in trigger.get("findings", []):
        if finding.get("type"):
            error_types.append(finding["type"])
        if finding.get("file"):
            file_name = _normalize_case_file_signal(str(finding["file"]))
            files.append(file_name)
            if file_name.startswith("0/"):
                fields.append(file_name.split("/", 1)[1])
    for action in actions:
        if action.tool_name == "set_simple_numerical_stabilization":
            files.append("system/fvSolution")
            target_entries.extend(
                [
                    "SIMPLE/nNonOrthogonalCorrectors",
                    "relaxationFactors/fields/p",
                    "relaxationFactors/equations",
                ]
            )
            fields.extend(["p", "U", "k", "omega"])
            error_types.append("numerical_instability")
            log_patterns.extend(["floating point exception", "continuity error explosion"])
            target_entries.append("severe_non_orthogonal_simple_controls")
        if action.tool_name == "set_limited_nonorthogonal_schemes":
            files.append("system/fvSchemes")
            target_entries.extend(["laplacianSchemes/default", "snGradSchemes/default"])
            error_types.append("numerical_instability")
            log_patterns.extend(["floating point exception", "continuity error explosion"])
            target_entries.append("severe_non_orthogonal_limited_schemes")
        if action.tool_name in {"set_field_relaxation_factors", "raise_field_relaxation_factors"}:
            files.append("system/fvSolution")
            target_entries.append("relaxationFactors")
            fields.extend(list((action.arguments.get("field_relaxations") or {}).keys()))
            fields.extend(list((action.arguments.get("equation_relaxations") or {}).keys()))
            error_types.append("numerical_instability")
            log_patterns.extend(["floating point exception", "continuity error explosion"])
            target_entries.append("field_specific_relaxation")
        if action.tool_name == "set_limit_velocity_startup_guard":
            files.append("constant/fvOptions")
            target_entries.append("constant/fvOptions/limitVelocityStartupGuard")
            error_types.append("numerical_instability")
            log_patterns.extend(["floating point exception", "pressureControl: p max", "limitVelocity"])
            target_entries.append("compressible_startup_velocity_guard")
        if action.tool_name == "set_transport_solver_fallback":
            files.append("system/fvSolution")
            target_entries.append("solvers/transport")
            fields.extend(str(item) for item in action.arguments.get("fields") or [])
            error_types.append("numerical_instability")
            log_patterns.extend(["smoothSolver", "No Iterations 1000", "floating point exception"])
            target_entries.append("transport_solver_fallback")
        if action.tool_name == "set_internal_field_from_boundary_value":
            field_name = str(action.arguments.get("field_name") or "U")
            patch_name = str(action.arguments.get("patch_name") or "")
            files.append(f"0/{field_name}")
            fields.append(field_name)
            target_entries.append(f"0/{field_name}/internalField")
            if patch_name:
                target_entries.append(f"boundaryField/{patch_name}/value")
            error_types.append("numerical_instability")
            log_patterns.extend(["floating point exception", "continuity error explosion"])
            target_entries.append("inlet_velocity_initial_jump")
        if action.tool_name == "create_field_file" and action.arguments.get("field_name"):
            field_name = str(action.arguments["field_name"])
            fields.append(field_name)
            target_entries.append(field_name)
        if action.tool_name in {"patch_dictionary_block", "patch_dictionary_entry", "remove_control_dict_functions", "remove_dictionary_block"}:
            entry = str(action.arguments.get("block_name") or action.arguments.get("key") or "")
            if entry:
                target_entries.append(entry)
            if str(action.arguments.get("relative_path") or "") == "system/fvSolution" and entry.startswith("solvers/"):
                fields.append(entry.split("/", 1)[1])
    return {
        "error_types": sorted(set(error_types)),
        "files": sorted(set(files)),
        "target_entries": sorted(set(target_entries)),
        "fields": sorted(set(fields)),
        "log_patterns": sorted(set(log_patterns)),
        "tools": sorted({action.tool_name for action in actions}),
        "mesh_features": sorted(set(_mesh_features_from_segment(segment))),
        "mesh_conditions": sorted(set(_mesh_conditions_from_segment(segment))),
        "task_tags": sorted(set(_task_tags_from_segment(segment))),
    }


def _setup_retrieval_keys_from_segment(segment: TraceSegment, actions: list[MCPAction]) -> dict[str, object]:
    intent = (segment.trigger.get("intent") or {}) if isinstance(segment.trigger, dict) else {}
    return {
        "task_tags": sorted(set(intent.get("physics_tags", []) + ["setup", "openfoam_case"])),
        "solvers": sorted({intent.get("solver_hint")} - {None}),
        "files": sorted(
            {
                str(path)
                for path in segment.evidence.get("generated_or_modified_files", [])
                if path
            }
        ),
        "tools": sorted({action.tool_name for action in actions}),
    }


def _mechanism_from_keys(keys: dict[str, object]) -> dict[str, object]:
    return {
        "name": _slug_from_keys(keys),
        "target_entries": list(keys.get("target_entries", [])) if isinstance(keys.get("target_entries"), list) else [],
        "fields": list(keys.get("fields", [])) if isinstance(keys.get("fields"), list) else [],
        "solvers": list(keys.get("solvers", [])) if isinstance(keys.get("solvers"), list) else [],
        "equation_families": list(keys.get("equation_families", [])) if isinstance(keys.get("equation_families"), list) else [],
        "matrix_types": list(keys.get("matrix_types", [])) if isinstance(keys.get("matrix_types"), list) else [],
        "mesh_features": list(keys.get("mesh_features", [])) if isinstance(keys.get("mesh_features"), list) else [],
        "error_types": list(keys.get("error_types", [])) if isinstance(keys.get("error_types"), list) else [],
        "log_patterns": list(keys.get("log_patterns", [])) if isinstance(keys.get("log_patterns"), list) else [],
    }


def _mesh_features_from_segment(segment: TraceSegment) -> list[str]:
    text = str(
        {
            "trigger": segment.trigger,
            "evidence": segment.evidence,
            "actions": [a.tool_name for a in segment.actions],
            "results": [result.artifacts for result in segment.results],
        }
    ).lower()
    features = []
    if "high_non_orthogonality" in text or "non-orthogonal" in text or "non_orthogonal" in text:
        features.append("high_non_orthogonality")
    if "severe" in text and ("non-orthogonal" in text or "non_orthogonal" in text):
        features.append("severe_non_orthogonality")
    return features


def _mesh_conditions_from_segment(segment: TraceSegment) -> list[str]:
    conditions = []
    text = str({"trigger": segment.trigger, "evidence": segment.evidence, "results": [result.artifacts for result in segment.results]}).lower()
    if "max_non_orthogonality" in text or "max non-orthogonality" in text:
        conditions.append("checkMesh:max_non_orthogonality>=80")
    return conditions


def _task_tags_from_segment(segment: TraceSegment) -> list[str]:
    tags = []
    if any(
        action.tool_name
        in {
            "set_simple_numerical_stabilization",
            "set_field_relaxation_factors",
            "raise_field_relaxation_factors",
            "set_limit_velocity_startup_guard",
            "set_limited_nonorthogonal_schemes",
            "set_internal_field_from_boundary_value",
            "set_transport_solver_fallback",
        }
        for action in segment.actions
    ):
        tags.extend(["numerical_stability", "bounded_mcp_repair"])
    return tags


def _is_structural_dictionary_patch(keys: dict[str, object], actions: list[MCPAction]) -> bool:
    structural_errors = {
        "dictionary_parse_error",
        "dictionary_text_encoding_risk",
        "dictionary_redundant_nested_block",
        "dictionary_block_path_literal",
    }
    action_tools = {action.tool_name for action in actions}
    return bool(set(keys.get("error_types") or []) & structural_errors) and action_tools <= {
        "patch_dictionary_entry",
        "patch_dictionary_block",
        "remove_control_dict_functions",
        "remove_dictionary_block",
    }


def _slug_from_keys(keys: dict[str, object]) -> str:
    error_types = keys.get("error_types") or ["generic"]
    first = str(list(error_types)[0]) if not isinstance(error_types, str) else error_types
    return "".join(char if char.isalnum() else "_" for char in first.lower()).strip("_") or "generic"


def _slug_from_setup_keys(keys: dict[str, object]) -> str:
    solvers = keys.get("solvers") or ["generic"]
    first = str(list(solvers)[0]) if not isinstance(solvers, str) else solvers
    return "".join(char if char.isalnum() else "_" for char in first.lower()).strip("_") or "generic"


def _is_reusable_tool(tool_name: str) -> bool:
    return tool_name not in {"run_openfoam_solver"}


def _normalize_case_file_signal(value: str) -> str:
    normalized = value.replace("\\", "/").strip().strip('"')
    for marker in ("system/", "constant/", "0/"):
        if normalized.startswith(marker):
            return normalized.split(" at line ", 1)[0]
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in normalized:
            return normalized[normalized.index(marker) + 1 :].split(" at line ", 1)[0]
    return normalized


def _normalize_log_pattern(value: str) -> str:
    normalized = value.replace("\\", "/")
    for match in re.findall(r'(/[^\s"]+/(?:system|constant|0)/[^\s"]+)', normalized):
        normalized = normalized.replace(match, _normalize_case_file_signal(match))
    return normalized


def _fields_from_signature(signature: dict[str, object]) -> list[str]:
    text = str(signature)
    fields: set[str] = set()
    for item in signature.get("mentioned_files", []) if isinstance(signature.get("mentioned_files"), list) else []:
        file_name = _normalize_case_file_signal(str(item))
        if file_name.startswith("0/"):
            fields.add(file_name.split("/", 1)[1])
    for pattern in (
        r"Entry ['\"]([A-Za-z_][A-Za-z0-9_]*)['\"] not found",
        r"Solving for ([A-Za-z_][A-Za-z0-9_]*)",
        r"solvers/([A-Za-z_][A-Za-z0-9_]*)",
    ):
        fields.update(match.group(1) for match in re.finditer(pattern, text))
    return sorted(fields)


def _target_entries_from_signature(signature: dict[str, object]) -> list[str]:
    text = str(signature)
    entries: set[str] = set()
    if "fvSolution/solvers" in text or "system/fvSolution" in text:
        for field in _fields_from_signature(signature):
            entries.add(f"solvers/{field}")
    return sorted(entries)
