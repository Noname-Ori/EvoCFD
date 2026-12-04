from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from evocfd.contracts import MCPResult, Skill
from evocfd.traces import TraceStore


PostprocessDecision = Literal[
    "accept",
    "continue_solver",
    "stabilize_numerics",
    "physical_repair",
    "select_best_checkpoint",
    "insufficient_evidence",
]

POSTPROCESS_STALLED_SCHEME_GUIDANCE_SKILL_ID = (
    "postprocess_guidance_stalled_target_scheme_quality_review_v1"
)
POSTPROCESS_EFFECTIVE_RELATIVE_IMPROVEMENT = 0.02


class JsonChatClient(Protocol):
    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class PostprocessDecisionResult:
    decision: PostprocessDecision
    confidence: float = 0.0
    reason: str = ""
    report: dict[str, Any] = field(default_factory=dict)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


SYSTEM_PROMPT = """You are the EvoCFD postprocess decision agent.
You decide the next workflow step after a solver run and postprocess comparison.
You do not edit OpenFOAM files directly.

Return only JSON:
{
  "decision": "accept" | "continue_solver" | "stabilize_numerics" | "physical_repair" | "select_best_checkpoint" | "insufficient_evidence",
  "confidence": 0.0,
  "reason": "short reason",
  "evidence": ["brief metric/trend facts"],
  "recommended_next": {
    "additional_time": null,
    "selected_time": null,
    "repair_focus": []
  }
}

Decision meanings:
- accept: postprocess objectives are satisfied.
- continue_solver: extend the same case because convergence is incomplete or metrics are still usefully evolving.
- stabilize_numerics: numerical stability or solver-control issues dominate and should be handled before physics edits.
- physical_repair: the solver is sufficiently settled but postprocess mismatch persists, so physical setup/boundary/model/normalization repair should be considered.
- select_best_checkpoint: a previous checkpoint is clearly better than the latest and should be preserved or reported.
- insufficient_evidence: request more inspection or postprocess data before changing anything.

Guidance:
- Use the pass/fail flags and tolerances supplied in the evidence packet.
- Compare current metrics against history when available.
- Do not assume residual convergence alone implies physical agreement.
- Do not assume physical repair is forbidden; if the setup appears physically inconsistent, choose physical_repair.
- Large postprocess error alone is not evidence of a physical setup error while the solver is not converged.
- If the convergence packet reports numerical-stability stress or a numerical-efficiency review request, choose stabilize_numerics before continue_solver.
- If convergence is incomplete and postprocess metrics are improving between comparable checkpoints, choose continue_solver only when the curve shape is still plausible and numerical controls are not already strongly damped.
- If convergence is reported only because residuals reached an accepted plateau, and the reference-curve primary error is still effectively decreasing between comparable checkpoints, prefer continue_solver before physical_repair.
- If solver controls appear over-conservative (for example very small SIMPLE relaxation factors) and postprocess improvement is slow while curve shape or bias remains severely wrong, choose stabilize_numerics with a focus on auditing or relaxing the numerical strategy before further continuation.
- Apply any evidence-gated guidance_skills in the packet before choosing blind continuation.
- Choose physical_repair before convergence only when the evidence packet contains a concrete physical/configuration contradiction, not merely a generic repair_focus item such as normalization, boundary conditions, or model settings.
- If convergence is incomplete or plateau-only and metrics have stalled or worsened, choose stabilize_numerics when residual/continuity evidence is suspicious; choose physical_repair only when the mismatch remains systematic after continued/stabilized runs or explicit setup evidence contradicts the target.
- If the latest result regresses while an earlier checkpoint passed, prefer select_best_checkpoint.
"""


