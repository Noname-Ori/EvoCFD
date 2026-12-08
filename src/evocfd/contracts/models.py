from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


PostprocessItem = Literal[
    "field_extrema",
    "residual_summary",
    "y_plus",
    "wall_shear_stress",
    "wall_cp_cf",
    "force_coefficients",
    "line_profiles",
    "surface_distribution",
    "probe_timeseries",
    "reattachment_length",
    "mass_flow_balance",
    "tmr_reference_compare",
]


class PostprocessRequest(BaseModel):
    item: PostprocessItem
    patches: list[str] = Field(default_factory=list)
    fields: list[str] = Field(default_factory=list)
    stations: Any | None = None
    normalization: dict[str, Any] | str | None = None
    reference_case: str | None = None
    compare_to: str | None = None
    reference_data: dict[str, Any] | None = None
    options: dict[str, Any] = Field(default_factory=dict)


class PostprocessReference(BaseModel):
    reference_id: str
    item: PostprocessItem | str
    quantity: str
    kind: Literal["scalar", "series", "curve"] = "scalar"
    metric: str | None = None
    expected: float | None = None
    points: list[dict[str, float]] = Field(default_factory=list)
    file_path: Path | None = None
    independent_variable: str = "x"
    tolerance_abs: float | None = None
    tolerance_rel: float | None = None
    tolerance_rmse: float | None = None
    tolerance_mean_abs_relative: float | None = None
    normalization: dict[str, Any] = Field(default_factory=dict)
    actual: dict[str, Any] = Field(default_factory=dict)
    source: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)


class CaseIntent(BaseModel):
    case_id: str
    description: str
    mesh_path: Path | None = None
    physics_tags: list[str] = Field(default_factory=list)
    solver_hint: str | None = None
    boundary_requirements: list[dict[str, Any]] = Field(default_factory=list)
    runtime_controls: dict[str, Any] = Field(default_factory=dict)
    postprocess_requests: list[PostprocessRequest] = Field(default_factory=list)
    postprocess_references: list[PostprocessReference] = Field(default_factory=list)
    edit_profile: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def ensure_postprocess_requests_for_references(self) -> "CaseIntent":
        existing = {request.item for request in self.postprocess_requests}
        additions: list[PostprocessRequest] = []
        for reference in self.postprocess_references:
            item = _postprocess_item_from_reference(reference)
            if item in existing:
                continue
            existing.add(item)
            additions.append(
                PostprocessRequest(
                    item=item,
                    patches=_string_list(reference.actual.get("patch") or reference.normalization.get("patch")),
                    normalization=reference.normalization or None,
                    reference_case=reference.source,
                    reference_data=reference.model_dump(mode="json"),
                )
            )
        if additions:
            self.postprocess_requests.extend(additions)
        return self


def _postprocess_item_from_reference(reference: PostprocessReference) -> PostprocessItem:
    item = str(reference.item or "").strip()
    if item in PostprocessItem.__args__:  # type: ignore[attr-defined]
        return item  # type: ignore[return-value]
    quantity = reference.quantity.strip().lower().replace(" ", "_")
    if quantity in {"cf", "skinfr", "skin_friction", "cp", "pressure_coefficient"}:
        return "wall_cp_cf"
    if quantity in {"cl", "cd", "cm", "lift", "drag", "moment"}:
        return "force_coefficients"
    if quantity in {"yplus", "y_plus"}:
        return "y_plus"
    return "tmr_reference_compare"


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []


class ReferenceCaseCandidate(BaseModel):
    case_id: str
    case_path: str
    application: str | None = None
    category: str | None = None
    usefulness: str | None = None
    score: float = 0.0
    matched_signals: list[str] = Field(default_factory=list)
    normalized_paths: dict[str, str] = Field(default_factory=dict)
    initial_field_files: list[str] = Field(default_factory=list)
    mesh_status: str | None = None
    notes: list[str] = Field(default_factory=list)


class AssumptionRecord(BaseModel):
    key: str
    value: Any
    source: Literal["user", "reference_case", "default_policy", "skill", "manual"]
    confidence: float = 1.0
    requires_confirmation: bool = False
    evidence: dict[str, Any] = Field(default_factory=dict)


