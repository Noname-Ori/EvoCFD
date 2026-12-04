from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from evocfd.agents import RepairAgent, SetupAgent, SetupContext
from evocfd.case_setup import parse_case_intent
from evocfd.case_setup.constructor import CaseConstructor
from evocfd.case_setup.intent_enforcement import enforce_explicit_intent_parameters
from evocfd.contracts import CaseConstructionResult, CaseIntent, MCPResult, ReferenceCaseCandidate, Skill
from evocfd.mcp_server import MCPDispatcher
from evocfd.reference_retrieval import ReferenceRetriever
from evocfd.skills import (
    SkillPlanExecutor,
    SkillRegistry,
    record_setup_skill_runtime_feedback,
    retrieve_setup_skills,
    setup_skill_context_items,
)
from evocfd.traces import TraceStore


@dataclass(slots=True)
class SetupRunResult:
    trace_id: str
    intent: CaseIntent
    references: list[ReferenceCaseCandidate]
    construction: CaseConstructionResult
    static_validation: MCPResult


class SetupController:
    """First-pass controller for requirement parsing, retrieval, construction, and validation."""

    def __init__(
        self,
        *,
        retriever: ReferenceRetriever,
        constructor: CaseConstructor,
        dispatcher: MCPDispatcher,
        trace_store: TraceStore,
        intent_client: object | None = None,
        setup_client: object | None = None,
        skill_registry: SkillRegistry | None = None,
        skill_registry_version: str = "baseline",
        base_guideline_registry: SkillRegistry | None = None,
        base_guideline_registry_version: str = "baseline",
        enable_postprocessing: bool = True,
    ) -> None:
        self.retriever = retriever
        self.constructor = constructor
        self.dispatcher = dispatcher
        if self.constructor.dispatcher is None:
            self.constructor.dispatcher = dispatcher
        self.trace_store = trace_store
        self.intent_client = intent_client
        self.setup_client = setup_client
        self.skill_registry = skill_registry
        self.skill_registry_version = skill_registry_version
        self.base_guideline_registry = base_guideline_registry
        self.base_guideline_registry_version = base_guideline_registry_version
        self.enable_postprocessing = enable_postprocessing

    def prepare_case(
        self,
        user_requirement: str,
        output_root: str | Path,
        *,
        mesh_path: str | Path | None = None,
        solver: str | None = None,
        trace_id: str | None = None,
        case_name: str | None = None,
        reference_limit: int = 5,
        external_repair_evidence: dict[str, Any] | None = None,
    ) -> SetupRunResult:
        intent = parse_case_intent(
            user_requirement,
            mesh_path=mesh_path,
            solver_override=solver,
            client=self.intent_client,  # type: ignore[arg-type]
        )
        if not self.enable_postprocessing:
            intent = _intent_without_postprocessing(intent)
        trace_id = trace_id or f"setup-{uuid4().hex[:12]}"
        self.trace_store.create(trace_id, intent.case_id, intent=intent)
        _append_client_usage(
            self.trace_store,
            trace_id,
            client=self.intent_client,
            agent="intent_parser",
            stage="parse_case_intent",
        )
        if solver and intent.solver_hint == solver:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "intent_solver_override",
                    "solver": solver,
                    "source": "workflow_or_cli_argument",
                },
            )
        if not self.enable_postprocessing:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "postprocessing_disabled",
                    "stage": "setup",
                    "effect": "case_intent postprocess_requests/references cleared before retrieval and setup planning",
                },
            )

        references = self.retriever.retrieve(intent, limit=reference_limit)
        if not references:
            raise LookupError("no reference cases matched the parsed CaseIntent")
        selected = references[0]
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "reference_retrieval",
                "selected_case_id": selected.case_id,
                "candidate_count": len(references),
                "candidates": [item.model_dump(mode="json") for item in references],
            },
        )

        construction = self.constructor.construct_from_reference(
            intent,
            selected,
            output_root,
            case_name=case_name,
            trace_id=trace_id,
            copy_reference_files=True,
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "case_construction",
                "artifact": construction.artifact.model_dump(mode="json"),
                "reference": selected.model_dump(mode="json"),
                "copied_paths": construction.copied_paths,
                "normalized_aliases": construction.normalized_aliases,
            },
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "reference_inheritance",
                "assumption_count": len(construction.assumptions),
                "assumptions": [item.model_dump(mode="json") for item in construction.assumptions],
            },
        )
        enforcement = enforce_explicit_intent_parameters(
            dispatcher=self.dispatcher,
            case_path=construction.artifact.case_path,
            intent=intent,
            trace_id=trace_id,
        )
        if enforcement.results or enforcement.diagnostics:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "explicit_intent_parameter_enforcement",
                    "patches": [
                        {
                            "relative_path": patch.relative_path,
                            "key": patch.key,
                            "value": patch.value,
                            "source_parameter": patch.source_parameter,
                        }
                        for patch in enforcement.applied_patches
                    ],
                    "result_statuses": [item.status for item in enforcement.results],
                    "diagnostics": enforcement.diagnostics,
                },
            )
            construction.mcp_results.extend(enforcement.results)
            if enforcement.diagnostics:
                construction.diagnostics.extend(enforcement.diagnostics)

        static_validation = self._validate_constructed_case(
            SetupContext(
                case_path=construction.artifact.case_path,
                intent=intent,
                reference=selected,
                reference_source_path=Path(construction.artifact.provenance["source_path"]),
                assumptions=construction.assumptions,
                postprocessing_enabled=self.enable_postprocessing,
            ),
            trace_id=trace_id,
            external_repair_evidence=external_repair_evidence,
        )
        return SetupRunResult(
            trace_id=trace_id,
            intent=intent,
            references=references,
            construction=construction,
            static_validation=static_validation,
        )

    def _validate_constructed_case(
        self,
        context: SetupContext,
        *,
        trace_id: str,
        external_repair_evidence: dict[str, Any] | None = None,
    ) -> MCPResult:
        case_path = str(context.case_path)
        retrieved = []
        skill_context = []
        base_guidelines = _base_guideline_context_items(
            self.base_guideline_registry,
            version=self.base_guideline_registry_version,
            stage="setup",
        )
        if base_guidelines:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "setup_base_guideline_context",
                    "skill_ids": [str(item.get("skill_id")) for item in base_guidelines],
                    "version": self.base_guideline_registry_version,
                },
            )
        if self.skill_registry:
            skills = [
                item
                for item in self.skill_registry.load_active_skills(version=self.skill_registry_version)
                if item.skill_type == "setup"
            ]
            retrieved = retrieve_setup_skills(context, skills, top_k=5)
            records = {}
            for item in retrieved:
                try:
                    records[item.skill.skill_id] = self.skill_registry.load_active_skill_record(
                        item.skill.skill_id,
                        version=self.skill_registry_version,
                    )
                except FileNotFoundError:
                    pass
            prompt_ready = [
                item
                for item in retrieved
                if not any(str(flag) == "match_class:contextual" for flag in item.risk_flags)
            ]
            skill_context = setup_skill_context_items(prompt_ready, records=records)
            if retrieved:
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "setup_skill_context",
                        "skill_ids": [item.skill.skill_id for item in retrieved],
                        "prompt_skill_ids": [item.skill.skill_id for item in prompt_ready],
                        "scores": {item.skill.skill_id: item.score for item in retrieved},
                        "matched_evidence": {item.skill.skill_id: item.matched_evidence for item in retrieved},
                        "risk_flags": {item.skill.skill_id: item.risk_flags for item in retrieved},
                        "context": context.summary(),
                    },
                )
                for item in retrieved:
                    self.trace_store.append_skill_event(
                        trace_id,
                        {
                            "type": "retrieved",
                            "skill_id": item.skill.skill_id,
                            "score": item.score,
                            "matched_evidence": item.matched_evidence,
                            "risk_flags": item.risk_flags,
                        },
                    )
        context_with_skills = replace(context, setup_skills=skill_context, base_guidelines=base_guidelines)

        if self.setup_client:
            preflight_validation = self.dispatcher.dispatch(
                "validate_case_static",
                {"case_path": case_path},
                trace_id=trace_id,
                action_id="setup-preflight:validate_case_static",
            )
            preflight_repaired = self._try_static_setup_repair(
                context,
                preflight_validation,
                trace_id=trace_id,
                external_repair_evidence=external_repair_evidence,
            )
            if preflight_repaired is not None:
                self.trace_store.append_workflow_event(
                    trace_id,
                    {
                        "type": "setup_preflight_static_repair_succeeded",
                        "validation_status": preflight_repaired.status,
                    },
                )
                self._enforce_explicit_intent_after_case_edits(
                    context,
                    trace_id=trace_id,
                    stage="setup_preflight_static_repair",
                )
            result = SetupAgent(
                self.dispatcher,
                trace_store=self.trace_store,
                planning_client=self.setup_client,
            ).prepare_context(
                context_with_skills,
                trace_id=trace_id,
            )
            self._record_setup_skill_feedback_for_llm_context(
                context_with_skills,
                result.plan.adopted_setup_skill_ids if result.plan else [],
                result.plan.actions if result.plan else [],
                result.results,
                result.status,
                trace_id=trace_id,
            )
            post_enforcement_validation = self._enforce_explicit_intent_after_case_edits(
                context,
                trace_id=trace_id,
                stage="setup_agent",
            )
            if post_enforcement_validation is not None:
                if post_enforcement_validation.status != "success":
                    repaired = self._try_static_setup_repair(
                        context,
                        post_enforcement_validation,
                        trace_id=trace_id,
                        external_repair_evidence=external_repair_evidence,
                    )
                    if repaired is not None:
                        return repaired
                return post_enforcement_validation
            if result.static_validation:
                repaired = self._try_static_setup_repair(
                    context,
                    result.static_validation,
                    trace_id=trace_id,
                    external_repair_evidence=external_repair_evidence,
                )
                if repaired is not None:
                    return repaired
                return result.static_validation
            return MCPResult(
                action_id="setup_agent:no_validation",
                tool_name="validate_case_static",
                status="failed",
                diagnostics=result.diagnostics,
            )

        if self.skill_registry and retrieved:
            for candidate in retrieved:
                skill = candidate.skill
                if not _is_safe_automatic_setup_macro(skill):
                    continue
                baseline_validation = self.dispatcher.dispatch(
                    "validate_case_static",
                    {"case_path": case_path},
                    trace_id=trace_id,
                    action_id=f"{skill.skill_id}:setup-runtime-feedback:before",
                )
                executor = SkillPlanExecutor(
                    self.dispatcher,
                    registry=self.skill_registry,
                    trace_store=self.trace_store,
                    registry_version=self.skill_registry_version,
                )
                result = executor.execute(skill, {"case_path": case_path}, trace_id=trace_id)
                feedback = record_setup_skill_runtime_feedback(
                    registry=self.skill_registry,
                    dispatcher=self.dispatcher,
                    skill_id=skill.skill_id,
                    case_path=case_path,
                    execution_status=result.status,
                    execution_results=result.results,
                    version=self.skill_registry_version,
                    trace_id=trace_id,
                    trace_store=self.trace_store,
                    baseline_validation=baseline_validation,
                )
                if feedback.validation_result and not any(
                    item.action_id == feedback.validation_result.action_id for item in result.results
                ):
                    result.results.append(feedback.validation_result)
                validation_results = [
                    item for item in result.results if item.tool_name == "validate_case_static"
                ]
                if validation_results:
                    return validation_results[-1]

        result = SetupAgent(self.dispatcher, trace_store=self.trace_store).prepare_context(
            context_with_skills,
            trace_id=trace_id,
        )
        if result.static_validation:
            repaired = self._try_static_setup_repair(
                context,
                result.static_validation,
                trace_id=trace_id,
                external_repair_evidence=external_repair_evidence,
            )
            if repaired is not None:
                return repaired
            return result.static_validation
        return MCPResult(
            action_id="setup_agent:no_validation",
            tool_name="validate_case_static",
            status="failed",
            diagnostics=result.diagnostics,
        )

    def _enforce_explicit_intent_after_case_edits(
        self,
        context: SetupContext,
        *,
        trace_id: str,
        stage: str,
    ) -> MCPResult | None:
        if context.intent is None:
            return None
        enforcement = enforce_explicit_intent_parameters(
            dispatcher=self.dispatcher,
            case_path=context.case_path,
            intent=context.intent,
            trace_id=trace_id,
        )
        if not enforcement.results and not enforcement.diagnostics:
            return None
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "explicit_intent_parameter_post_edit_enforcement",
                "stage": stage,
                "patches": [
                    {
                        "relative_path": patch.relative_path,
                        "key": patch.key,
                        "value": patch.value,
                        "source_parameter": patch.source_parameter,
                    }
                    for patch in enforcement.applied_patches
                ],
                "result_statuses": [item.status for item in enforcement.results],
                "diagnostics": enforcement.diagnostics,
            },
        )
        if not enforcement.applied_patches:
            return None
        return self.dispatcher.dispatch(
            "validate_case_static",
            {"case_path": str(context.case_path)},
            trace_id=trace_id,
            action_id=f"{stage}:validate_after_explicit_intent_enforcement",
        )

    def _try_static_setup_repair(
        self,
        context: SetupContext,
        static_validation: MCPResult,
        *,
        trace_id: str,
        external_repair_evidence: dict[str, Any] | None = None,
    ) -> MCPResult | None:
        if static_validation.status == "success":
            return None
        findings = static_validation.artifacts.get("findings", []) or static_validation.diagnostics
        if not findings:
            return None
        repair = RepairAgent(
            self.dispatcher,
            trace_store=self.trace_store,
            skill_registry=self.skill_registry,
            skill_registry_version=self.skill_registry_version,
            base_guideline_registry=self.base_guideline_registry,
            base_guideline_registry_version=self.base_guideline_registry_version,
            planning_client=self.setup_client,
        ).repair_static_findings(
            str(context.case_path),
            findings,
            trace_id=trace_id,
            external_repair_evidence=_reference_repair_evidence(
                context,
                external_repair_evidence=external_repair_evidence,
            ),
        )
        self.trace_store.append_workflow_event(
            trace_id,
            {
                "type": "setup_static_repair_attempt",
                "status": repair.status,
                "diagnosis": repair.plan.diagnosis if repair.plan else None,
                "skill_usage": repair.plan.skill_usage if repair.plan else {},
            },
        )
        if repair.status != "success":
            return None
        post_repair_validation = self._enforce_explicit_intent_after_case_edits(
            context,
            trace_id=trace_id,
            stage="setup_static_repair",
        )
        if post_repair_validation is not None:
            return post_repair_validation
        validation_results = [
            item for item in repair.results if item.tool_name == "validate_case_static"
        ]
        return validation_results[-1] if validation_results else None

    def _record_setup_skill_feedback_for_llm_context(
        self,
        context: SetupContext,
        adopted_setup_skill_ids: list[str],
        plan_actions: list,
        results: list[MCPResult],
        status: str,
        *,
        trace_id: str,
    ) -> None:
        if not self.skill_registry or not context.setup_skills:
            return
        adopted = {
            skill_id
            for skill_id in adopted_setup_skill_ids
            if any(str(item.get("skill_id") or "") == skill_id for item in context.setup_skills)
        }
        overlap_adopted = _setup_action_overlap_adoptions(context.setup_skills, plan_actions)
        adopted.update(overlap_adopted)
        if not adopted:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "setup_skill_feedback_skipped",
                    "reason": "no_adopted_setup_skills_declared",
                    "retrieved_setup_skill_ids": [
                        str(item.get("skill_id"))
                        for item in context.setup_skills
                        if item.get("skill_id")
                    ],
                },
            )
            return
        baseline_validation = self.dispatcher.dispatch(
            "validate_case_static",
            {"case_path": str(context.case_path)},
            trace_id=trace_id,
            action_id=f"setup-skill-guided:{trace_id}:runtime-feedback:before",
        )
        for item in context.setup_skills:
            skill_id = str(item.get("skill_id") or "")
            if not skill_id or skill_id not in adopted:
                continue
            self.trace_store.append_skill_event(
                trace_id,
                {
                    "type": "adopted",
                    "skill_id": skill_id,
                    "source": (
                        "setup_llm_plan"
                        if skill_id in set(adopted_setup_skill_ids)
                        else "setup_action_overlap"
                    ),
                },
            )
            record_setup_skill_runtime_feedback(
                registry=self.skill_registry,
                dispatcher=self.dispatcher,
                skill_id=skill_id,
                case_path=str(context.case_path),
                execution_status=status,
                execution_results=results,
                version=self.skill_registry_version,
                trace_id=trace_id,
                trace_store=self.trace_store,
                baseline_validation=baseline_validation,
            )