class PostprocessDecisionAgent:
    def __init__(
        self,
        *,
        planning_client: JsonChatClient | None = None,
        trace_store: TraceStore | None = None,
    ) -> None:
        self.planning_client = planning_client
        self.trace_store = trace_store

    def decide(
        self,
        case_path: str | Path,
        *,
        execution: MCPResult,
        comparison: MCPResult,
        convergence_assessment: dict[str, Any] | None,
        history: list[dict[str, Any]],
        trace_id: str | None = None,
    ) -> PostprocessDecisionResult:
        packet = _decision_packet(
            case_path,
            execution=execution,
            comparison=comparison,
            convergence_assessment=convergence_assessment,
            history=history,
        )
        guidance_skills = _postprocess_decision_guidance_skills(packet)
        if guidance_skills:
            packet["guidance_skills"] = [_skill_packet_summary(skill) for skill in guidance_skills]
        fallback = _deterministic_decision(packet)
        report = dict(fallback.report)
        diagnostics: list[dict[str, Any]] = []

        if self.planning_client is not None:
            try:
                llm_report = _normalize_report(
                    self.planning_client.chat_json(
                        [
                            {"role": "system", "content": SYSTEM_PROMPT},
                            {"role": "user", "content": json.dumps(packet, ensure_ascii=False)},
                        ],
                        temperature=0.0,
                    )
                )
                report = _merge_reports(fallback.report, llm_report)
                usage = getattr(self.planning_client, "last_usage", None)
                if trace_id and self.trace_store and usage is not None:
                    self.trace_store.append_llm_call(
                        trace_id,
                        agent="postprocess_decision_agent",
                        stage="decide",
                        model=getattr(self.planning_client, "model", None),
                        usage=usage,
                    )
            except Exception as exc:
                diagnostics.append(
                    {
                        "type": "postprocess_decision_llm_failed",
                        "exception_type": type(exc).__name__,
                        "message": str(exc),
                    }
                )

        result = PostprocessDecisionResult(
            decision=_normalize_decision(report.get("decision")),
            confidence=_safe_confidence(report.get("confidence")),
            reason=str(report.get("reason") or fallback.reason),
            report=report,
            diagnostics=diagnostics,
        )
        if trace_id and self.trace_store:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "postprocess_decision_agent_finished",
                    "case_path": str(case_path),
                    "decision": result.decision,
                    "confidence": result.confidence,
                    "reason": result.reason,
                    "report": result.report,
                    "diagnostics": result.diagnostics,
                },
            )
        return result


def _decision_packet(
    case_path: str | Path,
    *,
    execution: MCPResult,
    comparison: MCPResult,
    convergence_assessment: dict[str, Any] | None,
    history: list[dict[str, Any]],
) -> dict[str, Any]:
    series = [
        _compact_series(item)
        for item in comparison.artifacts.get("series_comparisons", []) or []
        if isinstance(item, dict)
    ]
    latest_mare = _first_numeric(series, "mean_abs_relative_error")
    latest_primary = _first_primary_metric(series)
    history_mares = _history_mares(history[-8:])
    history_primary_values = _history_metric_values(
        history[-8:],
        latest_primary.get("metric") if latest_primary else "mean_abs_relative_error",
    )
    return {
        "schema": "evocfd.postprocess_decision_packet.v1",
        "case_path": str(case_path),
        "execution": {
            "status": execution.status,
            "solver": execution.artifacts.get("solver"),
            "run_metrics": _compact_run_metrics(execution),
            "diagnostics": execution.diagnostics,
        },
        "postprocess": {
            "status": comparison.status,
            "summary": comparison.artifacts.get("summary"),
            "quality_mode": comparison.artifacts.get("quality_mode"),
            "series": series,
            "physical_feedback": comparison.artifacts.get("physical_feedback", []),
        },
        "numerical_controls": _numerical_controls_summary(Path(case_path)),
        "convergence": convergence_assessment or {},
        "history": history[-8:],
        "trend_summary": _trend_summary(
            latest_mare=latest_mare,
            history_mares=history_mares,
            latest_primary=latest_primary,
            history_primary_values=history_primary_values,
            convergence=convergence_assessment or {},
        ),
    }


