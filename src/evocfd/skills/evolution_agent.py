from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from evocfd.contracts import MCPAction, Skill, SkillProposal, WorkflowTrace
from evocfd.mcp_server.schemas import OPENFOAM_MCP_TOOLS

from .segmentation import REPAIR_MODIFICATION_TOOLS, TraceSegment
from .scope_policy import hard_filters_for_scope, normalize_risk, normalize_scope
from .taxonomy import ALLOWED_SKILL_OBJECTS, ALLOWED_SKILL_STAGES, classify_object_from_keys, classify_object_from_segment

MAX_EVOLUTION_LIST_ITEMS = 8
MAX_EVOLUTION_STRING_CHARS = 800
MAX_EVOLUTION_DICT_ITEMS = 80

REQUIRED_SKILL_MD_SECTIONS = (
    "Purpose",
    "Typical Symptoms",
    "Diagnostic Checklist",
    "Relevant Files",
    "Allowed Modification Scope",
    "Forbidden Actions",
    "MCP Tool Guidance",
    "Repair/Setup Plan Requirements",
    "Validation Requirements",
    "Evidence And Limits",
)

SKILL_MD_SECTION_ALIASES = {
    "repair plan requirements": "Repair/Setup Plan Requirements",
    "setup plan requirements": "Repair/Setup Plan Requirements",
    "repair requirements": "Repair/Setup Plan Requirements",
    "setup requirements": "Repair/Setup Plan Requirements",
    "repair plan": "Repair/Setup Plan Requirements",
    "setup plan": "Repair/Setup Plan Requirements",
    "evidence and limitations": "Evidence And Limits",
    "evidence & limits": "Evidence And Limits",
    "mcp guidance": "MCP Tool Guidance",
}

MOJIBAKE_REPLACEMENTS = {
    "\u9225?": "-",
    "\u9225\u6178": "d",
    "\u9225\u6187": "s",
    "\u9225\u6186": "r",
    "\u9225\u6183": "o",
    "\u9225\u6172": "r",
    "\u9225\u6174": "b",
    "\u9225\u6187tate": "state",
    "\u9225\u6186un": "run",
    "\u9225\u6183ption": "option",
    "\u9225?": "-",
    "\u9225\u6a9a": "'s",
    "\u9225\u6a9b": "n't",
    "\u9225\u6de7": "P",
    "\u63b3": " deg",
    "°": " deg",
}


class JsonChatClient(Protocol):
    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> dict[str, Any]: ...