def _reference_repair_evidence(
    context: SetupContext,
    *,
    external_repair_evidence: dict[str, Any] | None = None,
) -> dict[str, object]:
    evidence: dict[str, object] = dict(external_repair_evidence or {})
    if context.intent:
        evidence["case_intent"] = context.intent.model_dump(mode="json")
    if context.reference_source_path:
        evidence["source_case_path"] = str(context.reference_source_path)
    if context.reference:
        evidence["selected_reference"] = context.reference.model_dump(mode="json")
    return evidence


def _setup_action_overlap_adoptions(setup_skills: list[dict], plan_actions: list) -> set[str]:
    adopted: set[str] = set()
    action_signals = [_setup_action_signals(action) for action in plan_actions]
    for item in setup_skills:
        skill_id = str(item.get("skill_id") or "")
        if not skill_id:
            continue
        retrieval = item.get("retrieval_keys") if isinstance(item.get("retrieval_keys"), dict) else {}
        policy = item.get("policy") if isinstance(item.get("policy"), dict) else {}
        skill_files = {_normalize_setup_file_signal(value) for value in retrieval.get("files", []) if value}
        skill_targets = {_normalize_setup_target(value) for value in retrieval.get("target_entries", []) if value}
        mechanism = policy.get("mechanism") if isinstance(policy.get("mechanism"), dict) else {}
        primary = mechanism.get("primary_target_entry")
        if primary:
            skill_targets.add(_normalize_setup_target(primary))
        operation_kind = str(mechanism.get("operation_kind") or "").lower().replace("_", "")
        for signals in action_signals:
            if not signals["files"] and not signals["targets"]:
                continue
            file_hit = not skill_files or _setup_paths_overlap(skill_files, signals["files"])
            target_hit = bool(skill_targets & signals["targets"])
            operation_hit = bool(operation_kind and operation_kind in signals["operation"])
            if file_hit and (target_hit or operation_hit):
                adopted.add(skill_id)
                break
    return adopted