def _compact_series(item: dict[str, Any]) -> dict[str, Any]:
    bias = item.get("bias") if isinstance(item.get("bias"), dict) else {}
    shape = item.get("shape") if isinstance(item.get("shape"), dict) else {}
    return {
        "series_id": item.get("series_id"),
        "status": item.get("status"),
        "quantity": item.get("quantity"),
        "rmse": item.get("rmse"),
        "quality_primary_metric": item.get("quality_primary_metric"),
        "pass_rmse": item.get("pass_rmse"),
        "pass_relative": item.get("pass_relative"),
        "mean_abs_relative_error": item.get("mean_abs_relative_error"),
        "mean_signed_relative_error": item.get("mean_signed_relative_error"),
        "bias_percent": bias.get("mean_signed_relative_error_percent"),
        "bias_direction": bias.get("direction"),
        "tolerance_rmse": item.get("tolerance_rmse"),
        "tolerance_mean_abs_relative": item.get("tolerance_mean_abs_relative"),
        "relative_error_reference_floor": item.get("relative_error_reference_floor"),
        "relative_error_excluded_points": item.get("relative_error_excluded_points"),
        "paired_points": item.get("paired_points"),
        "actual_range": item.get("actual_range"),
        "reference_range": item.get("reference_range"),
        "constant_like_actual": shape.get("constant_like_actual"),
        "downstream_constant_like_actual": shape.get("downstream_constant_like_actual"),
        "actual_variation_ratio": shape.get("actual_variation_ratio"),
        "reference_variation_ratio": shape.get("reference_variation_ratio"),
        "actual_downstream_variation_ratio": shape.get("actual_downstream_variation_ratio"),
        "reference_downstream_variation_ratio": shape.get("reference_downstream_variation_ratio"),
    }


def _compact_run_metrics(execution: MCPResult) -> dict[str, Any]:
    keys = (
        "last_time",
        "solver_step_count",
        "solver_end_reached",
        "runtime_seconds",
        "timeout_seconds",
        "current_time",
        "end_time",
        "progress_fraction",
    )
    return {key: execution.artifacts.get(key) for key in keys if key in execution.artifacts}


def _trend_summary(
    *,
    latest_mare: float | None,
    history_mares: list[float],
    latest_primary: dict[str, Any] | None,
    history_primary_values: list[float],
    convergence: dict[str, Any],
) -> dict[str, Any]:
    previous = history_mares[-1] if history_mares else None
    latest_primary_value = _as_float(latest_primary.get("value")) if isinstance(latest_primary, dict) else None
    primary_previous = history_primary_values[-1] if history_primary_values else None
    primary_relative_change = None
    primary_improving = None
    if latest_primary_value is not None and primary_previous not in (None, 0):
        primary_relative_change = (latest_primary_value - primary_previous) / abs(primary_previous)
        primary_improving = latest_primary_value <= primary_previous * 1.02
    relative_change = None
    improving = None
    if latest_mare is not None and previous not in (None, 0):
        relative_change = (latest_mare - previous) / abs(previous)
        improving = latest_mare <= previous * 1.02
    return {
        "latest_mean_abs_relative_error": latest_mare,
        "previous_mean_abs_relative_error": previous,
        "primary_metric": (
            latest_primary.get("metric")
            if isinstance(latest_primary, dict)
            else "mean_abs_relative_error"
        ),
        "latest_primary_metric_value": latest_primary_value,
        "previous_primary_metric_value": primary_previous,
        "primary_metric_tolerance": (
            latest_primary.get("tolerance") if isinstance(latest_primary, dict) else None
        ),
        "primary_relative_change_from_previous": primary_relative_change,
        "primary_improving_or_flat": primary_improving,
        "relative_change_from_previous": relative_change,
        "improving_or_flat": improving,
        "converged": bool(convergence.get("converged")) or str(convergence.get("status") or "").lower() == "converged",
        "high_continuity": _high_continuity(convergence),
        "numerical_stress": _numerical_stress(convergence),
    }