SYSTEM_PROMPT = """You are the EvoCFD Skill Evolution Agent.
You read one successful trace segment from a CFD workflow and propose one reusable skill only when the evidence supports it.
Return only JSON matching:
{
  "propose": true,
  "reason": "why this segment is or is not reusable",
  "stage": "setup or repair",
  "object": "one fixed object family",
  "scope": {
    "level": "openfoam_structural | solver_family | physics_family | case_pattern | exact_signature",
    "confidence": "high | medium | low",
    "generalization_basis": [],
    "required_context": {"solvers": [], "files": [], "target_entries": [], "physics_tags": [], "error_types": [], "log_patterns": []},
    "disallowed_context": {"solvers": [], "files": [], "target_entries": [], "physics_tags": [], "error_types": []}
  },
  "risk": {
    "level": "low | medium | high",
    "mutation_type": "validate_only | diagnostic_guidance | add_missing_structure | patch_dictionary_entry | change_solver_controls | change_physics_model",
    "can_modify_case": true,
    "requires_llm_confirmation": true
  },
  "mechanism": {
    "name": "short mechanism name",
    "summary": "what reusable mechanism was learned",
    "operation_kind": "one atomic operation kind such as add_entry, patch_entry, remove_block, write_file, disable_function_object, reconcile_boundary",
    "primary_target_entry": "one primary dictionary path or field target",
    "failure_signature": {
      "error_type": "one concrete error type",
      "log_pattern": "one exact observable log/static marker",
      "file": "one primary case-relative failure file",
      "dictionary_path": "one primary dictionary path when observable",
      "solver": "one solver when observable"
    },
    "target_entries": [],
    "fields": [],
    "solvers": [],
    "equation_families": [],
    "matrix_types": [],
    "mesh_features": [],
    "error_types": [],
    "log_patterns": []
  },
  "skill": {
    "skill_id_slug": "short lowercase slug",
    "skill_type": "setup or repair",
    "intent": "reusable CFD skill intent",
    "skill_mode": "guidance or macro_tool_plan",
    "retrieval_keys": {
      "error_types": [],
      "files": [],
      "target_entries": [],
      "fields": [],
      "log_patterns": [],
      "solvers": [],
      "equation_families": [],
      "matrix_types": [],
      "mesh_features": [],
      "physics_tags": [],
      "task_tags": [],
      "mesh_conditions": []
    },
    "policy": {
      "apply_when": [],
      "avoid_when": [],
      "required_evidence": [],
      "anti_conditions": [],
      "required_error_types": [],
      "allowed_tools": [],
      "required_tools": [],
      "fallback": {"if_uncertain": "skip_or_ask", "if_repair_fails": "continue_without_skill"}
    },
    "preconditions": [],
    "forbidden_actions": [],
    "tool_plan": [
      {"tool_name": "MCP tool name", "arguments": {"case_path": "${case_path}"}}
    ],
    "validation_protocol": [],
    "skill_md": "complete markdown skill document"
  }
}
Rules:
- Propose false if the segment is not reusable or lacks observable evidence.
- Do not create universal, global, or basic-workflow skills from traces. If the useful lesson is a general OpenFOAM workflow, syntax, diagnostic protocol, validation protocol, or tool-use guideline that should apply to all cases, return propose=false and start reason with "basic_guideline_candidate:".
- Do not invent tools. Use only the provided MCP tools.
- stage must be one of: setup, repair, validation, postprocessing, workflow.
- object must be one of: system_controlDict, system_fvSolution, system_fvSchemes, zero_field_files, boundary_mapping, constant_transport, constant_turbulence, mesh_metadata, case_structure, solver_execution, numerical_stability.
- The object must match the primary OpenFOAM file/evidence family. Do not put fvSolution mechanisms under case_structure.
- Prefer guidance skills when values must be inferred from the current user requirement, mesh boundary, or reference case.
- Use macro_tool_plan only when the action is safe to replay and all concrete values are justified by the segment evidence.
- Runtime numerical failures such as floating_point_exception, NaN, wrong token 'nan', and progressing timeouts are symptoms. Extract guidance skills for their diagnosis/validation protocol; do not extract macro tool plans from them unless a separate concrete file inconsistency is proven by the segment, or unless the segment uses set_internal_field_from_boundary_value with direct inlet_velocity_initial_jump evidence from existing 0/<field> values. Numerical stabilization choices such as relaxation factors or limited schemes must remain guidance, not replayable macro actions.
- Guidance skills should teach the agent what evidence to inspect, which MCP tools are safe to call, what edits are allowed after evidence is found, and when to skip instead of guessing.
- If a guidance skill allows write-capable tools such as patch_dictionary_entry, patch_dictionary_block, write_openfoam_file, create_field_file, reconcile_boundary_fields, or teaches explicit edit steps in skill_md, risk.can_modify_case must be true. Use can_modify_case=false only for diagnostic/validation guidance with no case-modifying tools or edit instructions.
- Macro tool plans must be conservative, minimal, and include validate_case_static when allowed.
- Setup macro tool plans that modify a case must include validate_case_static. If the evidence does not justify an executable validation action, output a guidance skill instead.
- Do not use placeholder retrieval keys such as 0/*, 0/<field>, <field>, <patch>, or 0/<field>/boundaryField/<patch>. Use the concrete source file, field, patch, and dictionary path from the trace, or propose false.
- Classify every candidate with the finest observable coordinates supported by evidence: files, target_entries, fields, solvers, equation_families, matrix_types, mesh_features, physics_tags, task_tags, and log_patterns.
- Classify every candidate with explicit non-universal scope and risk. Use openfoam_structural for cross-solver file/dictionary/field-structure lessons that still need file or target overlap. Use solver_family, physics_family, case_pattern, or exact_signature for solver controls, physical-model behavior, boundary-condition semantics, turbulence, thermo, wave, cavitation, combustion, multiphase, and numerical-control repairs.
- For openfoam_structural skills, do not put source-case solvers or physics_tags in retrieval_keys or scope.required_context. Put them only in Evidence And Limits as provenance. If a solver or physics condition is required for safe use, choose solver_family, physics_family, case_pattern, or exact_signature and require the corresponding overlap filter.
- Never claim a generated skill is universal. If the lesson is global, return propose=false with reason "basic_guideline_candidate: ...".
- If risk.can_modify_case is true, choose the narrowest evidence-supported non-universal scope.
- A macro_tool_plan encodes fixed actions; if it is reusable, choose the narrowest evidence-supported non-universal scope, otherwise convert it to guidance with an empty tool_plan or return propose=false.
- Repair skills default to exact_signature unless the trace proves a broader solver_family or physics_family rule.
- Set risk.mutation_type honestly. Changes to fvSolution, fvSchemes, PIMPLE, PISO, SIMPLE, Co controls, turbulence, thermo, waves, cavitation, combustion, or multiphase model semantics are not low-risk universal skills.
- Do not propose broad file-family skills such as "repair fvSolution" without target_entries and field/equation/matrix conditions.
- Generate atomic skills. One proposed skill must represent exactly one reusable failure signature and one operation mechanism.
- If a segment fixed multiple independent entries, files, fields, patches, solver blocks, or mechanisms, propose the single best-supported atomic skill and state in reason that the remaining operations require separate skills.
- If a useful lesson spans many 0/ field files or many independent fields, do not create one mutating macro over all fields. Either choose one concrete representative field/file from the trace and make a field-specific skill, or convert the lesson to guidance with an empty tool_plan that teaches the diagnostic protocol and says concrete per-field edits require separate skills.
- Exception: a case-level boundary reconciliation skill may cover multiple concrete 0/<field> files only when the single operation is reconcile_boundary_fields for the shared boundaryField mesh-coverage invariant. It must be openfoam_structural, not universal; risk.mutation_type must be add_missing_structure or reconcile_boundary; risk.can_modify_case may be true; retrieval_keys.files must enumerate the concrete 0/<field> files from the trace, target_entries must be exactly boundaryField, fields must match those files, hard_filters must require file and target overlap, and the tool_plan must only reconcile_boundary_fields followed by validate_case_static when executable.
- Do not bundle adjacent repairs such as p/U/k/epsilon solver entries, PIMPLE reference entries plus solver Final entries, function-object removal plus boundary reconciliation, or gravity file creation plus fvSolution repair into one skill.
- Missing system/fvSolution/solvers/*Final entries are separate atomic solver-entry skills. Do not merge them into a PIMPLE/PISO/SIMPLE algorithm-block skill, and do not merge pFinal, UFinal, kFinal, and epsilonFinal unless the same wildcard entry is the directly observed mechanism.
- phase_mean_velocity_zero_alpha_risk is a distinct 0/U boundary-condition repair skill. It must require the exact outletPhaseMeanVelocity patch, alpha field name, and uniformly zero alpha evidence; it must not apply to ordinary outlet, inletOutlet, or nonzero phase-fraction cases.
- mechanism.operation_kind and mechanism.primary_target_entry must describe the one mutation family that this skill is allowed to teach.
- If mechanism.primary_target_entry or the allowed operation mentions a dictionary entry/path such as boundaryField, functions, PIMPLE, SIMPLE, solvers/<field>, divSchemes, laplacianSchemes, maxCo, maxAlphaCo, or constant/g, include that concrete value in skill.retrieval_keys.target_entries unless it is a case-relative file path that belongs in files.
- Do not set hard_filters.require_target_entry_overlap to true unless skill.retrieval_keys.target_entries is non-empty. Do not set hard_filters.require_solver_overlap to true unless skill.retrieval_keys.solvers is non-empty.
- mechanism.failure_signature must contain one primary error type/log marker/file/path/solver when observable; use arrays in retrieval_keys only for aliases of the same signature, not for unrelated triggers.
- policy.required_evidence must list exact local evidence required before the skill may be shown or adopted, such as the concrete file, dictionary path, log marker, field, solver, or user-requested physics mode.
- policy.anti_conditions must list close but unsafe contexts where this skill must be hidden, such as solvers/<field>Final when the skill targets PIMPLE, RAS/LES when a setup skill converts to laminar, or p vs p_rgh field-family mismatch.
- Use plain ASCII only in skill_md, especially punctuation. Do not output curly quotes, en dashes, em dashes, degree symbols, replacement characters, or mojibake sequences such as \u9225, \u6a9a, \u95b3, \u93ba, \u59be, \xc2, \xc3, or \u63b3. Use ASCII "'", "\"", "-", and write "degree" or "deg" instead.
- Do not invent numerical validation thresholds. If the source segment only proves solver completion, require End/no FPE and report residual/continuity evidence; do not claim a specific continuity-error bound unless it appears in the post-repair evidence.
- For system/fvSolution skills, retrieval_keys must include target_entries and at least one of fields, equation_families, or matrix_types.
- Exception: structural dictionary repairs for dictionary_text_encoding_risk, dictionary_redundant_nested_block, dictionary_block_path_literal, or parser-level dictionary_parse_error should be classified with task_tags including structural_dictionary_repair; these do not need fields/equation_families/matrix_types, but they must include the concrete error type, affected file, and evidence-bounded dictionary path or block when observable.
- For system/fvSchemes skills, retrieval_keys must include the target scheme block or entry in target_entries.
- For 0/* field skills, retrieval_keys must include fields and mesh evidence when concrete patch names are involved.
- Split skills by solver application, field, matrix family, and mesh feature. For example, scalarTransportFoam T asymmetric solver repair is a different skill from simpleFoam p/U missing solvers and from implicit AMI p bad-cast fallback.
- For setup skills, prefer guidance unless the segment contains concrete reference-derived file writes that are safe to replay.
- Setup retrieval keys must include setup_openfoam_case, relevant solvers, physics tags, task tags, mesh conditions, and case-relative files touched by setup.
- Setup skills must not hardcode user-specific physical values unless Evidence And Limits states when those values are safe.
- Missing include repairs in system/controlDict are usually guidance skills, not macro skills, because replacing an entire functions block can discard user-defined function objects.
- Never encode absolute case paths in retrieval keys, skill text, or tool arguments; use case-relative paths such as system/fvSolution or 0/U.
- Do not edit protected mesh files.
- For missing field repair, require mesh patch evidence or make the skill guidance-only.
- For guidance skills, leave tool_plan empty. Put allowed diagnostic and modification tools in policy.allowed_tools and describe the evidence-gated plan in skill_md.
- Tool/API protocol lessons and all other globally applicable lessons are basic guideline candidates, not evolved skills. Return propose=false with reason "basic_guideline_candidate: ..." unless the trace supports a narrower non-universal scope.
- skill_md must include sections: Purpose, Typical Symptoms, Diagnostic Checklist, Relevant Files, Allowed Modification Scope, Forbidden Actions, MCP Tool Guidance, Repair/Setup Plan Requirements, Validation Requirements, Evidence And Limits.
"""