def _setup_action_signals(action: object) -> dict[str, set[str] | str]:
    if isinstance(action, dict):
        tool_name = str(action.get("tool_name", "") or "")
        arguments = action.get("arguments", {}) or {}
    else:
        tool_name = str(getattr(action, "tool_name", "") or "")
        arguments = getattr(action, "arguments", {}) or {}
    files: set[str] = set()
    targets: set[str] = set()
    relative_path = arguments.get("relative_path")
    if relative_path:
        files.add(_normalize_setup_file_signal(relative_path))
    field_name = arguments.get("field_name")
    if field_name:
        files.add(_normalize_setup_file_signal(f"0/{field_name}"))
        targets.add(_normalize_setup_target(field_name))
    for key in ("key", "block_name", "dictionary_path"):
        value = arguments.get(key)
        if value:
            targets.add(_normalize_setup_target(value))
    return {
        "files": {item for item in files if item},
        "targets": {item for item in targets if item},
        "operation": tool_name.lower().replace("_", ""),
    }


def _normalize_setup_file_signal(value: object) -> str:
    normalized = str(value).replace("\\", "/").strip().strip('"').strip("/")
    for marker in ("system/", "constant/", "0/"):
        if normalized.startswith(marker):
            parts = normalized.split("/")
            return "/".join(parts[:2]) if len(parts) >= 2 else normalized
    for marker in ("/system/", "/constant/", "/0/"):
        if marker in normalized:
            rel = normalized[normalized.index(marker) + 1 :]
            parts = rel.split("/")
            return "/".join(parts[:2]) if len(parts) >= 2 else rel
    return normalized.lower()