def _postprocess_decision_guidance_skills(packet: dict[str, Any]) -> list[Skill]:
    skills: list[Skill] = []
    if _stalled_scheme_guidance_applies(packet):
        skills.append(_postprocess_stalled_scheme_guidance_skill(packet))
    return skills


def _stalled_scheme_guidance_applies(packet: dict[str, Any]) -> bool:
    convergence = packet.get("convergence") if isinstance(packet.get("convergence"), dict) else {}
    trend = convergence.get("postprocess_trend_review") if isinstance(convergence, dict) else None
    if not isinstance(trend, dict) or str(trend.get("status") or "").lower() != "stalled":
        return False
    if str(trend.get("quantity") or "").strip().lower() not in {"", "cp"}:
        return False
    schemes = convergence.get("fv_schemes_accuracy") if isinstance(convergence, dict) else {}
    if not isinstance(schemes, dict):
        return True
    upwind_entries = [str(item) for item in schemes.get("upwind_entries") or []]
    linear_missing = [str(item) for item in schemes.get("linear_upwind_missing") or []]
    active_entries = [str(item) for item in schemes.get("active_transport_entries") or []]
    scheme_text = json.dumps(
        {
            "upwind_entries": upwind_entries,
            "linear_upwind_missing": linear_missing,
            "active_transport_entries": active_entries,
            "div_schemes": schemes.get("div_schemes", {}),
        },
        ensure_ascii=False,
        default=str,
    ).lower()
    return "div(phi,u)" in scheme_text or "upwind" in scheme_text or bool(linear_missing)


def _postprocess_stalled_scheme_guidance_skill(packet: dict[str, Any]) -> Skill:
    convergence = packet.get("convergence") if isinstance(packet.get("convergence"), dict) else {}
    schemes = convergence.get("fv_schemes_accuracy") if isinstance(convergence.get("fv_schemes_accuracy"), dict) else {}
    active_entries = [
        str(item)
        for item in schemes.get("active_transport_entries", [])
        if str(item).strip()
    ]
    repair_focus = ["audit div(phi,U) convection scheme accuracy"]
    repair_focus.extend(f"audit {entry} convection scheme accuracy" for entry in active_entries)
    if schemes.get("stale_turbulence_entries"):
        repair_focus.append("remove stale inactive turbulence divSchemes entries")
    repair_focus.append(
        "prefer a reversible scheme-quality repair when first-order upwind is limiting Cp shape"
    )
    repair_focus.append("compare fvSchemes against the requested turbulence model")
    return Skill(
        skill_id=POSTPROCESS_STALLED_SCHEME_GUIDANCE_SKILL_ID,
        skill_type="workflow",
        intent=(
            "When a Cp reference target has stalled before strict convergence, choose numerical/scheme "
            "quality review instead of blind continuation."
        ),
        retrieval_keys={
            "scope_level": "case_pattern",
            "error_types": ["postprocess_trend_stalled"],
            "files": ["system/fvSchemes"],
            "target_entries": ["divSchemes"],
            "task_tags": ["postprocess_feedback", "cp_reference", "scheme_accuracy"],
        },
        policy={
            "skill_mode": "guidance",
            "required_evidence": [
                "postprocess_trend_review.status=stalled",
                "quantity=Cp",
                "convergence.status!=converged",
            ],
            "allowed_tools": ["inspect_numerical_settings", "read_openfoam_file"],
            "risk": {
                "level": "low",
                "mutation_type": "decision_guidance",
                "can_modify_case": False,
                "requires_llm_confirmation": False,
            },
            "recommended_decision": "stabilize_numerics",
            "recommended_next": {
                "additional_time": None,
                "selected_time": None,
                "repair_focus": repair_focus,
            },
        },
        validation_protocol=[
            "Confirm the postprocess trend compares compatible checkpoints.",
            "Inspect active divSchemes for U and turbulence transport before changing physical setup.",
            "Do not use this guidance when the solver is already strictly converged and the mismatch is purely physical.",
        ],
    )