REFINEMENT_PROMPT = SYSTEM_PROMPT + """

You are revising a candidate skill that failed the EvoCFD quality gate.
Use the quality_gate_feedback exactly:
- Fix only issues supported by the original trace segment and candidate evidence.
- Prefer narrowing scope, adding required retrieval keys, adding hard evidence requirements, or changing an unsafe macro into guidance.
- Do not invent files, target entries, fields, patches, solvers, error types, log patterns, physical values, or tools that are absent from the trace/candidate evidence.
- If the candidate cannot be repaired without inventing evidence, return {"propose": false, "reason": "..."}.
- If quality feedback says generated_universal_skill_forbidden, either narrow the skill to an evidence-supported non-universal scope, or return {"propose": false, "reason": "basic_guideline_candidate: ..."} when the lesson is truly global.
- If policy.scope.required_context has evidence that is missing from skill.retrieval_keys, copy only the evidence-supported values into retrieval_keys.
- If hard_filters.require_target_entry_overlap is true, skill.retrieval_keys.target_entries must be non-empty and must contain the evidence-supported dictionary path or entry (for boundary reconciliation, include boundaryField or the concrete boundaryField/<patch> path).
- If a candidate declares universal scope, narrow it to the finest supported non-universal scope or return propose=false with reason "basic_guideline_candidate: ...".
- If a candidate declares universal scope and has a macro_tool_plan, narrow it to the finest supported non-universal scope or return propose=false.
- A case-modifying macro must key on concrete case-relative files in skill.retrieval_keys.files.
- A setup macro that modifies a case must include validate_case_static, setup task tags, concrete files, and appropriate scope hard filters.
- If quality feedback says multiple primary files or multiple independent fields, revise by selecting one concrete representative file/field from the original trace, or convert to guidance with an empty tool_plan. Do not keep all fields in retrieval_keys for a mutating macro unless the feedback and evidence support the narrow case-level boundary reconciliation exception: reconcile_boundary_fields over concrete 0/<field> files, target_entries exactly boundaryField, openfoam_structural scope, and no other bundled operation.
- If quality feedback says universal scope has specific context, narrow scope to solver_family, physics_family, case_pattern, or exact_signature when evidence supports it. If the lesson is global/basic, return propose=false with reason "basic_guideline_candidate: ...".
- If quality feedback says openfoam_structural scope has solver or physics context, either remove source-case solver/physics values from required_context and retrieval_keys and keep them only in Evidence And Limits, or narrow scope to solver_family, physics_family, case_pattern, or exact_signature with matching hard_filters.
- If quality feedback says can_modify_case is false despite modification guidance, either set risk.can_modify_case=true and use a non-universal evidence-supported scope with overlap filters, or remove all write-capable tools and edit instructions so the skill is diagnostic/validation-only.
- If quality feedback says risk metadata is missing, explicitly set policy.risk.level, policy.risk.mutation_type, and policy.risk.can_modify_case. Do not rely on inferred defaults.
- If quality feedback says a modifying skill requires can_modify_case=true, set policy.risk.can_modify_case=true only when the original trace evidence supports write-capable tools or concrete edit guidance; otherwise remove write-capable tools and edit steps.
- If quality feedback says a mutating macro_tool_plan is underspecified, either convert it to guidance with an empty tool_plan, or keep macro_tool_plan only with concrete retrieval_keys.files, retrieval_keys.target_entries, non-universal scope, policy.risk.can_modify_case=true, a non-diagnostic mutation_type, and hard_filters requiring file and target-entry overlap. Add solver overlap when solver-specific evidence is used.
- If quality feedback says skill_md_mojibake or skill_md_non_ascii_punctuation, rewrite the entire skill_md with plain ASCII punctuation. Do not only replace the visible marker; remove all curly quotes, special dashes, degree symbols, and broken sequences.
- Do not weaken the quality gate by changing skill text only; the structured skill.retrieval_keys, scope, risk, policy, and tool_plan must be consistent.
Return the same JSON schema as the original extraction prompt.
"""