def _normalize_setup_target(value: object) -> str:
    normalized = str(value).replace("\\", "/").strip().strip('"').strip("/").lower()
    for prefix in ("system/fvsolution/", "system/fvschemes/", "system/controldict/", "constant/transportproperties/"):
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix) :]
    return normalized


def _setup_paths_overlap(left: set[str], right: set[str]) -> bool:
    for left_item in left:
        for right_item in right:
            if left_item == right_item:
                return True
            if left_item.startswith(f"{right_item}/") or right_item.startswith(f"{left_item}/"):
                return True
    return False


def _append_client_usage(
    trace_store: TraceStore,
    trace_id: str,
    *,
    client: object | None,
    agent: str,
    stage: str,
) -> None:
    usage = getattr(client, "last_usage", None)
    if usage is None:
        return
    trace_store.append_llm_call(
        trace_id,
        agent=agent,
        stage=stage,
        model=getattr(client, "model", None),
        usage=usage,
    )


def _base_guideline_context_items(
    registry: SkillRegistry | None,
    *,
    version: str,
    stage: str,
) -> list[dict]:
    if registry is None:
        return []
    items: list[dict] = []
    for skill in registry.load_active_skills(version=version):
        if skill.skill_type != stage:
            continue
        try:
            record = registry.load_active_skill_record(skill.skill_id, version=version)
        except FileNotFoundError:
            continue
        items.append(
            {
                "skill_id": skill.skill_id,
                "skill_type": skill.skill_type,
                "intent": skill.intent,
                "context_role": "base_guideline",
                "base_guideline": True,
                "retrieval_keys": skill.retrieval_keys,
                "policy": skill.policy,
                "preconditions": skill.preconditions,
                "forbidden_actions": skill.forbidden_actions,
                "tool_plan": [action.model_dump(mode="json") for action in skill.tool_plan],
                "validation_protocol": skill.validation_protocol,
                "skill_md": record.semantic_doc,
                "mcp_yaml": record.mcp,
                "review_yaml": record.review,
            }
        )
    return items


def _intent_without_postprocessing(intent: CaseIntent) -> CaseIntent:
    return intent.model_copy(update={"postprocess_requests": [], "postprocess_references": []})


def _is_safe_automatic_setup_macro(skill: Skill) -> bool:
    if skill.policy.get("skill_mode") != "macro_tool_plan":
        return False
    allowed_tools = {
        "inspect_case",
        "infer_patch_roles",
        "reconcile_boundary_fields",
        "validate_case_static",
        "validate_fill_scope",
    }
    return bool(skill.tool_plan) and all(action.tool_name in allowed_tools for action in skill.tool_plan)