def _skill_packet_summary(skill: Skill) -> dict[str, Any]:
    return {
        "skill_id": skill.skill_id,
        "skill_type": skill.skill_type,
        "intent": skill.intent,
        "skill_mode": skill.policy.get("skill_mode"),
        "required_evidence": skill.policy.get("required_evidence", []),
        "recommended_decision": skill.policy.get("recommended_decision"),
        "recommended_next": skill.policy.get("recommended_next", {}),
        "validation_protocol": skill.validation_protocol,
    }


def _active_guidance_skill(packet: dict[str, Any], skill_id: str) -> dict[str, Any] | None:
    for item in packet.get("guidance_skills", []) or []:
        if isinstance(item, dict) and item.get("skill_id") == skill_id:
            return item
    return None


def _deterministic_decision(packet: dict[str, Any]) -> PostprocessDecisionResult:
    post = packet.get("postprocess") if isinstance(packet.get("postprocess"), dict) else {}
    summary = post.get("summary") if isinstance(post.get("summary"), dict) else {}
    convergence = packet.get("convergence") if isinstance(packet.get("convergence"), dict) else {}
    numerical_controls = packet.get("numerical_controls") if isinstance(packet.get("numerical_controls"), dict) else {}
    series = [item for item in post.get("series", []) or [] if isinstance(item, dict)]
    history = [item for item in packet.get("history", []) or [] if isinstance(item, dict)]

    if summary.get("failed") == 0 and summary.get("missing") == 0 and summary.get("total", 0) != 0:
        return _result("accept", 0.9, "postprocess metrics satisfy all requested tolerances")
    if summary.get("missing"):
        return _result("insufficient_evidence", 0.7, "postprocess comparison is missing required metrics or series")

    latest_mare = _first_numeric(series, "mean_abs_relative_error")
    latest_primary = _first_primary_metric(series)
    latest_metric = (
        str(latest_primary.get("metric") or "mean_abs_relative_error")
        if latest_primary
        else "mean_abs_relative_error"
    )
    latest_value = _as_float(latest_primary.get("value")) if latest_primary else latest_mare
    tolerance = _as_float(latest_primary.get("tolerance")) if latest_primary else _first_numeric(series, "tolerance_mean_abs_relative")
    history_mares = _history_mares(history)
    history_values = _history_metric_values(history, latest_metric)
    best_history = min(history_values) if history_values else None
    converged = bool(convergence.get("converged")) or str(convergence.get("status") or "").lower() == "converged"
    high_continuity = _high_continuity(convergence)
    numerical_stress = _numerical_stress(convergence)
    stalled_scheme_guidance = _active_guidance_skill(
        packet,
        POSTPROCESS_STALLED_SCHEME_GUIDANCE_SKILL_ID,
    )

    if numerical_stress:
        return _result("stabilize_numerics", 0.82, "convergence evidence reports numerical-stability stress")
    if high_continuity:
        return _result("stabilize_numerics", 0.78, "continuity or numerical-stability indicators remain high")
    if best_history is not None and latest_value is not None:
        if tolerance is not None and best_history <= tolerance and latest_value > best_history * 1.25:
            return _result("select_best_checkpoint", 0.74, "a previous checkpoint satisfies the target better than the latest result")
        if latest_value > best_history * 1.5:
            return _result("select_best_checkpoint", 0.69, f"a previous checkpoint has a clearly better {latest_metric} than the latest result")
    if (
        converged
        and _converged_by_residual_plateau(convergence)
        and latest_value is not None
        and _metric_effectively_improving(history_values, latest_value)
    ):
        return _result(
            "continue_solver",
            0.75,
            "reference-curve error is still effectively decreasing, so continue from latest time before physical repair",
            report_updates={
                "postprocess_progress_overrides_residual_plateau": True,
                "postprocess_progress_min_relative_improvement": POSTPROCESS_EFFECTIVE_RELATIVE_IMPROVEMENT,
            },
        )
    if not converged:
        if stalled_scheme_guidance is not None:
            repair_focus = list(
                stalled_scheme_guidance.get("recommended_next", {}).get("repair_focus", [])
                if isinstance(stalled_scheme_guidance.get("recommended_next"), dict)
                else []
            )
            return _result(
                "stabilize_numerics",
                0.81,
                "postprocess target improvement has stalled before strict convergence; audit numerical scheme quality before more continuation",
                guidance_skill=stalled_scheme_guidance,
                recommended_next={
                    "additional_time": None,
                    "selected_time": None,
                    "repair_focus": repair_focus
                    or [
                        "audit div(phi,U) convection scheme accuracy",
                        "audit active turbulence transport convection scheme accuracy",
                        "compare fvSchemes against the requested turbulence model",
                    ],
                },
            )
        if (
            _over_conservative_numerical_controls(numerical_controls)
            and _severe_postprocess_mismatch(series, post.get("physical_feedback"), latest_mare, tolerance)
            and _slow_postprocess_improvement(history_mares, latest_mare)
        ):
            return _result(
                "stabilize_numerics",
                0.79,
                "solver controls appear over-damped while severe curve mismatch is improving too slowly; audit or relax numerical stabilization before more continuation",
                recommended_next={
                    "additional_time": None,
                    "selected_time": None,
                    "repair_focus": [
                        "audit over-conservative SIMPLE relaxation factors",
                        "prefer reversible numerical-control changes over further damping",
                        "check whether curve-shape mismatch persists after less damped continuation",
                    ],
                },
            )
        if latest_value is None or _metric_improving(history_values, latest_value):
            return _result("continue_solver", 0.76, "solver is not converged and postprocess evidence does not justify physics repair yet")
        return _result("stabilize_numerics", 0.62, "solver is not converged and postprocess improvement has stalled")
    if series and all(str(item.get("status") or "").lower() == "pass" for item in series):
        return _result("accept", 0.84, "latest postprocess metrics are within all requested tolerances")
    return _result("physical_repair", 0.68, "solver appears settled but postprocess mismatch persists")