class SkillEvolutionAgent:
    def __init__(self, client: JsonChatClient) -> None:
        self.client = client

    def propose_from_segment(
        self,
        *,
        trace: WorkflowTrace,
        segment: TraceSegment,
    ) -> SkillProposal | None:
        payload = {
            "trace": _trace_summary(trace),
            "segment": _segment_payload(segment),
            "available_mcp_tools": _available_tools_for_segment(segment),
            "output_notes": {
                "case_path_placeholder": "${case_path}",
                "expected_skill_types": ["setup", "repair"],
                "candidate_must_be_replayable_when_skill_mode_is_macro_tool_plan": True,
            },
        }
        raw = self.client.chat_json(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            temperature=0.0,
        )
        return proposal_from_agent_response(raw, trace=trace, segment=segment)

    def revise_from_quality_feedback(
        self,
        *,
        trace: WorkflowTrace,
        segment: TraceSegment,
        proposal: SkillProposal,
        quality_gate_feedback: list[dict[str, Any]],
        revision_index: int,
    ) -> SkillProposal | None:
        payload = {
            "trace": _trace_summary(trace),
            "segment": _segment_payload(segment),
            "available_mcp_tools": _available_tools_for_segment(segment),
            "original_candidate": _proposal_payload_for_revision(proposal),
            "quality_gate_feedback": quality_gate_feedback,
            "revision_index": revision_index,
            "output_notes": {
                "case_path_placeholder": "${case_path}",
                "expected_skill_types": ["setup", "repair"],
                "must_repair_structured_fields_not_only_skill_md": True,
            },
        }
        raw = self.client.chat_json(
            [
                {"role": "system", "content": REFINEMENT_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            temperature=0.0,
        )
        revised = proposal_from_agent_response(raw, trace=trace, segment=segment)
        if revised is None:
            return None
        revised.source_evidence["extraction_method"] = "skill_evolution_agent_quality_feedback_revision"
        revised.source_evidence["parent_proposal_id"] = proposal.proposal_id
        revised.source_evidence["revision_index"] = revision_index
        revised.source_evidence["quality_gate_feedback"] = quality_gate_feedback
        revised.candidate_skill.history.append(
            {
                "type": "revised_by_quality_gate_feedback",
                "trace_id": trace.trace_id,
                "segment_id": segment.segment_id,
                "parent_proposal_id": proposal.proposal_id,
                "revision_index": revision_index,
            }
        )
        return revised


def proposal_from_agent_response(
    raw: dict[str, Any],
    *,
    trace: WorkflowTrace,
    segment: TraceSegment,
) -> SkillProposal | None:
    if not raw.get("propose", True):
        return None
    skill_payload = raw.get("skill")
    if not isinstance(skill_payload, dict):
        raise ValueError("Skill Evolution Agent response must contain object field 'skill'.")

    skill_type = str(skill_payload.get("skill_type") or segment.segment_type)
    if skill_type not in {"setup", "repair", "validation", "postprocessing", "workflow"}:
        raise ValueError(f"Skill Evolution Agent returned unsupported skill_type: {skill_type}")
    if skill_type != segment.segment_type and segment.segment_type in {"setup", "repair"}:
        skill_type = segment.segment_type

    raw_stage = str(raw.get("stage") or skill_payload.get("stage") or skill_type)
    if raw_stage not in ALLOWED_SKILL_STAGES:
        raw_stage = skill_type
    mode = str(skill_payload.get("skill_mode") or "guidance")
    if _segment_requires_guidance(segment):
        mode = "guidance"
    mechanism = _mechanism_from_agent_payload(raw, skill_payload)
    slug = _slugify(str(skill_payload.get("skill_id_slug") or mechanism.get("name") or raw.get("reason") or skill_type))
    skill_id = f"{skill_type}_{slug}_{uuid4().hex[:6]}"
    actions = [] if mode != "macro_tool_plan" else _actions_from_agent_payload(skill_payload.get("tool_plan", []), segment=segment)
    if mode == "macro_tool_plan":
        if not actions:
            mode = "guidance"
        elif skill_type == "setup" and any(action.tool_name in REPAIR_MODIFICATION_TOOLS for action in actions):
            if not any(action.tool_name == "validate_case_static" for action in actions):
                actions.append(
                    MCPAction(
                        action_id="agent-skill:auto-validate-case-static",
                        tool_name="validate_case_static",
                        arguments={"case_path": "${case_path}"},
                    )
                )
    agent_retrieval_keys = _retrieval_keys_from_agent_payload(skill_payload)
    mechanism_retrieval_keys = _retrieval_keys_from_mechanism(mechanism)
    segment_evidence_keys = _evidence_retrieval_keys_from_segment(segment)
    retrieval_keys = _merge_retrieval_keys(agent_retrieval_keys, mechanism_retrieval_keys)
    retrieval_keys = _merge_retrieval_keys(
        retrieval_keys,
        _context_retrieval_keys_from_segment(segment_evidence_keys, retrieval_keys, mechanism),
    )
    retrieval_keys = _merge_retrieval_keys(retrieval_keys, _retrieval_keys_from_actions(actions))
    retrieval_keys = _sanitize_retrieval_keys_for_segment(retrieval_keys, segment)
    policy = _policy_from_agent_payload(skill_payload, actions=actions, mode=mode, retrieval_keys=retrieval_keys)
    policy["mechanism"] = mechanism
    if not policy.get("required_evidence"):
        policy["required_evidence"] = _required_evidence_from_mechanism(mechanism, retrieval_keys)
    if not policy.get("anti_conditions"):
        policy["anti_conditions"] = _anti_conditions_from_mechanism(mechanism, retrieval_keys, skill_type=skill_type)
    object_family = str(raw.get("object") or skill_payload.get("object") or classify_object_from_keys(retrieval_keys))
    if object_family not in ALLOWED_SKILL_OBJECTS:
        object_family = classify_object_from_segment(segment)
    risk = normalize_risk(
        raw.get("risk") or skill_payload.get("risk"),
        skill_type=skill_type,
        retrieval_keys=retrieval_keys,
        policy=policy,
        tool_plan=actions,
    )
    policy["risk"] = risk
    scope = normalize_scope(
        raw.get("scope") or skill_payload.get("scope"),
        skill_type=skill_type,
        retrieval_keys=retrieval_keys,
        policy=policy,
        tool_plan=actions,
    )
    policy["scope"] = scope
    retrieval_keys["scope_level"] = scope["level"]
    retrieval_keys["hard_filters"] = hard_filters_for_scope(scope, risk, skill_type=skill_type)

    candidate = Skill(
        skill_id=skill_id,
        skill_type=skill_type,  # type: ignore[arg-type]
        intent=str(skill_payload.get("intent") or raw.get("reason") or "Reusable EvoCFD skill."),
        retrieval_keys=retrieval_keys,
        policy=policy,
        preconditions=[str(item) for item in skill_payload.get("preconditions", [])],
        forbidden_actions=_forbidden_actions_from_agent_payload(skill_payload),
        tool_plan=actions,
        validation_protocol=_validation_protocol_from_agent_payload(skill_payload, actions=actions),
        history=[
            {
                "type": "proposed_by_skill_evolution_agent",
                "trace_id": trace.trace_id,
                "segment_id": segment.segment_id,
                "skill_mode": mode,
            }
        ],
    )
    semantic_doc = _normalize_skill_md(str(skill_payload.get("skill_md") or "").strip())
    if mode == "macro_tool_plan" and _is_bounded_numerical_stability_segment(segment):
        semantic_doc = _sanitize_runtime_numerical_skill_md(semantic_doc)
    return SkillProposal(
        proposal_id=f"proposal-{candidate.skill_id}-{uuid4().hex[:8]}",
        source_trace_ids=[trace.trace_id],
        candidate_skill=candidate,
        source_evidence={
            "case_id": trace.case_id,
            "segment_id": segment.segment_id,
            "segment_type": segment.segment_type,
            "segment_outcome": segment.outcome,
            "extraction_method": "skill_evolution_agent",
            "skill_mode": mode,
            "stage": raw_stage,
            "object": object_family,
            "scope": scope,
            "risk": risk,
            "mechanism": mechanism,
            "agent_reason": str(raw.get("reason", "")),
            "semantic_doc": semantic_doc,
            "source_action_count": len(segment.actions),
            "source_result_count": len(segment.results),
            "normalized_evidence_keys": _evidence_retrieval_keys_from_segment(segment),
        },
    )


def _proposal_payload_for_revision(proposal: SkillProposal) -> dict[str, Any]:
    payload = proposal.model_dump(mode="json")
    skill = payload.get("candidate_skill")
    if isinstance(skill, dict) and "history" in skill:
        skill["history"] = skill.get("history", [])[-4:]
    return payload


def _normalize_skill_md(markdown: str) -> str:
    """Normalize agent-authored skill docs without changing the candidate semantics."""

    text = markdown.replace("\r\n", "\n").replace("\r", "\n")
    for bad, good in MOJIBAKE_REPLACEMENTS.items():
        text = text.replace(bad, good)
    for bad, good in {
        "\u9225\u6178": "-d",
        "\u9225\u617a": "-f",
        "\u9225?": "-",
        "\u9225": "'",
    }.items():
        text = text.replace(bad, good)

    canonical_by_lower = {section.lower(): section for section in REQUIRED_SKILL_MD_SECTIONS}
    seen: set[str] = set()
    lines: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^\s*#{1,6}\s+(.+?)\s*$", line)
        if not match:
            lines.append(line)
            continue
        heading = re.sub(r"[*_`]+", "", match.group(1)).strip()
        key = heading.lower()
        canonical = canonical_by_lower.get(key) or SKILL_MD_SECTION_ALIASES.get(key)
        if canonical:
            seen.add(canonical)
            lines.append(f"## {canonical}")
        else:
            lines.append(line)

    normalized = "\n".join(lines).strip()
    missing = [section for section in REQUIRED_SKILL_MD_SECTIONS if section not in seen and f"## {section}" not in normalized]
    if missing:
        additions = []
        for section in missing:
            additions.append(
                f"## {section}\n"
                "Not explicitly provided by the Skill Evolution Agent; use the structured policy, retrieval keys, "
                "tool plan, and source trace evidence before applying this candidate."
            )
        normalized = (normalized + "\n\n" + "\n\n".join(additions)).strip()
    return normalized


def _sanitize_runtime_numerical_skill_md(markdown: str) -> str:
    lines = []
    for line in markdown.splitlines():
        lower = line.lower()
        if "continuity" in lower and re.search(r"(?:<|less than|below)\s*1e-\d+", lower):
            lines.append(
                "- Confirm the repaired smoke run reaches `End` without FPE; record residual and continuity histories without imposing an unverified numeric threshold."
            )
            continue
        if "achieve convergence" in lower:
            lines.append(line.replace("achieve convergence", "complete the source smoke run without FPE"))
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _trace_summary(trace: WorkflowTrace) -> dict[str, Any]:
    return {
        "trace_id": trace.trace_id,
        "case_id": trace.case_id,
        "intent": trace.intent.model_dump(mode="json") if trace.intent else None,
        "finding_count": len(trace.findings),
        "execution_result_count": len(trace.execution_results),
        "repair_plan_count": len(trace.repair_plans),
        "workflow_events": [_compact_workflow_event(event) for event in trace.workflow_events[-8:]],
        "skill_events": _scrub_artifacts(trace.skill_events[-8:]),
    }


def _segment_payload(segment: TraceSegment) -> dict[str, Any]:
    return {
        "segment_id": segment.segment_id,
        "segment_type": segment.segment_type,
        "start_index": segment.start_index,
        "end_index": segment.end_index,
        "trigger": _scrub_artifacts(segment.trigger),
        "outcome": segment.outcome,
        "evidence": _scrub_artifacts(segment.evidence),
        "actions": [
            {
                "action_id": action.action_id,
                "tool_name": action.tool_name,
                "arguments": _scrub_action_arguments(action.arguments),
                "preconditions": action.preconditions,
                "constraints": action.constraints,
            }
            for action in segment.actions
        ],
        "results": [
            {
                "action_id": result.action_id,
                "tool_name": result.tool_name,
                "status": result.status,
                "artifacts": _scrub_artifacts(result.artifacts),
                "diagnostics": _scrub_artifacts(result.diagnostics),
                "log": result.log[-1200:] if result.log else None,
            }
            for result in segment.results
        ],
    }


def _compact_workflow_event(event: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {
        key: event.get(key)
        for key in (
            "type",
            "status",
            "agent",
            "stage",
            "model",
            "timestamp_utc",
            "attempt",
            "solver",
            "diagnosis",
            "summary",
            "message",
        )
        if key in event
    }
    if "skill_ids" in event:
        compact["skill_ids"] = _scrub_artifacts(event.get("skill_ids"))
    if "diagnostics" in event:
        compact["diagnostics"] = _scrub_artifacts(event.get("diagnostics"))
    if "plan" in event and isinstance(event["plan"], dict):
        plan = event["plan"]
        compact["plan"] = {
            "diagnosis": plan.get("diagnosis"),
            "modifications": _scrub_artifacts(plan.get("modifications", [])),
        }
    if "packet" in event and isinstance(event["packet"], dict):
        packet = event["packet"]
        compact["packet"] = _scrub_artifacts(
            {
                "solver": packet.get("solver"),
                "failure_signature_types": packet.get("failure_signature_types"),
                "static_validation_status": packet.get("static_validation_status"),
                "available_tools": packet.get("available_tools"),
                "risk_guidance": packet.get("risk_guidance"),
            }
        )
    return _scrub_artifacts(compact)


def _available_tools_for_segment(segment: TraceSegment) -> list[dict[str, Any]]:
    allowed = set(OPENFOAM_MCP_TOOLS)
    if segment.segment_type == "repair":
        allowed = REPAIR_MODIFICATION_TOOLS | {
            "inspect_case",
            "inspect_mesh_boundary",
            "inspect_openfoam_dict",
            "read_openfoam_file",
            "validate_case_static",
            "analyze_solver_log",
            "run_openfoam_solver",
        }
    elif segment.segment_type == "setup":
        allowed = {
            "inspect_case",
            "inspect_mesh_boundary",
            "inspect_openfoam_dict",
            "read_openfoam_file",
            "write_openfoam_file",
            "patch_dictionary_entry",
            "patch_dictionary_block",
            "remove_control_dict_functions",
            "remove_dictionary_block",
            "patch_boundary_field",
            "remove_boundary_patch_entry",
            "infer_patch_roles",
            "reconcile_boundary_fields",
            "create_field_file",
            "validate_fill_scope",
            "validate_case_static",
        }
    return [
        {
            "name": name,
            "description": schema.get("description", ""),
            "required": schema.get("required", []),
        }
        for name, schema in sorted(OPENFOAM_MCP_TOOLS.items())
        if name in allowed
    ]


def _actions_from_agent_payload(payload: Any, *, segment: TraceSegment) -> list[MCPAction]:
    if not isinstance(payload, list):
        return []
    allowed_tools = {item["name"] for item in _available_tools_for_segment(segment)}
    actions: list[MCPAction] = []
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            continue
        tool_name = str(item.get("tool_name") or "")
        if tool_name not in allowed_tools:
            continue
        if tool_name in {"run_openfoam_solver", "analyze_solver_log"}:
            continue
        arguments = item.get("arguments", {})
        if not isinstance(arguments, dict):
            continue
        arguments = _normalize_agent_arguments(arguments)
        if _has_unresolved_non_case_placeholder(arguments):
            continue
        if "case_path" in OPENFOAM_MCP_TOOLS.get(tool_name, {}).get("required", []) and "case_path" not in arguments:
            arguments["case_path"] = "${case_path}"
        missing = [key for key in OPENFOAM_MCP_TOOLS.get(tool_name, {}).get("required", []) if key not in arguments]
        if missing:
            continue
        actions.append(
            MCPAction(
                action_id=f"agent-skill:{index}:{tool_name}",
                tool_name=tool_name,
                arguments=arguments,
            )
        )
    return actions


def _policy_from_agent_payload(
    payload: dict[str, Any],
    *,
    actions: list[MCPAction],
    mode: str,
    retrieval_keys: dict[str, Any],
) -> dict[str, Any]:
    raw = payload.get("policy", {})
    policy = raw if isinstance(raw, dict) else {}
    allowed_tools = set(_string_list(policy.get("allowed_tools")))
    required_tools = set(_string_list(policy.get("required_tools")))
    allowed_tools.update(action.tool_name for action in actions)
    required_tools.update(action.tool_name for action in actions if action.tool_name != "validate_case_static")
    required_error_types = set(_string_list(policy.get("required_error_types")))
    if not required_error_types:
        required_error_types.update(_specific_error_types(retrieval_keys.get("error_types", [])))
    return {
        **policy,
        "skill_mode": mode,
        "apply_when": _string_list(policy.get("apply_when")),
        "avoid_when": _string_list(policy.get("avoid_when")),
        "required_evidence": _string_list(policy.get("required_evidence")),
        "anti_conditions": _string_list(policy.get("anti_conditions")),
        "required_error_types": sorted(required_error_types),
        "allowed_tools": sorted(allowed_tools),
        "required_tools": sorted(required_tools),
        "fallback": policy.get("fallback") if isinstance(policy.get("fallback"), dict) else {
            "if_uncertain": "skip_or_ask",
            "if_repair_fails": "continue_without_skill",
        },
    }


def _retrieval_keys_from_agent_payload(payload: dict[str, Any]) -> dict[str, Any]:
    raw = payload.get("retrieval_keys", {})
    keys = raw if isinstance(raw, dict) else {}
    return {
        "error_types": _string_list(keys.get("error_types")),
        "files": [_case_relative_signal(item) for item in _string_list(keys.get("files", keys.get("affected_files")))],
        "target_entries": _string_list(keys.get("target_entries")),
        "fields": _string_list(keys.get("fields")),
        "log_patterns": [_case_relative_signal(item) for item in _string_list(keys.get("log_patterns"))],
        "solvers": _string_list(keys.get("solvers")),
        "equation_families": _string_list(keys.get("equation_families")),
        "matrix_types": _string_list(keys.get("matrix_types")),
        "mesh_features": _string_list(keys.get("mesh_features")),
        "physics_tags": _string_list(keys.get("physics_tags")),
        "task_tags": _string_list(keys.get("task_tags")),
        "mesh_conditions": _string_list(keys.get("mesh_conditions")),
    }


def _required_evidence_from_mechanism(mechanism: dict[str, Any], retrieval_keys: dict[str, Any]) -> list[str]:
    required: list[str] = []
    failure_signature = mechanism.get("failure_signature")
    failure_signature = failure_signature if isinstance(failure_signature, dict) else {}
    for key in ("error_type", "log_pattern", "file", "dictionary_path", "solver", "field"):
        value = str(failure_signature.get(key) or "").strip()
        if value:
            required.append(_case_relative_signal(value))
    primary_target = str(mechanism.get("primary_target_entry") or "").strip()
    if primary_target:
        required.append(_case_relative_signal(primary_target))
    for key in ("files", "target_entries", "fields"):
        values = _string_list(retrieval_keys.get(key))
        if len(values) == 1:
            required.append(_case_relative_signal(values[0]))
    return sorted({item for item in required if item})


def _anti_conditions_from_mechanism(
    mechanism: dict[str, Any],
    retrieval_keys: dict[str, Any],
    *,
    skill_type: str,
) -> list[str]:
    anti: set[str] = set()
    target_entries = set(_string_list(retrieval_keys.get("target_entries")))
    target_entries.add(str(mechanism.get("primary_target_entry") or ""))
    normalized_targets = {item.replace("\\", "/").strip("/") for item in target_entries if item}
    if any(item == "PIMPLE" or item.endswith("/PIMPLE") for item in normalized_targets):
        anti.update({"solvers/UFinal", "solvers/pFinal", "solvers/kFinal", "solvers/epsilonFinal", "solvers"})
    if any("wallDist" in item for item in normalized_targets):
        anti.update({"divSchemes", "laplacianSchemes", "solvers"})
    error_types = {str(item) for item in retrieval_keys.get("error_types", [])}
    if error_types & {"phase_mean_velocity_alpha_missing", "phase_mean_velocity_zero_alpha_risk"}:
        anti.update({"nonzero_alpha", "ordinary_outlet", "inletOutlet"})
    if skill_type == "setup":
        physics = {str(item).lower() for item in retrieval_keys.get("physics_tags", [])}
        if "laminar" in physics:
            anti.update({"RAS", "LES", "turbulent"})
        if "ras" in physics or "turbulent" in physics:
            anti.add("laminar")
    fields = {str(item) for item in retrieval_keys.get("fields", [])}
    if "p_rgh" in fields:
        anti.add("0/p")
    if "p" in fields:
        anti.add("0/p_rgh")
    return sorted(item for item in anti if item)


def _mechanism_from_agent_payload(raw: dict[str, Any], skill_payload: dict[str, Any]) -> dict[str, Any]:
    mechanism = raw.get("mechanism")
    if not isinstance(mechanism, dict):
        mechanism = skill_payload.get("mechanism")
    if not isinstance(mechanism, dict):
        mechanism = {}
    return {
        "name": str(mechanism.get("name") or skill_payload.get("skill_id_slug") or ""),
        "summary": str(mechanism.get("summary") or skill_payload.get("intent") or raw.get("reason") or ""),
        "operation_kind": str(mechanism.get("operation_kind") or ""),
        "primary_target_entry": str(mechanism.get("primary_target_entry") or ""),
        "failure_signature": mechanism.get("failure_signature") if isinstance(mechanism.get("failure_signature"), dict) else {},
        "target_entries": _string_list(mechanism.get("target_entries")),
        "fields": _string_list(mechanism.get("fields")),
        "solvers": _string_list(mechanism.get("solvers")),
        "equation_families": _string_list(mechanism.get("equation_families")),
        "matrix_types": _string_list(mechanism.get("matrix_types")),
        "mesh_features": _string_list(mechanism.get("mesh_features")),
        "error_types": _string_list(mechanism.get("error_types")),
        "log_patterns": _string_list(mechanism.get("log_patterns")),
    }


def _retrieval_keys_from_mechanism(mechanism: dict[str, Any]) -> dict[str, Any]:
    failure_signature = mechanism.get("failure_signature")
    failure_signature = failure_signature if isinstance(failure_signature, dict) else {}
    primary_target_entry = str(mechanism.get("primary_target_entry") or "").strip()
    signature_files = _signature_files_from_mechanism(failure_signature)
    if primary_target_entry and _looks_like_case_file_signal(primary_target_entry):
        signature_files.append(_case_relative_signal(primary_target_entry))
        primary_target_entry = ""
    signature_error_types = _string_list(failure_signature.get("error_type") or failure_signature.get("error_types"))
    signature_log_patterns = _string_list(failure_signature.get("log_pattern") or failure_signature.get("log_patterns"))
    signature_fields = _string_list(failure_signature.get("field") or failure_signature.get("fields"))
    if not signature_fields:
        signature_fields = [_field_from_case_file(item) for item in signature_files]
    return {
        "error_types": sorted(set(_string_list(mechanism.get("error_types")) + signature_error_types)),
        "files": sorted(set(item for item in signature_files if item)),
        "target_entries": sorted(set(_string_list(mechanism.get("target_entries")) + ([primary_target_entry] if primary_target_entry else []))),
        "fields": sorted(set(_string_list(mechanism.get("fields")) + [item for item in signature_fields if item])),
        "log_patterns": sorted(set(_string_list(mechanism.get("log_patterns")) + signature_log_patterns)),
        "solvers": _string_list(mechanism.get("solvers")),
        "equation_families": _string_list(mechanism.get("equation_families")),
        "matrix_types": _string_list(mechanism.get("matrix_types")),
        "mesh_features": _string_list(mechanism.get("mesh_features")),
        "physics_tags": [],
        "task_tags": [],
        "mesh_conditions": [],
    }


def _retrieval_keys_from_actions(actions: list[MCPAction]) -> dict[str, Any]:
    files: list[str] = []
    target_entries: list[str] = []
    fields: list[str] = []
    for action in actions:
        rel = _relative_path_from_action(action)
        if rel:
            files.append(rel)
            field = _field_from_case_file(rel)
            if field:
                fields.append(field)
        if action.tool_name == "patch_boundary_field":
            patch_name = str(action.arguments.get("patch_name") or "").strip()
            if patch_name and rel:
                target_entries.append(f"{rel}/boundaryField/{patch_name}")
        if action.tool_name == "reconcile_boundary_fields":
            for field_path in _string_list(action.arguments.get("field_paths")):
                file_signal = _case_relative_signal(field_path)
                if file_signal:
                    files.append(file_signal)
                    field = _field_from_case_file(file_signal)
                    if field:
                        fields.append(field)
        if action.tool_name in {"patch_dictionary_block", "patch_dictionary_entry", "remove_control_dict_functions", "remove_dictionary_block"}:
            block_name = str(action.arguments.get("block_name") or action.arguments.get("key") or "").strip()
            if action.tool_name == "remove_control_dict_functions":
                block_name = "functions"
            if block_name:
                target_entries.append(block_name)
                if str(action.arguments.get("relative_path") or "").replace("\\", "/") == "system/fvSolution" and block_name.startswith("solvers/"):
                    fields.append(block_name.split("/", 1)[1])
        if action.tool_name == "create_field_file" and action.arguments.get("field_name"):
            field_name = str(action.arguments["field_name"]).strip()
            if field_name:
                fields.append(field_name)
                location = str(action.arguments.get("location", "0")).strip("/") or "0"
                files.append(f"{location}/{field_name}")
                target_entries.append(field_name)
    return {
        "error_types": [],
        "files": sorted(set(item for item in files if item)),
        "target_entries": sorted(set(item for item in target_entries if item)),
        "fields": sorted(set(item for item in fields if item)),
        "log_patterns": [],
        "solvers": [],
        "equation_families": [],
        "matrix_types": [],
        "mesh_features": [],
        "physics_tags": [],
        "task_tags": [],
        "mesh_conditions": [],
    }


def _signature_files_from_mechanism(failure_signature: dict[str, Any]) -> list[str]:
    files = []
    for key in ("file", "path", "mentioned_file", "mentioned_files", "files", "relative_path"):
        files.extend(_case_relative_signal(item) for item in _string_list(failure_signature.get(key)))
    return sorted(set(item for item in files if item))


def _context_retrieval_keys_from_segment(
    segment_keys: dict[str, Any],
    proposal_keys: dict[str, Any],
    mechanism: dict[str, Any],
) -> dict[str, Any]:
    """Keep broad segment evidence from widening an atomic proposal.

    Segment-level setup traces often touch many files and fields before reaching
    a successful validation. Those signals are useful as context, but if they
    are unioned into retrieval keys they turn a precise candidate into a broad
    skill that the quality gate must reject and that retrieval may over-match.
    """

    context = {
        "error_types": [],
        "files": [],
        "target_entries": [],
        "fields": [],
        "log_patterns": [],
        "solvers": _string_list(segment_keys.get("solvers")),
        "equation_families": [],
        "matrix_types": [],
        "mesh_features": [],
        "physics_tags": _string_list(segment_keys.get("physics_tags")),
        "task_tags": _string_list(segment_keys.get("task_tags")),
        "mesh_conditions": _string_list(segment_keys.get("mesh_conditions")),
    }
    if _has_atomic_mechanism(mechanism):
        return context
    # Rule fallback and legacy agent responses may lack mechanism fields. In
    # that case, keep the previous evidence behavior so older deterministic
    # proposals still have observable retrieval keys.
    return {
        **context,
        "error_types": _string_list(segment_keys.get("error_types")),
        "files": _string_list(segment_keys.get("files")),
        "target_entries": _string_list(segment_keys.get("target_entries")),
        "fields": _string_list(segment_keys.get("fields")),
        "log_patterns": _string_list(segment_keys.get("log_patterns")),
        "equation_families": _string_list(segment_keys.get("equation_families")),
        "matrix_types": _string_list(segment_keys.get("matrix_types")),
        "mesh_features": _string_list(segment_keys.get("mesh_features")),
    }


def _has_atomic_mechanism(mechanism: dict[str, Any]) -> bool:
    failure_signature = mechanism.get("failure_signature")
    return bool(
        str(mechanism.get("operation_kind") or "").strip()
        and str(mechanism.get("primary_target_entry") or "").strip()
        and isinstance(failure_signature, dict)
        and failure_signature
    )


def _evidence_retrieval_keys_from_segment(segment: TraceSegment) -> dict[str, Any]:
    error_types: list[str] = []
    files: list[str] = []
    log_patterns: list[str] = []
    target_entries: list[str] = []
    fields: list[str] = []
    solvers: list[str] = []
    equation_families: list[str] = []
    matrix_types: list[str] = []
    mesh_features: list[str] = []
    physics_tags: list[str] = []
    task_tags: list[str] = []
    mesh_conditions: list[str] = []
    if segment.segment_type == "setup":
        error_types.append("setup_openfoam_case")
        task_tags.extend(["setup", "openfoam_case"])
        intent = segment.trigger.get("intent") or segment.evidence.get("intent") or {}
        if isinstance(intent, dict):
            if intent.get("solver_hint"):
                solvers.append(str(intent["solver_hint"]))
            physics_tags.extend(str(item) for item in intent.get("physics_tags", []) if item)
        files.extend(_case_relative_signal(str(item)) for item in segment.evidence.get("generated_or_modified_files", []) if item)
        mesh_conditions.extend(str(item) for item in segment.evidence.get("mesh_conditions", []) if item)
    for signature in segment.trigger.get("failure_signatures", []):
        if signature.get("error_type"):
            error_types.append(str(signature["error_type"]))
        if signature.get("solver"):
            solvers.append(str(signature["solver"]))
        files.extend(_case_relative_signal(str(item)) for item in signature.get("mentioned_files", []))
        log_patterns.extend(_case_relative_signal(str(item)) for item in signature.get("log_patterns", []))
        target_entries.extend(_target_entries_from_signature(signature))
        fields.extend(_fields_from_signature(signature))
        matrix_types.extend(_matrix_types_from_signature(signature))
        mesh_features.extend(_mesh_features_from_signature(signature))
    for finding in segment.trigger.get("findings", []):
        if segment.trigger.get("failure_signatures") and str(finding.get("severity") or "").lower() == "warn":
            continue
        if finding.get("type"):
            finding_type = str(finding["type"])
            error_types.append(finding_type)
            if finding_type in {
                "dictionary_text_encoding_risk",
                "dictionary_redundant_nested_block",
                "dictionary_block_path_literal",
                "dictionary_parse_error",
            }:
                task_tags.append("structural_dictionary_repair")
                location = str(finding.get("location") or "").strip()
                if location:
                    target_entries.append(location)
            if finding_type in {"phase_mean_velocity_alpha_missing", "phase_mean_velocity_zero_alpha_risk"}:
                task_tags.append("phase_mean_velocity_boundary_repair")
                location = str(finding.get("location") or "").strip()
                if location:
                    target_entries.append(location)
                evidence = finding.get("evidence") if isinstance(finding.get("evidence"), dict) else {}
                alpha_name = str(evidence.get("alpha") or "").strip()
                if alpha_name:
                    fields.append(alpha_name)
        if finding.get("file"):
            file_signal = _case_relative_signal(str(finding["file"]))
            files.append(file_signal)
            field = _field_from_case_file(file_signal)
            if field:
                fields.append(field)
        if finding.get("message"):
            log_patterns.append(_case_relative_signal(str(finding["message"])))
    for action in segment.actions:
        rel = _relative_path_from_action(action)
        if rel:
            files.append(rel)
            field = _field_from_case_file(rel)
            if field:
                fields.append(field)
        if action.tool_name == "reconcile_boundary_fields":
            for field_path in _string_list(action.arguments.get("field_paths")):
                file_signal = _case_relative_signal(field_path)
                files.append(file_signal)
                field = _field_from_case_file(file_signal)
                if field:
                    fields.append(field)
        if action.tool_name == "create_field_file" and action.arguments.get("field_name"):
            fields.append(str(action.arguments["field_name"]))
            target_entries.append(str(action.arguments["field_name"]))
        if action.tool_name == "patch_boundary_field" and action.arguments.get("field_relative_path"):
            rel_path = _case_relative_signal(str(action.arguments["field_relative_path"]))
            if rel_path.startswith("0/"):
                fields.append(rel_path.split("/", 1)[1])
        if action.tool_name in {"patch_dictionary_block", "patch_dictionary_entry", "remove_control_dict_functions", "remove_dictionary_block"}:
            block_name = str(action.arguments.get("block_name") or action.arguments.get("key") or "")
            if action.tool_name == "remove_control_dict_functions":
                block_name = "functions"
            relative_path = _case_relative_signal(str(action.arguments.get("relative_path") or ""))
            if block_name:
                target_entries.append(block_name)
            if relative_path == "system/fvSolution" and block_name.startswith("solvers/"):
                fields.append(block_name.split("/", 1)[1])
    return {
        "error_types": sorted(set(error_types)),
        "files": sorted(set(item for item in files if item)),
        "target_entries": sorted(set(target_entries)),
        "fields": sorted(set(fields)),
        "log_patterns": sorted(set(log_patterns)),
        "solvers": sorted(set(solvers)),
        "equation_families": sorted(set(equation_families)),
        "matrix_types": sorted(set(matrix_types)),
        "mesh_features": sorted(set(mesh_features)),
        "physics_tags": sorted(set(physics_tags)),
        "task_tags": sorted(set(task_tags)),
        "mesh_conditions": sorted(set(mesh_conditions)),
    }


def _merge_retrieval_keys(agent_keys: dict[str, Any], evidence_keys: dict[str, Any]) -> dict[str, Any]:
    merged = dict(agent_keys)
    for key in (
        "error_types",
        "files",
        "target_entries",
        "fields",
        "log_patterns",
        "solvers",
        "equation_families",
        "matrix_types",
        "mesh_features",
        "physics_tags",
        "task_tags",
        "mesh_conditions",
    ):
        merged[key] = sorted(set(_string_list(agent_keys.get(key))) | set(_string_list(evidence_keys.get(key))))
    return merged


def _sanitize_retrieval_keys_for_segment(keys: dict[str, Any], segment: TraceSegment) -> dict[str, Any]:
    keys = _remove_refuted_mesh_features(keys, segment)
    keys = _remove_placeholder_retrieval_keys(keys)
    error_types = set(_string_list(keys.get("error_types")))
    if "cyclic_ami_vector_use_implicit" not in error_types:
        return keys
    signature_fields: set[str] = set()
    signature_files: set[str] = set()
    for signature in segment.trigger.get("failure_signatures", []):
        if not isinstance(signature, dict) or signature.get("error_type") != "implicit_option_not_allowed_for_vector":
            continue
        if signature.get("evidence", {}).get("field"):
            signature_fields.add(str(signature["evidence"]["field"]))
        signature_files.update(_case_relative_signal(str(item)) for item in signature.get("mentioned_files", []) if item)
    if not signature_files and signature_fields:
        signature_files = {f"0/{field}" for field in signature_fields}
    if not signature_fields and signature_files:
        signature_fields = {Path(file_name).name for file_name in signature_files if file_name.startswith("0/")}
    sanitized = dict(keys)
    sanitized["error_types"] = ["cyclic_ami_vector_use_implicit"]
    sanitized["files"] = sorted(signature_files or {item for item in _string_list(keys.get("files")) if item.startswith("0/") and "*" not in item and "cellToRegion" not in item})
    sanitized["fields"] = sorted(signature_fields or {item for item in _string_list(keys.get("fields")) if item != "*"})
    sanitized["target_entries"] = [item for item in _string_list(keys.get("target_entries")) if item == "useImplicit"] or ["useImplicit"]
    sanitized["mesh_features"] = sorted(set(_string_list(keys.get("mesh_features"))) | {"cyclicAMI"})
    return sanitized


def _remove_placeholder_retrieval_keys(keys: dict[str, Any]) -> dict[str, Any]:
    sanitized = dict(keys)
    for key in ("files", "target_entries", "fields", "mesh_conditions"):
        sanitized[key] = [
            item
            for item in _string_list(keys.get(key))
            if not _is_placeholder_retrieval_signal(item, key=key)
        ]
    return sanitized


def _is_placeholder_retrieval_signal(value: str, *, key: str) -> bool:
    item = str(value).strip()
    lower = item.lower()
    if not item:
        return True
    if "<" in item or ">" in item:
        return True
    if key in {"files", "fields"} and "*" in item:
        return True
    if lower in {"*", "field", "patch", "0/*", "0/*/boundaryfield"}:
        return True
    if key != "target_entries" and lower == "boundaryfield":
        return True
    return False


def _remove_refuted_mesh_features(keys: dict[str, Any], segment: TraceSegment) -> dict[str, Any]:
    text = json.dumps(
        {
            "trigger": segment.trigger,
            "evidence": segment.evidence,
            "results": [result.artifacts for result in segment.results],
            "logs": [result.log for result in segment.results if result.log],
        },
        ensure_ascii=False,
    ).lower()
    if "no mrf models present" not in text:
        return keys
    sanitized = dict(keys)
    sanitized["mesh_features"] = [
        item
        for item in _string_list(keys.get("mesh_features"))
        if item.lower() != "mrf"
    ]
    return sanitized


def _specific_error_types(error_types: Any) -> list[str]:
    generic = {"dictionary_parse_error", "foam_fatal_error", "floating_point_exception", "wrong_token_type"}
    return [item for item in _string_list(error_types) if item not in generic]


def _segment_requires_guidance(segment: TraceSegment) -> bool:
    if segment.segment_type != "repair":
        return False
    if _is_bounded_numerical_stability_segment(segment):
        return False
    signatures = segment.trigger.get("failure_signatures", [])
    signature_text = json.dumps(signatures, ensure_ascii=False).lower()
    broad_runtime_errors = {
        "floating_point_exception",
        "solver_timeout_progressing",
    }
    for signature in signatures:
        if not isinstance(signature, dict):
            continue
        error_type = str(signature.get("error_type") or "")
        if error_type in broad_runtime_errors:
            return True
        if error_type == "wrong_token_type" and "nan" in signature_text:
            return True
    tail = str(segment.trigger.get("tail") or "").lower()
    if "sigfpe" in tail or " nan" in f" {tail}" or "timeout_classification" in tail and "progressing" in tail:
        return True
    return False


def _is_bounded_numerical_stability_segment(segment: TraceSegment) -> bool:
    modification_tools = {
        action.tool_name
        for action in segment.actions
        if action.tool_name
        in {
            "set_simple_numerical_stabilization",
            "set_limit_velocity_startup_guard",
            "set_limited_nonorthogonal_schemes",
            "set_internal_field_from_boundary_value",
            "patch_dictionary_entry",
            "patch_dictionary_block",
            "remove_control_dict_functions",
            "remove_dictionary_block",
            "write_openfoam_file",
            "patch_boundary_field",
            "remove_boundary_patch_entry",
            "reconcile_boundary_fields",
            "create_field_file",
        }
    }
    if not modification_tools:
        return False
    if not modification_tools.issubset({"set_internal_field_from_boundary_value"}):
        return False
    text = json.dumps(
        {
            "trigger": segment.trigger,
            "evidence": segment.evidence,
            "results": [result.artifacts for result in segment.results],
        },
        ensure_ascii=False,
    ).lower()
    return "inlet_velocity_initial_jump" in text and ("0/u" in text or "internalfield" in text)


def _relative_path_from_action(action: MCPAction) -> str | None:
    arguments = action.arguments
    if action.tool_name == "remove_control_dict_functions":
        return "system/controlDict"
    if action.tool_name in {"patch_dictionary_block", "patch_dictionary_entry", "remove_control_dict_functions", "remove_dictionary_block", "write_openfoam_file"}:
        if arguments.get("relative_path"):
            return _case_relative_signal(str(arguments["relative_path"]))
    if action.tool_name == "patch_boundary_field" and arguments.get("field_relative_path"):
        return _case_relative_signal(str(arguments["field_relative_path"]))
    if action.tool_name == "create_field_file" and arguments.get("field_name"):
        location = str(arguments.get("location", "0")).strip("/") or "0"
        return f"{location}/{arguments['field_name']}"
    return None


def _field_from_case_file(value: str) -> str | None:
    normalized = _case_relative_signal(value)
    if not normalized.startswith("0/"):
        return None
    name = normalized.rsplit("/", 1)[-1]
    if not name or name == "*":
        return None
    return name


def _target_entries_from_signature(signature: dict[str, Any]) -> list[str]:
    text = json.dumps(signature, ensure_ascii=False)
    entries: list[str] = []
    if "system/fvSolution/solvers" in text or "fvSolution/solvers" in text:
        for field in _fields_from_signature(signature):
            entries.append(f"solvers/{field}")
    if "system/fvSchemes" in text or "fvSchemes" in text:
        for block in ("ddtSchemes", "gradSchemes", "divSchemes", "laplacianSchemes", "interpolationSchemes", "snGradSchemes"):
            if block in text:
                entries.append(block)
    return sorted(set(entries))


def _fields_from_signature(signature: dict[str, Any]) -> list[str]:
    text = json.dumps(signature, ensure_ascii=False)
    fields: set[str] = set()
    for pattern in (
        r"Entry ['\"]([A-Za-z_][A-Za-z0-9_]*)['\"] not found",
        r"Solving for ([A-Za-z_][A-Za-z0-9_]*)",
        r"solvers/([A-Za-z_][A-Za-z0-9_]*)",
        r"/0/([A-Za-z_][A-Za-z0-9_]*)",
        r"0/([A-Za-z_][A-Za-z0-9_]*)",
    ):
        fields.update(match.group(1) for match in re.finditer(pattern, text))
    for name in ("p", "U", "T", "k", "epsilon", "omega", "nut", "alpha", "phi"):
        if f"'{name}'" in text or f'"{name}"' in text:
            fields.add(name)
    return sorted(fields)


def _matrix_types_from_signature(signature: dict[str, Any]) -> list[str]:
    text = json.dumps(signature, ensure_ascii=False).lower()
    matrix_types: set[str] = set()
    if "asymmetric" in text:
        matrix_types.add("asymmetric")
    if "symmetric" in text and "asymmetric" not in text:
        matrix_types.add("symmetric")
    if "lduprimitiveassembly" in text or "lduprimitive meshassembly" in text:
        matrix_types.add("assembled_ami")
    return sorted(matrix_types)


def _mesh_features_from_signature(signature: dict[str, Any]) -> list[str]:
    text = json.dumps(signature, ensure_ascii=False).lower()
    features: set[str] = set()
    if "ami" in text:
        features.add("ami")
    if "implicitami" in text or "implicit ami" in text or "lduprimitiveassembly" in text:
        features.add("implicit_ami")
    if "mrf" in text:
        features.add("mrf")
    if "cyclic" in text:
        features.add("cyclic")
    if "multi-region" in text or "multiregion" in text:
        features.add("multi_region")
    return sorted(features)


def _forbidden_actions_from_agent_payload(payload: dict[str, Any]) -> list[str]:
    items = _string_list(payload.get("forbidden_actions"))
    policy = payload.get("policy", {})
    if isinstance(policy, dict):
        items.extend(_string_list(policy.get("avoid_when")))
    if not items:
        items = ["do not edit protected mesh files", "do not apply without matching current observable evidence"]
    return sorted(set(items))


def _validation_protocol_from_agent_payload(payload: dict[str, Any], *, actions: list[MCPAction]) -> list[str]:
    items = _string_list(payload.get("validation_protocol"))
    if not items:
        items = ["apply the selected MCP actions", "run validate_case_static after the modification"]
    if actions and actions[-1].tool_name != "validate_case_static":
        items.append("validate_case_static must pass after applying the skill")
    return items


def _scrub_action_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    scrubbed = _scrub_artifacts(arguments)
    if isinstance(scrubbed, dict) and "case_path" in scrubbed:
        scrubbed["case_path"] = "${case_path}"
    return scrubbed if isinstance(scrubbed, dict) else {}


def _scrub_artifacts(value: Any, *, _depth: int = 0) -> Any:
    if _depth > 8:
        return _summarize_value(value)
    if isinstance(value, dict):
        items = list(value.items())
        truncated = len(items) > MAX_EVOLUTION_DICT_ITEMS
        result = {
            str(key): _scrub_artifacts(item, _depth=_depth + 1)
            for key, item in items[:MAX_EVOLUTION_DICT_ITEMS]
        }
        if truncated:
            result["_truncated_key_count"] = len(items) - MAX_EVOLUTION_DICT_ITEMS
        return result
    if isinstance(value, list):
        truncated = len(value) > MAX_EVOLUTION_LIST_ITEMS
        result = [_scrub_artifacts(item, _depth=_depth + 1) for item in value[:MAX_EVOLUTION_LIST_ITEMS]]
        if truncated:
            result.append({"_truncated_item_count": len(value) - MAX_EVOLUTION_LIST_ITEMS})
        return result
    if isinstance(value, str):
        text = _case_relative_signal(value)
        if len(text) <= MAX_EVOLUTION_STRING_CHARS:
            return text
        return text[:MAX_EVOLUTION_STRING_CHARS] + f"... [truncated {len(text) - MAX_EVOLUTION_STRING_CHARS} chars]"
    return value


def _summarize_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {"_type": "dict", "key_count": len(value), "keys": [str(key) for key in list(value)[:12]]}
    if isinstance(value, list):
        return {"_type": "list", "item_count": len(value)}
    if isinstance(value, str):
        text = _case_relative_signal(value)
        return text[:240] + ("..." if len(text) > 240 else "")
    return value


def _normalize_agent_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(arguments)
    if "case_path" in normalized:
        normalized["case_path"] = "${case_path}"
    for key in ("relative_path", "field_relative_path", "log_path"):
        if key in normalized and isinstance(normalized[key], str):
            normalized[key] = _case_relative_signal(normalized[key])
    return normalized


def _has_unresolved_non_case_placeholder(value: Any) -> bool:
    if isinstance(value, str):
        placeholders = re.findall(r"\$\{([^}]+)\}", value)
        return any(item != "case_path" for item in placeholders)
    if isinstance(value, list):
        return any(_has_unresolved_non_case_placeholder(item) for item in value)
    if isinstance(value, dict):
        return any(_has_unresolved_non_case_placeholder(item) for item in value.values())
    return False


def _case_relative_signal(value: str) -> str:
    normalized = value.replace("\\", "/").strip().strip('"')
    for marker in ("system/", "constant/", "0/"):
        if normalized.startswith(marker):
            return normalized.split(" at line ", 1)[0]
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in normalized:
            return normalized[normalized.index(marker) + 1 :].split(" at line ", 1)[0]
    normalized = re.sub(r"[A-Za-z]:/[^ \n\t\"]+/(system|constant|0)/", r"\1/", normalized)
    normalized = re.sub(r"/mnt/[a-z]/[^ \n\t\"]+/(system|constant|0)/", r"\1/", normalized)
    return normalized


def _looks_like_case_file_signal(value: str) -> bool:
    normalized = _case_relative_signal(value)
    return normalized.startswith(("system/", "constant/", "0/"))


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value if item is not None and str(item).strip()]
    return [str(value)]


def _slugify(value: str) -> str:
    slug = "".join(char if char.isalnum() else "_" for char in value.lower()).strip("_")
    slug = re.sub(r"_+", "_", slug)
    return slug[:48] or "agent_extracted"