class CaseArtifact(BaseModel):
    case_id: str
    case_path: Path
    version_id: str
    created_at: datetime = Field(default_factory=utc_now)
    parent_version_id: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)


class MCPAction(BaseModel):
    action_id: str
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    preconditions: list[str] = Field(default_factory=list)
    constraints: dict[str, Any] = Field(default_factory=dict)


class MCPResult(BaseModel):
    action_id: str
    tool_name: str
    status: Literal["success", "failed", "skipped"]
    artifacts: dict[str, Any] = Field(default_factory=dict)
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)
    log: str | None = None
    created_at: datetime = Field(default_factory=utc_now)


class CaseConstructionResult(BaseModel):
    artifact: CaseArtifact
    reference: ReferenceCaseCandidate
    copied_paths: list[str] = Field(default_factory=list)
    normalized_aliases: list[dict[str, str]] = Field(default_factory=list)
    assumptions: list[AssumptionRecord] = Field(default_factory=list)
    mcp_results: list[MCPResult] = Field(default_factory=list)
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)


class ValidationFinding(BaseModel):
    type: str
    severity: Literal["info", "warn", "fatal"] = "warn"
    message: str
    file: str | None = None
    location: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)


class ExecutionResult(BaseModel):
    case_path: Path
    solver: str | None = None
    status: Literal["success", "failed", "timeout", "not_converged"]
    log_files: list[Path] = Field(default_factory=list)
    tail: str | None = None
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)
    runtime_metadata: dict[str, Any] = Field(default_factory=dict)


class FailureSignature(BaseModel):
    error_type: str
    error_location: str | None = None
    solver: str | None = None
    mentioned_files: list[str] = Field(default_factory=list)
    log_patterns: list[str] = Field(default_factory=list)
    physics_tags: list[str] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)


class RepairPlan(BaseModel):
    diagnosis: str
    skill_usage: dict[str, Any] = Field(default_factory=dict)
    modifications: list[dict[str, Any]] = Field(default_factory=list)
    validation_steps: list[MCPAction] = Field(default_factory=list)


class SetupAgentPlan(BaseModel):
    diagnosis: str
    actions: list[MCPAction] = Field(default_factory=list)
    adopted_setup_skill_ids: list[str] = Field(default_factory=list)
    assumptions_used: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ModificationDiff(BaseModel):
    target_file: str
    operation: str
    before_hash: str | None = None
    after_hash: str | None = None
    diff_path: Path | None = None
    backup_path: Path | None = None


class WorkflowTrace(BaseModel):
    trace_id: str
    case_id: str
    created_at: datetime = Field(default_factory=utc_now)
    intent: CaseIntent | None = None
    actions: list[MCPAction] = Field(default_factory=list)
    results: list[MCPResult] = Field(default_factory=list)
    findings: list[ValidationFinding] = Field(default_factory=list)
    execution_results: list[ExecutionResult] = Field(default_factory=list)
    repair_plans: list[RepairPlan] = Field(default_factory=list)
    diffs: list[ModificationDiff] = Field(default_factory=list)
    skill_events: list[dict[str, Any]] = Field(default_factory=list)
    workflow_events: list[dict[str, Any]] = Field(default_factory=list)


class Skill(BaseModel):
    skill_id: str
    skill_type: Literal["setup", "repair", "validation", "postprocessing", "workflow"]
    intent: str
    retrieval_keys: dict[str, Any] = Field(default_factory=dict)
    policy: dict[str, Any] = Field(default_factory=dict)
    preconditions: list[str] = Field(default_factory=list)
    forbidden_actions: list[str] = Field(default_factory=list)
    tool_plan: list[MCPAction] = Field(default_factory=list)
    validation_protocol: list[str] = Field(default_factory=list)
    history: list[dict[str, Any]] = Field(default_factory=list)


class SkillProposal(BaseModel):
    proposal_id: str
    source_trace_ids: list[str] = Field(default_factory=list)
    candidate_skill: Skill
    source_evidence: dict[str, Any] = Field(default_factory=dict)
    status: Literal["pending", "applied", "rejected"] = "pending"


class ValidationReport(BaseModel):
    report_id: str
    registry_version: str
    dataset_id: str
    success_count: int = 0
    total_count: int = 0
    retry_count: int = 0
    regressed_cases: list[dict[str, Any]] = Field(default_factory=list)
    improved_cases: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