def _result(
    decision: PostprocessDecision,
    confidence: float,
    reason: str,
    *,
    recommended_next: dict[str, Any] | None = None,
    guidance_skill: dict[str, Any] | None = None,
    report_updates: dict[str, Any] | None = None,
) -> PostprocessDecisionResult:
    guidance_skills = [guidance_skill] if guidance_skill is not None else []
    report = {
        "decision": decision,
        "confidence": confidence,
        "reason": reason,
        "recommended_next": recommended_next or {},
        "guidance_skill_id": guidance_skill.get("skill_id") if guidance_skill else None,
        "guidance_skills": guidance_skills,
        "source": "deterministic_fallback",
    }
    if report_updates:
        report.update(report_updates)
    return PostprocessDecisionResult(
        decision=decision,
        confidence=confidence,
        reason=reason,
        report=report,
    )


def _normalize_report(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {
        "decision": _normalize_decision(raw.get("decision")),
        "confidence": _safe_confidence(raw.get("confidence")),
        "reason": str(raw.get("reason") or ""),
        "evidence": raw.get("evidence") if isinstance(raw.get("evidence"), list) else [],
        "recommended_next": raw.get("recommended_next") if isinstance(raw.get("recommended_next"), dict) else {},
        "source": "llm",
    }


def _merge_reports(fallback: dict[str, Any], llm: dict[str, Any]) -> dict[str, Any]:
    if not llm.get("decision"):
        return fallback
    if fallback.get("decision") == "stabilize_numerics" and llm.get("decision") == "continue_solver":
        merged = dict(fallback)
        merged["llm_decision_overridden"] = llm.get("decision")
        merged["llm_reason"] = llm.get("reason")
        return merged
    if (
        fallback.get("decision") == "continue_solver"
        and llm.get("decision") == "physical_repair"
        and fallback.get("postprocess_progress_overrides_residual_plateau")
    ):
        merged = dict(fallback)
        merged["llm_decision_overridden"] = llm.get("decision")
        merged["llm_reason"] = llm.get("reason")
        return merged
    merged = dict(llm)
    for key in ("guidance_skill_id", "guidance_skills"):
        if fallback.get(key) and not merged.get(key):
            merged[key] = fallback[key]
    if not merged.get("recommended_next") and fallback.get("recommended_next"):
        merged["recommended_next"] = fallback["recommended_next"]
    merged["fallback_decision"] = fallback.get("decision")
    merged["fallback_reason"] = fallback.get("reason")
    return merged


def _normalize_decision(value: Any) -> PostprocessDecision:
    text = str(value or "").strip().lower()
    allowed = {
        "accept",
        "continue_solver",
        "stabilize_numerics",
        "physical_repair",
        "select_best_checkpoint",
        "insufficient_evidence",
    }
    if text in allowed:
        return text  # type: ignore[return-value]
    return "insufficient_evidence"


def _safe_confidence(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, number))


def _first_numeric(items: list[dict[str, Any]], key: str) -> float | None:
    for item in items:
        value = _as_float(item.get(key))
        if value is not None:
            return value
    return None


def _first_primary_metric(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    for item in items:
        metric = _series_primary_metric_name(item)
        value = _as_float(item.get(metric))
        if value is None:
            continue
        tolerance_key = "tolerance_rmse" if metric == "rmse" else "tolerance_mean_abs_relative"
        return {
            "metric": metric,
            "value": value,
            "tolerance": _as_float(item.get(tolerance_key)),
        }
    return None


def _series_primary_metric_name(series: dict[str, Any]) -> str:
    metric = str(series.get("quality_primary_metric") or "").strip().lower()
    if metric in {"rmse", "mean_abs_relative_error"}:
        return metric
    return "mean_abs_relative_error"


def _history_mares(history: list[dict[str, Any]]) -> list[float]:
    values: list[float] = []
    for record in history:
        for series in record.get("series", []) or []:
            if not isinstance(series, dict):
                continue
            value = _as_float(series.get("mean_abs_relative_error"))
            if value is not None:
                values.append(value)
                break
    return values


def _history_metric_values(history: list[dict[str, Any]], metric: str) -> list[float]:
    values: list[float] = []
    for record in history:
        for series in record.get("series", []) or []:
            if not isinstance(series, dict):
                continue
            value = _as_float(series.get(metric))
            if value is not None:
                values.append(value)
                break
    return values


def _metric_improving(history_values: list[float], latest: float) -> bool:
    if not history_values:
        return True
    previous = history_values[-1]
    return latest <= previous * 1.02


def _metric_effectively_improving(history_values: list[float], latest: float) -> bool:
    if not history_values:
        return False
    previous = history_values[-1]
    if previous <= 0:
        return False
    relative_improvement = (previous - latest) / abs(previous)
    return relative_improvement >= POSTPROCESS_EFFECTIVE_RELATIVE_IMPROVEMENT


def _converged_by_residual_plateau(convergence: dict[str, Any]) -> bool:
    trend = convergence.get("residual_trend") if isinstance(convergence.get("residual_trend"), dict) else {}
    return (
        str(trend.get("state") or "").lower() == "plateau"
        and bool(trend.get("accepted"))
        and not bool(trend.get("residual_reference_satisfied"))
    )


def _high_continuity(convergence: dict[str, Any]) -> bool:
    for key in ("max_latest_continuity_error", "max_continuity_error"):
        value = _as_float(convergence.get(key))
        if value is not None and abs(value) >= 1e4:
            return True
    latest = convergence.get("latest_continuity")
    if isinstance(latest, dict):
        value = _as_float(latest.get("sum_local"))
        if value is not None and abs(value) >= 1e-3:
            return True
    return False


def _numerical_stress(convergence: dict[str, Any]) -> bool:
    if convergence.get("recommended_action") in {
        "numerical_stabilization_before_continuation",
        "numerical_efficiency_review_before_continuation",
        "numerical_or_scheme_quality_review_before_more_continuation",
    }:
        return True
    numerical_efficiency = convergence.get("numerical_efficiency")
    if isinstance(numerical_efficiency, dict) and numerical_efficiency.get("present"):
        return True
    numerical_stability = convergence.get("numerical_stability")
    return isinstance(numerical_stability, dict) and bool(numerical_stability.get("present"))


def _numerical_controls_summary(case_path: Path) -> dict[str, Any]:
    fv_solution = case_path / "system" / "fvSolution"
    if not fv_solution.is_file():
        return {"available": False}
    try:
        text = fv_solution.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"available": False, "error": type(exc).__name__}
    relaxations = {
        name: value
        for name, value in (
            ("p", _dict_scalar_value(text, "relaxationFactors", "p")),
            ("U", _dict_scalar_value(text, "relaxationFactors", "U")),
            ("nuTilda", _dict_scalar_value(text, "relaxationFactors", "nuTilda")),
        )
        if value is not None
    }
    return {
        "available": True,
        "relaxation_factors": relaxations,
        "over_conservative": _relaxation_is_over_conservative(relaxations),
    }


def _dict_scalar_value(text: str, parent: str, key: str) -> float | None:
    parent_index = text.find(parent)
    if parent_index < 0:
        return None
    search = text[parent_index:]
    marker = f"{key}"
    marker_index = search.find(marker)
    while marker_index >= 0:
        before = search[marker_index - 1] if marker_index > 0 else "\n"
        after_index = marker_index + len(marker)
        after = search[after_index] if after_index < len(search) else " "
        if before.isspace() and after.isspace():
            tail = search[after_index:]
            token = tail.strip().split(";", 1)[0].strip().split(None, 1)[0]
            return _as_float(token)
        marker_index = search.find(marker, marker_index + len(marker))
    return None


def _relaxation_is_over_conservative(relaxations: dict[str, float]) -> bool:
    p_relax = relaxations.get("p")
    u_relax = relaxations.get("U")
    nutilda_relax = relaxations.get("nuTilda")
    return (
        (p_relax is not None and p_relax <= 0.1)
        or (u_relax is not None and u_relax <= 0.3)
        or (nutilda_relax is not None and nutilda_relax <= 0.5)
    )


def _over_conservative_numerical_controls(numerical_controls: dict[str, Any]) -> bool:
    return bool(numerical_controls.get("over_conservative"))


def _severe_postprocess_mismatch(
    series: list[dict[str, Any]],
    physical_feedback: Any,
    latest_mare: float | None,
    tolerance: float | None,
) -> bool:
    if latest_mare is None:
        return False
    severe_error = latest_mare >= max((tolerance or 0.05) * 5.0, 0.25)
    if not severe_error:
        return False
    return _curve_shape_is_suspicious(series, physical_feedback) or _large_signed_bias(series, physical_feedback)


def _curve_shape_is_suspicious(series: list[dict[str, Any]], physical_feedback: Any) -> bool:
    for item in series:
        if item.get("constant_like_actual") or item.get("downstream_constant_like_actual"):
            return True
    if isinstance(physical_feedback, list):
        for item in physical_feedback:
            if not isinstance(item, dict):
                continue
            if item.get("constant_like_actual") or item.get("downstream_constant_like_actual"):
                return True
    return False


def _large_signed_bias(series: list[dict[str, Any]], physical_feedback: Any) -> bool:
    for item in series:
        bias = _as_float(item.get("bias_percent"))
        if bias is not None and abs(bias) >= 50.0:
            return True
    if isinstance(physical_feedback, list):
        for item in physical_feedback:
            if not isinstance(item, dict):
                continue
            bias = _as_float(item.get("bias_percent"))
            if bias is not None and abs(bias) >= 50.0:
                return True
    return False


def _slow_postprocess_improvement(history_values: list[float], latest: float | None) -> bool:
    if latest is None or not history_values:
        return False
    previous = history_values[-1]
    if previous == 0:
        return False
    improvement_fraction = (previous - latest) / abs(previous)
    return improvement_fraction < 0.15


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
