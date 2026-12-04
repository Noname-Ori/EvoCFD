from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from evocfd.contracts import MCPResult
from evocfd.mcp_server import MCPDispatcher
from evocfd.traces import TraceStore


class JsonChatClient(Protocol):
    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class NumericalDiagnosticResult:
    status: str
    report: dict[str, Any] = field(default_factory=dict)
    results: list[MCPResult] = field(default_factory=list)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


SYSTEM_PROMPT = """You are the EvoCFD numerical-stability diagnostic agent.
You diagnose runtime numerical instability, not ordinary OpenFOAM dictionary repair.
Return only JSON:
{
  "status": "diagnosis_only" | "bounded_repair_possible" | "insufficient_evidence",
  "summary": "short diagnosis",
  "hypotheses": [
    {"cause": "...", "evidence": "...", "confidence": 0.0}
  ],
  "required_inspections": ["..."],
  "safe_actions": ["..."],
  "unsafe_actions": ["..."]
}
Rules:
- Treat FPE, NaN, and continuity explosions as symptoms.
- Do not invent physical values, freestream conditions, turbulence quantities, or transport properties.
- Only call a repair bounded when current files contain direct evidence of a mechanical inconsistency.
- Use checkMesh evidence when present. If mesh quality fails or has severe risk flags, report that before proposing fvSolution/fvSchemes edits.
- If the evidence only shows divergence after several steps, prefer diagnosis_only.
"""


class NumericalStabilityDiagnosticAgent:
    def __init__(
        self,
        dispatcher: MCPDispatcher,
        *,
        trace_store: TraceStore | None = None,
        planning_client: JsonChatClient | None = None,
    ) -> None:
        self.dispatcher = dispatcher
        self.trace_store = trace_store
        self.planning_client = planning_client

    def diagnose(
        self,
        case_path: str | Path,
        execution_result: MCPResult,
        *,
        trace_id: str | None = None,
    ) -> NumericalDiagnosticResult:
        root = Path(case_path)
        log_files = [str(item) for item in execution_result.artifacts.get("log_files", []) or []]
        if execution_result.artifacts.get("log_path") and not log_files:
            log_files = [str(execution_result.artifacts["log_path"])]
        if trace_id and self.trace_store:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "numerical_diagnostic_started",
                    "case_path": str(root),
                    "log_files": log_files,
                    "execution_diagnostics": execution_result.diagnostics,
                },
            )

        results: list[MCPResult] = []
        for tool_name, arguments in [
            ("inspect_case", {"case_path": str(root)}),
            ("inspect_mesh_boundary", {"case_path": str(root)}),
            ("infer_patch_roles", {"case_path": str(root)}),
            ("inspect_initial_fields", {"case_path": str(root)}),
            ("inspect_numerical_settings", {"case_path": str(root)}),
            ("inspect_boundary_condition_health", {"case_path": str(root)}),
            ("validate_case_static", {"case_path": str(root)}),
            (
                "run_openfoam_utility",
                {
                    "case_path": str(root),
                    "utility": "checkMesh",
                    "backend": execution_result.artifacts.get("backend", "auto"),
                    "timeout_seconds": 60,
                    "log_suffix": "numerical_diagnostic",
                },
            ),
        ]:
            result = self.dispatcher.dispatch(tool_name, arguments, trace_id=trace_id)
            results.append(result)
            if tool_name == "run_openfoam_utility" and result.artifacts.get("log_path"):
                results.append(
                    self.dispatcher.dispatch(
                        "summarize_check_mesh_log",
                        {"log_path": result.artifacts["log_path"]},
                        trace_id=trace_id,
                    )
                )
        for log_path in log_files[:2]:
            results.append(
                self.dispatcher.dispatch(
                    "summarize_residual_instability",
                    {"log_path": log_path},
                    trace_id=trace_id,
                )
            )
            results.append(
                self.dispatcher.dispatch(
                    "analyze_solver_log",
                    {"log_path": log_path, "solver": execution_result.artifacts.get("solver")},
                    trace_id=trace_id,
                )
            )

        evidence_packet = _evidence_packet(execution_result, results)
        deterministic_report = _deterministic_report(evidence_packet)
        report = deterministic_report
        diagnostics: list[dict[str, Any]] = []
        if self.planning_client and deterministic_report.get("status") != "bounded_repair_possible":
            try:
                llm_packet = _bounded_llm_evidence_packet(evidence_packet)
                llm_report = _normalize_llm_report(self.planning_client.chat_json(
                    [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": json.dumps(llm_packet, ensure_ascii=False)},
                    ],
                    temperature=0.0,
                ))
                report = _merge_diagnostic_reports(deterministic_report, llm_report)
                usage = getattr(self.planning_client, "last_usage", None)
                if trace_id and self.trace_store and usage is not None:
                    self.trace_store.append_llm_call(
                        trace_id,
                        agent="numerical_stability_diagnostic_agent",
                        stage="diagnose",
                        model=getattr(self.planning_client, "model", None),
                        usage=usage,
                    )
            except Exception as exc:
                diagnostics.append(
                    {
                        "type": "numerical_diagnostic_llm_failed",
                        "exception_type": type(exc).__name__,
                        "message": str(exc),
                    }
                )
        status = str(report.get("status") or "diagnosis_only")
        if status not in {"diagnosis_only", "bounded_repair_possible", "insufficient_evidence"}:
            status = "diagnosis_only"
            report["status"] = status
        if trace_id and self.trace_store:
            self.trace_store.append_workflow_event(
                trace_id,
                {
                    "type": "numerical_diagnostic_finished",
                    "status": status,
                    "summary": report.get("summary"),
                    "hypotheses": report.get("hypotheses", []),
                    "safe_actions": report.get("safe_actions", []),
                    "unsafe_actions": report.get("unsafe_actions", []),
                    "diagnostics": diagnostics,
                },
            )
        return NumericalDiagnosticResult(status=status, report=report, results=results, diagnostics=diagnostics)


def _evidence_packet(execution_result: MCPResult, results: list[MCPResult]) -> dict[str, Any]:
    packet: dict[str, Any] = {
        "execution": execution_result.model_dump(mode="json"),
        "case": {},
        "mesh_boundary": {},
        "patch_roles": {},
        "initial_fields": {},
        "numerical_settings": {},
        "boundary_condition_health": {},
        "static_validation": {},
        "mesh_quality": {},
        "log_summaries": [],
        "failure_signatures": [],
    }
    for result in results:
        if result.tool_name == "inspect_case":
            packet["case"] = result.artifacts
        elif result.tool_name == "inspect_mesh_boundary":
            packet["mesh_boundary"] = result.artifacts
        elif result.tool_name == "infer_patch_roles":
            packet["patch_roles"] = result.artifacts
        elif result.tool_name == "inspect_initial_fields":
            packet["initial_fields"] = result.artifacts
        elif result.tool_name == "inspect_numerical_settings":
            packet["numerical_settings"] = result.artifacts
        elif result.tool_name == "inspect_boundary_condition_health":
            packet["boundary_condition_health"] = result.artifacts
        elif result.tool_name == "validate_case_static":
            packet["static_validation"] = result.model_dump(mode="json")
        elif result.tool_name == "summarize_check_mesh_log":
            packet["mesh_quality"] = result.artifacts
        elif result.tool_name == "summarize_residual_instability":
            packet["log_summaries"].append(result.artifacts)
        elif result.tool_name == "analyze_solver_log":
            packet["failure_signatures"].extend(result.artifacts.get("failure_signatures", []))
    return packet


def _bounded_llm_evidence_packet(packet: dict[str, Any]) -> dict[str, Any]:
    """Keep diagnostic prompts bounded even when fields/log tails are huge."""
    text_limit = 6000
    list_limit = 80

    def compact(value: Any) -> Any:
        if isinstance(value, str):
            return value if len(value) <= text_limit else f"{value[:text_limit]}\n...[truncated {len(value) - text_limit} chars]"
        if isinstance(value, list):
            compacted = [compact(item) for item in value[:list_limit]]
            if len(value) > list_limit:
                compacted.append({"truncated_items": len(value) - list_limit})
            return compacted
        if isinstance(value, dict):
            return {str(key): compact(item) for key, item in value.items()}
        return value

    return compact(packet)


def _deterministic_report(packet: dict[str, Any]) -> dict[str, Any]:
    indicators = {}
    if packet.get("log_summaries"):
        indicators = packet["log_summaries"][-1].get("instability_indicators", {})
    static_status = (packet.get("static_validation") or {}).get("status")
    mesh_quality = packet.get("mesh_quality") or {}
    mesh_risk_flags = mesh_quality.get("risk_flags") if isinstance(mesh_quality, dict) else []
    boundary_health = packet.get("boundary_condition_health") or {}
    boundary_risks = boundary_health.get("risks") if isinstance(boundary_health, dict) else []
    bounded_actions = _bounded_numerical_stabilization_actions(packet)
    direct_boundary_risks = [
        risk
        for risk in boundary_risks
        if isinstance(risk, dict)
        and risk.get("severity") == "high"
        and risk.get("type")
        in {
            "freestream_velocity_zero_vector",
            "inlet_velocity_initial_jump",
            "velocity_internal_field_exceeds_zero_boundary_values",
        }
    ] if isinstance(boundary_risks, list) else []
    if direct_boundary_risks and indicators.get("has_fpe"):
        bounded_actions = _bounded_internal_field_initialization_actions(direct_boundary_risks)
    turbulence_bounding_fields = [
        str(field)
        for field in (indicators.get("turbulence_bounding_fields") or [])
    ]
    has_turbulence_bounding_fpe = bool(turbulence_bounding_fields) and bool(indicators.get("has_fpe"))
    hypotheses = []
    if indicators.get("max_continuity_error"):
        hypotheses.append(
            {
                "cause": "pressure-velocity solution is numerically diverging after startup",
                "evidence": f"continuity error reached {indicators.get('max_continuity_error')}",
                "confidence": 0.72,
            }
        )
    if indicators.get("high_iteration_fields"):
        hypotheses.append(
            {
                "cause": "linear solver stress before failure",
                "evidence": f"high-iteration fields: {', '.join(indicators.get('high_iteration_fields') or [])}",
                "confidence": 0.58,
            }
        )
    if indicators.get("max_pressure_control_pmax"):
        hypotheses.append(
            {
                "cause": "pressure field is overshooting pressureControl limits before failure",
                "evidence": f"pressureControl reported p max {indicators.get('max_pressure_control_pmax')}",
                "confidence": 0.74,
            }
        )
    if indicators.get("has_fpe"):
        hypotheses.append(
            {
                "cause": "floating point exception after unstable iterations",
                "evidence": "solver log contains Foam::sigFpe/floating point exception evidence",
                "confidence": 0.7,
            }
        )
    if has_turbulence_bounding_fpe:
        hypotheses.append(
            {
                "cause": "negative turbulence field bounding precedes the floating point exception",
                "evidence": f"bounded turbulence fields before FPE: {', '.join(turbulence_bounding_fields)}",
                "confidence": 0.78,
            }
        )
    if static_status == "success":
        hypotheses.append(
            {
                "cause": "case is structurally valid but numerically unstable",
                "evidence": "static validation succeeded before the solver instability",
                "confidence": 0.65,
            }
        )
    if mesh_risk_flags:
        hypotheses.append(
            {
                "cause": "mesh quality may be contributing to numerical instability",
                "evidence": f"checkMesh risk flags: {', '.join(str(item) for item in mesh_risk_flags)}",
                "confidence": 0.62,
            }
        )
    if isinstance(boundary_risks, list):
        for risk in boundary_risks[:5]:
            if not isinstance(risk, dict):
                continue
            hypotheses.append(
                {
                    "cause": f"boundary-condition health risk: {risk.get('type')}",
                    "evidence": risk.get("message") or risk,
                    "confidence": 0.6 if risk.get("severity") == "high" else 0.4,
                }
            )
    status = (
        "bounded_repair_possible"
        if bounded_actions or (direct_boundary_risks and indicators.get("has_fpe"))
        else ("diagnosis_only" if hypotheses else "insufficient_evidence")
    )
    if direct_boundary_risks and indicators.get("has_fpe"):
        if bounded_actions:
            summary = (
                "Numerical instability has direct startup-field evidence: the velocity internalField and explicit boundary values are mechanically inconsistent."
            )
        else:
            summary = (
                "Numerical instability has direct boundary-condition evidence, but no bounded MCP repair is justified because no non-zero existing field value can be copied safely."
            )
    elif bounded_actions and has_turbulence_bounding_fpe:
        summary = (
            "Numerical instability has turbulence-field bounding evidence plus bounded mechanical stabilization evidence in fvSolution/fvSchemes."
        )
    elif bounded_actions:
        summary = "Numerical instability has bounded stabilization evidence: severe mesh non-orthogonality plus loose SIMPLE or overly corrected non-orthogonal controls."
    elif has_turbulence_bounding_fpe:
        summary = (
            "Numerical instability has turbulence-field bounding evidence before FPE; no generic bounded MCP repair is justified."
        )
    else:
        summary = "Numerical instability was diagnosed from solver-log evidence; no bounded file repair is justified yet."
    safe_actions = [
        "Record as setup_structurally_valid_but_numerically_unstable unless direct file inconsistency is found.",
        "Use a shorter smoke endTime only for test classification, not as a physical repair.",
    ]
    if bounded_actions:
        safe_actions.insert(
            0,
            "Apply the recommended bounded MCP action before any free-form fvSolution edit.",
        )
    if direct_boundary_risks and indicators.get("has_fpe"):
        safe_actions.insert(
            0,
            "Use repair planning with boundary_condition_health evidence before applying mesh-only numerical stabilization.",
        )
    if has_turbulence_bounding_fpe:
        safe_actions.insert(
            0,
            "Compare turbulence initial and boundary fields against reference/TMR setup before changing numerics.",
        )
    if any(isinstance(risk, dict) and risk.get("type") == "inlet_velocity_initial_jump" for risk in boundary_risks or []):
        safe_actions.insert(
            0,
            "Compare U internalField and inlet velocity against the requirement/reference before changing physical velocity.",
        )
    report = {
        "status": status,
        "summary": summary,
        "hypotheses": hypotheses,
        "required_inspections": [
            "Compare field boundary values against the TMR problem definition.",
            "Inspect checkMesh metrics and failed sections before changing numerical settings.",
            "Inspect fvSchemes/divSchemes for overly aggressive convection schemes.",
            "Inspect fvSolution/SIMPLE relaxationFactors and pressure solver behavior.",
            "Inspect boundary_condition_health risks before changing physical boundary values.",
            "Check whether reference-case initial turbulence values are physically appropriate for the new mesh.",
        ],
        "safe_actions": safe_actions,
        "unsafe_actions": [
            "Do not invent freestream velocity or turbulence quantities.",
            "Do not change turbulence model solely because FPE occurred.",
            "Do not promote a macro repair skill from this evidence alone.",
        ],
    }
    if isinstance(mesh_quality, dict) and mesh_quality:
        report["mesh_quality"] = mesh_quality
    if isinstance(boundary_health, dict) and boundary_health:
        report["boundary_condition_health"] = boundary_health
    if bounded_actions:
        report["recommended_mcp_actions"] = bounded_actions
    return report


def _normalize_llm_report(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": str(raw.get("status") or "diagnosis_only"),
        "summary": str(raw.get("summary") or "Numerical instability diagnosis."),
        "hypotheses": raw.get("hypotheses", []) if isinstance(raw.get("hypotheses"), list) else [],
        "required_inspections": raw.get("required_inspections", [])
        if isinstance(raw.get("required_inspections"), list)
        else [],
        "safe_actions": raw.get("safe_actions", []) if isinstance(raw.get("safe_actions"), list) else [],
        "unsafe_actions": raw.get("unsafe_actions", []) if isinstance(raw.get("unsafe_actions"), list) else [],
        "recommended_mcp_actions": raw.get("recommended_mcp_actions", [])
        if isinstance(raw.get("recommended_mcp_actions"), list)
        else [],
    }


def _merge_diagnostic_reports(deterministic: dict[str, Any], llm: dict[str, Any]) -> dict[str, Any]:
    if deterministic.get("status") != "bounded_repair_possible":
        return llm
    merged = dict(llm)
    merged["status"] = "bounded_repair_possible"
    merged["summary"] = deterministic.get("summary") or llm.get("summary")
    merged["recommended_mcp_actions"] = deterministic.get("recommended_mcp_actions", [])
    for key in ("mesh_quality", "boundary_condition_health"):
        if key in deterministic:
            merged[key] = deterministic[key]
    merged["safe_actions"] = _dedupe_list(
        [*(deterministic.get("safe_actions") or []), *(llm.get("safe_actions") or [])]
    )
    merged["unsafe_actions"] = _dedupe_list(
        [*(deterministic.get("unsafe_actions") or []), *(llm.get("unsafe_actions") or [])]
    )
    merged["hypotheses"] = [*(deterministic.get("hypotheses") or []), *(llm.get("hypotheses") or [])]
    return merged


def _bounded_numerical_stabilization_actions(packet: dict[str, Any]) -> list[dict[str, Any]]:
    actions = []
    positive_energy_action = _bounded_positive_thermo_energy_action(packet)
    if positive_energy_action:
        actions.append(positive_energy_action)
    rho_central_smoke_action = _bounded_rhocentral_smoke_controls_action(packet)
    if rho_central_smoke_action:
        actions.append(rho_central_smoke_action)
    transient_ddt_action = _bounded_transient_ddt_action(packet)
    if transient_ddt_action:
        actions.append(transient_ddt_action)
    pressure_solver_action = _bounded_pressure_solver_fallback_action(packet)
    if pressure_solver_action:
        actions.append(pressure_solver_action)
    simplefoam_pressure_action = _simplefoam_pressure_gamg_runaway_fallback_action(packet)
    if simplefoam_pressure_action:
        actions.append(simplefoam_pressure_action)
    transonic_pressure_action = _transonic_asymmetric_pressure_fallback_action(packet)
    if transonic_pressure_action:
        actions.append(transonic_pressure_action)
    symmetric_dilu_action = _bounded_symmetric_dilu_pressure_action(packet)
    if symmetric_dilu_action:
        actions.append(symmetric_dilu_action)
    spalart_allmaras_action = _spalart_allmaras_nutilda_transport_action(packet)
    if spalart_allmaras_action:
        actions.append(spalart_allmaras_action)
    transport_solver_action = _simplefoam_transport_solver_fallback_action(packet)
    if transport_solver_action:
        actions.append(transport_solver_action)
    transport_relaxation_action = _simplefoam_transport_relaxation_action(packet)
    if transport_relaxation_action:
        actions.append(transport_relaxation_action)
    transonic_relaxation_action = _transonic_startup_relaxation_action(packet)
    if transonic_relaxation_action:
        actions.append(transonic_relaxation_action)
    velocity_guard_action = _transonic_limit_velocity_startup_guard_action(packet)
    if velocity_guard_action:
        actions.append(velocity_guard_action)
    simple_action = _bounded_simple_stabilization_action(packet)
    if simple_action:
        actions.append(simple_action)
    elif pressure_action := _bounded_pressure_control_simple_action(packet):
        actions.append(pressure_action)
    elif residual_action := _bounded_residual_stress_simple_action(packet):
        actions.append(residual_action)
    transonic_action = _transonic_compressible_upwind_action(packet)
    if transonic_action:
        actions.append(transonic_action)
    limited_action = _bounded_limited_nonorthogonal_action(packet)
    if limited_action:
        actions.append(limited_action)
    actions.extend(_turbulence_positive_internal_field_actions(packet))
    turbulence_action = _bounded_turbulence_convection_action(packet)
    if turbulence_action:
        existing_limited = next(
            (action for action in actions if action["tool_name"] == "set_limited_nonorthogonal_schemes"),
            None,
        )
        if existing_limited:
            existing_args = existing_limited.setdefault("arguments", {})
            turbulence_args = turbulence_action.get("arguments", {})
            existing_args["upwind_turbulence"] = bool(turbulence_args.get("upwind_turbulence"))
            existing_limited["evidence"] = {
                **(existing_limited.get("evidence") or {}),
                "turbulence_convection": turbulence_action.get("evidence"),
            }
        else:
            actions.append(turbulence_action)
    return actions


def _bounded_positive_thermo_energy_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    findings = (((packet.get("static_validation") or {}).get("artifacts") or {}).get("findings") or [])
    if not isinstance(findings, list):
        return None
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        if finding.get("type") != "thermophysical_internal_energy_nonpositive":
            continue
        evidence = finding.get("evidence") if isinstance(finding.get("evidence"), dict) else {}
        if evidence.get("recommended_tool") != "initialize_positive_thermo_internal_energy":
            continue
        profile = evidence.get("energy_profile") if isinstance(evidence.get("energy_profile"), dict) else {}
        current_min = profile.get("min", profile.get("value"))
        return {
            "tool_name": "initialize_positive_thermo_internal_energy",
            "arguments": {},
            "evidence": {
                "recommended_tool": "initialize_positive_thermo_internal_energy",
                "current_min_energy": current_min,
                "file": finding.get("file") or "0/e",
                "thermo_energy": evidence.get("thermo_energy"),
                "equation_of_state": evidence.get("equation_of_state"),
                "reason": "static validation found non-positive 0/e in a perfectGas sensibleInternalEnergy startup state",
            },
        }
    return None


def _bounded_rhocentral_smoke_controls_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    solver = str(((packet.get("execution") or {}).get("artifacts") or {}).get("solver") or "").strip()
    if solver != "rhoCentralFoam":
        return None
    if not packet.get("log_summaries"):
        return None
    indicators = packet["log_summaries"][-1].get("instability_indicators", {})
    if not isinstance(indicators, dict):
        return None
    max_courant = _safe_float(indicators.get("max_courant_number"))
    if max_courant is None or max_courant < 1.0:
        return None
    has_bounded_instability = bool(
        indicators.get("has_negative_initial_temperature")
        or indicators.get("has_fpe")
        or indicators.get("has_nan_or_inf")
    )
    if not has_bounded_instability:
        return None
    numerical_settings = packet.get("numerical_settings") or {}
    control_dict = numerical_settings.get("controlDict") if isinstance(numerical_settings, dict) else {}
    if not isinstance(control_dict, dict):
        control_dict = {}
    current_delta_t = _safe_float(control_dict.get("deltaT"))
    target_delta_t = 1e-7
    if current_delta_t is not None:
        target_delta_t = min(target_delta_t, max(current_delta_t * 0.01, 1e-9))
    return {
        "tool_name": "set_solver_smoke_controls",
        "arguments": {
            "delta_t": target_delta_t,
            "max_co": 0.05,
            "max_delta_t": 1e-6,
        },
        "evidence": {
            "solver": solver,
            "max_courant_number": max_courant,
            "has_negative_initial_temperature": bool(indicators.get("has_negative_initial_temperature")),
            "has_fpe": bool(indicators.get("has_fpe")),
            "has_nan_or_inf": bool(indicators.get("has_nan_or_inf")),
            "current_deltaT": control_dict.get("deltaT"),
            "reason": "rhoCentralFoam failed during smoke startup with high Courant number and bounded instability evidence; reduce smoke-step controls before changing physical fields.",
        },
    }


def _bounded_transient_ddt_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    solver = str(((packet.get("execution") or {}).get("artifacts") or {}).get("solver") or "").strip()
    if solver not in {"pimpleFoam", "pisoFoam", "icoFoam"}:
        return None
    fv_schemes = ((packet.get("numerical_settings") or {}).get("fvSchemes") or {})
    if not isinstance(fv_schemes, dict):
        return None
    ddt_schemes = fv_schemes.get("ddtSchemes", {})
    if not isinstance(ddt_schemes, dict):
        return None
    current = str(ddt_schemes.get("default") or "").strip()
    if current != "steadyState":
        return None
    if not packet.get("log_summaries"):
        return None
    indicators = packet["log_summaries"][-1].get("instability_indicators", {})
    if not isinstance(indicators, dict) or not (indicators.get("has_fpe") or indicators.get("high_iteration_fields")):
        return None
    return {
        "tool_name": "patch_dictionary_entry",
        "arguments": {
            "relative_path": "system/fvSchemes",
            "key": "ddtSchemes/default",
            "value": "Euler",
        },
        "evidence": {
            "solver": solver,
            "ddtSchemes/default": current,
            "reason": "Transient solver uses steadyState ddt scheme while runtime instability evidence is present.",
        },
    }


def _bounded_pressure_solver_fallback_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    if not packet.get("log_summaries"):
        return None
    indicators = packet["log_summaries"][-1].get("instability_indicators", {})
    if not isinstance(indicators, dict) or not indicators.get("pressure_linear_solver_fpe_stack"):
        return None
    fv_solution = ((packet.get("numerical_settings") or {}).get("fvSolution") or {})
    solvers = fv_solution.get("solvers") if isinstance(fv_solution, dict) else {}
    if not isinstance(solvers, dict):
        return None
    pressure_gamg_blocks = []
    for name, entries in solvers.items():
        if not isinstance(entries, dict):
            continue
        cleaned = str(name).strip().strip('"')
        pressure_like = cleaned in {"p", "pFinal", "p_rgh", "p_rghFinal", "pd", "pdFinal"} or bool(
            re.search(r"(^|[|()])p(?:Final)?($|[|()])", cleaned)
        )
        if pressure_like and str(entries.get("solver") or "").strip() == "GAMG":
            pressure_gamg_blocks.append(cleaned)
    if not pressure_gamg_blocks:
        return None
    return {
        "tool_name": "set_pressure_solver_fallback",
        "arguments": {},
        "evidence": {
            "has_fpe": True,
            "pressure_linear_solver_fpe_stack": True,
            "pressure_gamg_blocks": pressure_gamg_blocks,
            "reason": "FPE stack points into GAMG/symGaussSeidel pressure linear solve before residual evidence is available",
        },
    }


def _simplefoam_pressure_gamg_runaway_fallback_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    if not _is_simplefoam_pressure_gamg_runaway(packet):
        return None
    indicators = _latest_indicators(packet)
    solvers = _fvsolution_solvers(packet)
    pressure_gamg_blocks = [
        str(name).strip().strip('"')
        for name, entries in solvers.items()
        if isinstance(entries, dict)
        and _pressure_solver_key_covers_pressure(str(name))
        and str(entries.get("solver") or "").strip() == "GAMG"
    ]
    if not pressure_gamg_blocks:
        return None
    return {
        "tool_name": "set_pressure_solver_fallback",
        "arguments": {"matrix_type": "symmetric"},
        "evidence": {
            "solver": "simpleFoam",
            "has_fpe": bool(indicators.get("has_fpe")),
            "pressure_solver_stress": bool(indicators.get("pressure_solver_stress")),
            "high_iteration_fields": [str(item) for item in indicators.get("high_iteration_fields") or []],
            "max_iterations": indicators.get("max_iterations"),
            "max_continuity_error": indicators.get("max_continuity_error"),
            "pressure_gamg_blocks": pressure_gamg_blocks,
            "matrix_type": "symmetric",
            "reason": "simpleFoam pressure continuity/GAMG startup runaway is pressure-primary; switch pressure GAMG blocks to PCG/DIC before transport-field fallback",
        },
    }


def _bounded_symmetric_dilu_pressure_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    signatures = packet.get("failure_signatures")
    if not isinstance(signatures, list):
        return None
    has_runtime_error = any(
        isinstance(signature, dict)
        and signature.get("error_type") == "invalid_preconditioner_type"
        and str((signature.get("evidence") or {}).get("matrix_type") or "").lower() == "symmetric"
        and str((signature.get("evidence") or {}).get("invalid_preconditioner") or "") == "DILU"
        for signature in signatures
    )
    if not has_runtime_error:
        return None
    fv_solution = ((packet.get("numerical_settings") or {}).get("fvSolution") or {})
    solvers = fv_solution.get("solvers") if isinstance(fv_solution, dict) else {}
    if not isinstance(solvers, dict):
        return None
    pressure_dilu_blocks = []
    for name, entries in solvers.items():
        if (
            isinstance(entries, dict)
            and _pressure_solver_key_covers_pressure(str(name))
            and str(entries.get("preconditioner") or "").strip() == "DILU"
        ):
            pressure_dilu_blocks.append(str(name).strip().strip('"'))
    if not pressure_dilu_blocks:
        return None
    return {
        "tool_name": "set_pressure_solver_fallback",
        "arguments": {"include_dilu_pressure": True},
        "evidence": {
            "matrix_type": "symmetric",
            "invalid_preconditioner": "DILU",
            "pressure_dilu_blocks": pressure_dilu_blocks,
            "reason": "runtime log explicitly reports Unknown symmetric matrix preconditioner type DILU",
        },
    }


def _transonic_asymmetric_pressure_fallback_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    if not _is_transonic_rhosimplefoam(packet):
        return None
    indicators = _latest_indicators(packet)
    if not _has_transonic_pressure_runaway(indicators):
        return None
    fv_solution = ((packet.get("numerical_settings") or {}).get("fvSolution") or {})
    solvers = fv_solution.get("solvers") if isinstance(fv_solution, dict) else {}
    if not isinstance(solvers, dict):
        return None
    pressure_gamg_blocks = [
        str(name).strip().strip('"')
        for name, entries in solvers.items()
        if isinstance(entries, dict)
        and _pressure_solver_key_covers_pressure(str(name))
        and str(entries.get("solver") or "").strip() == "GAMG"
    ]
    if not pressure_gamg_blocks:
        return None
    return {
        "tool_name": "set_pressure_solver_fallback",
        "arguments": {"matrix_type": "asymmetric"},
        "evidence": {
            "has_fpe": bool(indicators.get("has_fpe")),
            "matrix_type": "asymmetric",
            "pressure_gamg_blocks": pressure_gamg_blocks,
            "max_pressure_control_pmax": indicators.get("max_pressure_control_pmax"),
            "max_continuity_error": indicators.get("max_continuity_error"),
            "reason": "transonic rhoSimpleFoam pressure runaway uses an asymmetric pressure matrix; avoid PCG/DIC and fall back to PBiCGStab/DILU",
        },
    }


def _simplefoam_transport_solver_fallback_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    solver = str(packet.get("solver") or ((packet.get("execution") or {}).get("artifacts") or {}).get("solver") or "")
    if solver.strip() != "simpleFoam":
        return None
    if _is_simplefoam_pressure_gamg_runaway(packet):
        return None
    indicators = _latest_indicators(packet)
    if not indicators.get("has_fpe") and not indicators.get("high_iteration_fields"):
        return None
    high_fields = [str(item) for item in indicators.get("high_iteration_fields") or []]
    if _is_spalart_allmaras_case(packet) and high_fields and set(high_fields) <= {"nuTilda"}:
        return None
    fv_solution = ((packet.get("numerical_settings") or {}).get("fvSolution") or {})
    solvers = fv_solution.get("solvers") if isinstance(fv_solution, dict) else {}
    if not isinstance(solvers, dict):
        return None
    target_fields = _transport_fields_with_smooth_solver(solvers, ["U", "k", "epsilon", "omega", "nuTilda", "R"])
    if high_fields:
        target_fields = [field for field in target_fields if field in high_fields or field in {"U", "k", "epsilon"}]
    if not target_fields:
        return None
    return {
        "tool_name": "set_transport_solver_fallback",
        "arguments": {
            "fields": target_fields,
            "tolerance": 1e-6,
            "rel_tol": 0.05,
        },
        "evidence": {
            "has_fpe": bool(indicators.get("has_fpe")),
            "max_iterations": indicators.get("max_iterations"),
            "high_iteration_transport_fields": high_fields,
            "transport_smooth_solver_blocks": target_fields,
            "reason": "simpleFoam non-pressure transport fields stall or FPE in smoothSolver; use PBiCGStab/DILU for existing transport fields only",
        },
    }


def _spalart_allmaras_nutilda_transport_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    solver = str(packet.get("solver") or ((packet.get("execution") or {}).get("artifacts") or {}).get("solver") or "")
    if solver.strip() != "simpleFoam":
        return None
    if not _is_spalart_allmaras_case(packet):
        return None
    indicators = _latest_indicators(packet)
    high_fields = [str(item) for item in indicators.get("high_iteration_fields") or []]
    turbulence_bounding_fields = [str(item) for item in indicators.get("turbulence_bounding_fields") or []]
    has_nutilda_runtime_evidence = (
        "nuTilda" in high_fields
        or "nuTilda" in turbulence_bounding_fields
        or bool(indicators.get("has_fpe") and (root_fields := _initial_field_names(packet)) and "nuTilda" in root_fields)
    )
    if not has_nutilda_runtime_evidence:
        return None
    fv_solution = ((packet.get("numerical_settings") or {}).get("fvSolution") or {})
    fv_schemes = ((packet.get("numerical_settings") or {}).get("fvSchemes") or {})
    solvers = fv_solution.get("solvers") if isinstance(fv_solution, dict) else {}
    relaxation = fv_solution.get("relaxationFactors", {}) if isinstance(fv_solution, dict) else {}
    equations = relaxation.get("equations", {}) if isinstance(relaxation, dict) else {}
    div_schemes = fv_schemes.get("divSchemes", {}) if isinstance(fv_schemes, dict) else {}
    nutilda_solver_blocks = [
        str(name).strip().strip('"')
        for name in (solvers.keys() if isinstance(solvers, dict) else [])
        if _solver_key_covers_field(str(name), "nuTilda") and "Final" not in str(name)
    ]
    current_nutilda_relaxation = _relaxation_value_for_field(equations if isinstance(equations, dict) else {}, "nuTilda")
    current_nutilda_scheme = None
    if isinstance(div_schemes, dict):
        current_nutilda_scheme = div_schemes.get("div(phi,nuTilda)")
    needs_scheme = current_nutilda_scheme is None or "bounded" not in str(current_nutilda_scheme).lower()
    needs_relaxation = current_nutilda_relaxation is None or current_nutilda_relaxation > 0.5
    needs_solver_coverage = not nutilda_solver_blocks
    if not (needs_scheme or needs_relaxation or needs_solver_coverage or "nuTilda" in high_fields):
        return None
    return {
        "tool_name": "stabilize_spalart_allmaras_nutilda_transport",
        "arguments": {
            "scheme": "bounded Gauss upwind",
            "nu_tilda_relaxation": 0.5,
            "include_solver_fallback": False,
        },
        "evidence": {
            "solver": solver.strip(),
            "model": "SpalartAllmaras",
            "high_iteration_fields": high_fields,
            "turbulence_bounding_fields": turbulence_bounding_fields,
            "current_div_phi_nuTilda": current_nutilda_scheme,
            "current_nuTilda_relaxation": current_nutilda_relaxation,
            "nuTilda_solver_blocks": nutilda_solver_blocks,
            "needs_scheme": needs_scheme,
            "needs_relaxation": needs_relaxation,
            "needs_solver_coverage": needs_solver_coverage,
            "reason": "Spalart-Allmaras nuTilda transport shows runtime stress; normalize bounded nuTilda numerics before generic transport solver fallback",
        },
    }


def _simplefoam_transport_relaxation_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    solver = str(packet.get("solver") or ((packet.get("execution") or {}).get("artifacts") or {}).get("solver") or "")
    if solver.strip() != "simpleFoam":
        return None
    if _is_simplefoam_pressure_gamg_runaway(packet):
        return None
    indicators = _latest_indicators(packet)
    if not indicators.get("has_fpe") and not indicators.get("high_iteration_fields"):
        return None
    fv_solution = ((packet.get("numerical_settings") or {}).get("fvSolution") or {})
    solvers = fv_solution.get("solvers") if isinstance(fv_solution, dict) else {}
    if not isinstance(solvers, dict):
        return None
    target_fields = _transport_fields_with_smooth_solver(solvers, ["U", "k", "epsilon"])
    if not target_fields:
        return None
    equation_relaxations = {"U": 0.2}
    for field in ("k", "epsilon"):
        if field in target_fields:
            equation_relaxations[field] = 0.1
    return {
        "tool_name": "set_field_relaxation_factors",
        "arguments": {"equation_relaxations": equation_relaxations},
        "evidence": {
            "has_fpe": bool(indicators.get("has_fpe")),
            "max_iterations": indicators.get("max_iterations"),
            "high_iteration_transport_fields": [str(item) for item in indicators.get("high_iteration_fields") or []],
            "transport_smooth_solver_blocks": target_fields,
            "reason": "simpleFoam transport fallback needs field-specific U/k/epsilon startup relaxation",
        },
    }


def _transonic_startup_relaxation_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    if not _is_transonic_rhosimplefoam(packet):
        return None
    indicators = _latest_indicators(packet)
    if not _has_transonic_pressure_runaway(indicators):
        return None
    fv_solution = ((packet.get("numerical_settings") or {}).get("fvSolution") or {})
    relaxation = fv_solution.get("relaxationFactors", {}) if isinstance(fv_solution, dict) else {}
    fields = relaxation.get("fields", {}) if isinstance(relaxation, dict) and isinstance(relaxation.get("fields"), dict) else {}
    equations = relaxation.get("equations", {}) if isinstance(relaxation, dict) and isinstance(relaxation.get("equations"), dict) else {}
    if (
        _safe_float(fields.get("p")) is not None
        and (_safe_float(fields.get("p")) or 1.0) <= 0.01
        and _safe_float(fields.get("rho")) is not None
        and (_safe_float(fields.get("rho")) or 1.0) <= 0.005
        and _safe_float(equations.get("U")) is not None
        and (_safe_float(equations.get("U")) or 1.0) <= 0.005
    ):
        return None
    equation_relaxations = {"U": 0.005, "e": 0.05, "nuTilda": 0.005}
    return {
        "tool_name": "set_field_relaxation_factors",
        "arguments": {
            "field_relaxations": {"p": 0.01, "rho": 0.005},
            "equation_relaxations": equation_relaxations,
            "mirror_blocks": ["relaxationFactors-SIMPLE"],
        },
        "evidence": {
            "has_fpe": bool(indicators.get("has_fpe")),
            "max_pressure_control_pmax": indicators.get("max_pressure_control_pmax"),
            "max_continuity_error": indicators.get("max_continuity_error"),
            "reason": "transonic rhoSimpleFoam pressure/thermo startup runaway needs field-specific p/rho/U/e/nuTilda damping",
        },
    }


def _transonic_limit_velocity_startup_guard_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    if not _is_transonic_rhosimplefoam(packet):
        return None
    indicators = _latest_indicators(packet)
    if not _has_transonic_pressure_runaway(indicators):
        return None
    return {
        "tool_name": "set_limit_velocity_startup_guard",
        "arguments": {"max_velocity": 500.0},
        "evidence": {
            "has_fpe": bool(indicators.get("has_fpe")),
            "max_pressure_control_pmax": indicators.get("max_pressure_control_pmax"),
            "max_continuity_error": indicators.get("max_continuity_error"),
            "max_velocity_guard": 500.0,
            "reason": "transonic rhoSimpleFoam pressure/thermo startup runaway can be triggered by early velocity spikes; add a bounded limitVelocity smoke guard before changing physical boundary values",
        },
    }


def _pressure_solver_key_covers_pressure(name: str) -> bool:
    cleaned = name.strip().strip('"')
    if cleaned in {"p", "pFinal", "p_rgh", "p_rghFinal", "pd", "pdFinal", "pcorr", "pcorrFinal"}:
        return True
    if cleaned.startswith("(") and ")" in cleaned:
        body = cleaned[1 : cleaned.index(")")]
        tokens = {item.strip() for item in body.split("|")}
        return bool(tokens & {"p", "pFinal", "p_rgh", "p_rghFinal", "pd", "pdFinal", "pcorr", "pcorrFinal"})
    return False


def _bounded_internal_field_initialization_actions(boundary_risks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for risk in boundary_risks:
        if risk.get("type") not in {
            "inlet_velocity_initial_jump",
            "velocity_internal_field_exceeds_zero_boundary_values",
        }:
            continue
        field_name = str(risk.get("field") or "").strip()
        patch_name = str(risk.get("patch") or "").strip()
        if not field_name or not patch_name:
            continue
        key = (field_name, patch_name)
        if key in seen:
            continue
        seen.add(key)
        actions.append(
            {
                "tool_name": "set_internal_field_from_boundary_value",
                "arguments": {
                    "field_name": field_name,
                    "patch_name": patch_name,
                    **({"value_key": str(risk.get("entry_key"))} if risk.get("entry_key") else {}),
                    **(
                        {"allow_zero_value": True}
                        if risk.get("type") == "velocity_internal_field_exceeds_zero_boundary_values"
                        else {}
                    ),
                },
                "evidence": {
                    "risk_type": risk.get("type"),
                    "field": field_name,
                    "patch": patch_name,
                    "entry_key": risk.get("entry_key"),
                    "internal_magnitude": risk.get("internal_magnitude"),
                    "boundary_magnitude": risk.get("boundary_magnitude"),
                    "message": risk.get("message"),
                },
            }
        )
    return actions


def _bounded_simple_stabilization_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    mesh_quality = packet.get("mesh_quality") or {}
    risk_flags = mesh_quality.get("risk_flags") if isinstance(mesh_quality, dict) else []
    if not isinstance(risk_flags, list) or not any(str(flag) == "high_non_orthogonality" for flag in risk_flags):
        return None
    metrics = mesh_quality.get("metrics") if isinstance(mesh_quality.get("metrics"), dict) else {}
    severe_non_orthogonality = (_safe_float(metrics.get("max_non_orthogonality")) or 0.0) >= 80.0
    fv_solution = ((packet.get("numerical_settings") or {}).get("fvSolution") or {})
    if not isinstance(fv_solution, dict):
        return None
    simple = fv_solution.get("SIMPLE") if isinstance(fv_solution.get("SIMPLE"), dict) else {}
    simple_entries = simple.get("entries", {}) if isinstance(simple, dict) else {}
    relaxation = fv_solution.get("relaxationFactors", {}) if isinstance(fv_solution.get("relaxationFactors"), dict) else {}
    fields = relaxation.get("fields", {}) if isinstance(relaxation.get("fields"), dict) else {}
    equations = relaxation.get("equations", {}) if isinstance(relaxation.get("equations"), dict) else {}
    n_non_ortho = _safe_float(simple_entries.get("nNonOrthogonalCorrectors") if isinstance(simple_entries, dict) else None)
    p_relax = _safe_float(fields.get("p") if isinstance(fields, dict) else None)
    equation_values = [
        _safe_float(value)
        for key, value in equations.items()
        if "Final" not in str(key)
    ] if isinstance(equations, dict) else []
    indicators = {}
    if packet.get("log_summaries"):
        indicators = packet["log_summaries"][-1].get("instability_indicators", {})
    if not isinstance(indicators, dict):
        indicators = {}
    turbulence_bounding_fpe = bool(indicators.get("has_fpe")) and bool(
        indicators.get("turbulence_bounding_fields")
    )
    pressure_runaway_fpe = bool(indicators.get("has_fpe")) and (
        (_safe_float(indicators.get("max_pressure_control_pmax")) or 0.0) >= 1.0e7
    )
    loose_equation = any(value is not None and value > 0.5 for value in equation_values)
    severe_face_count = _severe_nonorthogonal_face_count(mesh_quality)
    severe_mesh = severe_non_orthogonality or severe_face_count > 0
    repeated_runtime_stress = severe_mesh and (turbulence_bounding_fpe or pressure_runaway_fpe)
    target_n = 4 if severe_non_orthogonality or repeated_runtime_stress else (3 if severe_mesh else 2)
    target_p = 0.05 if severe_mesh else 0.1
    target_equation = 0.2 if severe_non_orthogonality or repeated_runtime_stress else (0.3 if severe_mesh else 0.5)
    if not (
        (n_non_ortho is not None and n_non_ortho < target_n)
        or (p_relax is not None and p_relax > target_p)
        or any(value is not None and value > target_equation for value in equation_values)
        or loose_equation
    ):
        return None
    return {
        "tool_name": "set_simple_numerical_stabilization",
        "arguments": {
            "p_relaxation": target_p,
            "equation_relaxation": target_equation,
            "n_non_orthogonal_correctors": target_n,
        },
        "evidence": {
            "mesh_risk_flags": risk_flags,
            "nNonOrthogonalCorrectors": n_non_ortho,
            "p_relaxation": p_relax,
            "equation_relaxation_values": [value for value in equation_values if value is not None],
            "severe_nonorthogonal_face_count": severe_face_count,
            "turbulence_bounding_fpe": turbulence_bounding_fpe,
            "pressure_runaway_fpe": pressure_runaway_fpe,
        },
    }


def _severe_nonorthogonal_face_count(mesh_quality: dict[str, Any]) -> int:
    sections = mesh_quality.get("failed_sections") if isinstance(mesh_quality, dict) else []
    if not isinstance(sections, list):
        return 0
    for section in sections:
        match = re.search(r"severely non-orthogonal\s*\(>\s*70 degrees\)\s*faces:\s*(\d+)", str(section))
        if match:
            return int(match.group(1))
    return 0


def _bounded_pressure_control_simple_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    if not packet.get("log_summaries"):
        return None
    indicators = packet["log_summaries"][-1].get("instability_indicators", {})
    if not isinstance(indicators, dict) or not indicators.get("has_fpe"):
        return None
    max_p = _safe_float(indicators.get("max_pressure_control_pmax"))
    if max_p is None:
        return None
    fv_solution = ((packet.get("numerical_settings") or {}).get("fvSolution") or {})
    if not isinstance(fv_solution, dict):
        return None
    simple = fv_solution.get("SIMPLE") if isinstance(fv_solution.get("SIMPLE"), dict) else {}
    simple_entries = simple.get("entries", {}) if isinstance(simple, dict) else {}
    p_ref = _safe_float(simple_entries.get("pRefValue") if isinstance(simple_entries, dict) else None)
    p_max_factor = _safe_float(simple_entries.get("pMaxFactor") if isinstance(simple_entries, dict) else None)
    if p_ref is not None and p_max_factor is not None:
        expected_max = abs(p_ref * p_max_factor)
        if expected_max > 0 and max_p < max(10.0 * expected_max, 1.0e6):
            return None
    elif max_p < 1.0e7:
        return None
    relaxation = fv_solution.get("relaxationFactors", {}) if isinstance(fv_solution.get("relaxationFactors"), dict) else {}
    fields = relaxation.get("fields", {}) if isinstance(relaxation.get("fields"), dict) else {}
    equations = relaxation.get("equations", {}) if isinstance(relaxation.get("equations"), dict) else {}
    p_relax = _safe_float(fields.get("p") if isinstance(fields, dict) else None)
    equation_values = [
        _safe_float(value)
        for key, value in equations.items()
        if "Final" not in str(key)
    ] if isinstance(equations, dict) else []
    n_non_ortho = _safe_float(simple_entries.get("nNonOrthogonalCorrectors") if isinstance(simple_entries, dict) else None)
    if not (
        p_relax is None
        or p_relax > 0.1
        or any(value is not None and value > 0.5 for value in equation_values)
        or n_non_ortho is None
        or n_non_ortho < 2
    ):
        return None
    return {
        "tool_name": "set_simple_numerical_stabilization",
        "arguments": {
            "p_relaxation": 0.05,
            "equation_relaxation": 0.5,
            "n_non_orthogonal_correctors": 2,
        },
        "evidence": {
            "has_fpe": True,
            "max_pressure_control_pmax": max_p,
            "pRefValue": p_ref,
            "pMaxFactor": p_max_factor,
            "p_relaxation": p_relax,
            "equation_relaxation_values": [value for value in equation_values if value is not None],
            "nNonOrthogonalCorrectors": n_non_ortho,
            "reason": "FPE after pressureControl p max overshoot with missing or loose SIMPLE relaxation controls",
        },
    }


def _bounded_residual_stress_simple_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    if not packet.get("log_summaries"):
        return None
    indicators = packet["log_summaries"][-1].get("instability_indicators", {})
    if not isinstance(indicators, dict) or not indicators.get("has_fpe"):
        return None
    high_iteration_fields = [str(item) for item in indicators.get("high_iteration_fields") or []]
    max_iterations = int(indicators.get("max_iterations") or 0)
    if max_iterations < 100 and not high_iteration_fields:
        return None
    fv_solution = ((packet.get("numerical_settings") or {}).get("fvSolution") or {})
    if not isinstance(fv_solution, dict):
        return None
    relaxation = fv_solution.get("relaxationFactors", {}) if isinstance(fv_solution.get("relaxationFactors"), dict) else {}
    fields = relaxation.get("fields", {}) if isinstance(relaxation.get("fields"), dict) else {}
    equations = relaxation.get("equations", {}) if isinstance(relaxation.get("equations"), dict) else {}
    simple = fv_solution.get("SIMPLE") if isinstance(fv_solution.get("SIMPLE"), dict) else {}
    simple_entries = simple.get("entries", {}) if isinstance(simple, dict) else {}
    p_relax = _safe_float(fields.get("p") if isinstance(fields, dict) else None)
    non_final_equation_values = [
        _safe_float(value)
        for key, value in equations.items()
        if "Final" not in str(key)
    ] if isinstance(equations, dict) else []
    n_non_ortho = _safe_float(simple_entries.get("nNonOrthogonalCorrectors") if isinstance(simple_entries, dict) else None)
    missing_relaxation = p_relax is None or not non_final_equation_values
    loose_relaxation = (p_relax is not None and p_relax > 0.1) or any(
        value is not None and value > 0.5 for value in non_final_equation_values
    )
    low_non_ortho_correction = n_non_ortho is not None and n_non_ortho < 2
    if not (missing_relaxation or loose_relaxation or low_non_ortho_correction):
        return None
    return {
        "tool_name": "set_simple_numerical_stabilization",
        "arguments": {
            "p_relaxation": 0.1,
            "equation_relaxation": 0.5,
            "n_non_orthogonal_correctors": 2,
        },
        "evidence": {
            "has_fpe": True,
            "max_iterations": max_iterations,
            "high_iteration_fields": high_iteration_fields,
            "p_relaxation": p_relax,
            "equation_relaxation_values": [value for value in non_final_equation_values if value is not None],
            "nNonOrthogonalCorrectors": n_non_ortho,
            "reason": "FPE after solver stress with missing or loose SIMPLE relaxation controls",
        },
    }


def _bounded_limited_nonorthogonal_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    mesh_quality = packet.get("mesh_quality") or {}
    risk_flags = mesh_quality.get("risk_flags") if isinstance(mesh_quality, dict) else []
    metrics = mesh_quality.get("metrics") if isinstance(mesh_quality.get("metrics"), dict) else {}
    max_non_orthogonality = _safe_float(metrics.get("max_non_orthogonality"))
    if (
        not isinstance(risk_flags, list)
        or "high_non_orthogonality" not in [str(flag) for flag in risk_flags]
        or max_non_orthogonality is None
        or max_non_orthogonality < 80.0
    ):
        return None
    fv_schemes = ((packet.get("numerical_settings") or {}).get("fvSchemes") or {})
    laplacian = fv_schemes.get("laplacianSchemes", {}) if isinstance(fv_schemes, dict) else {}
    sn_grad = fv_schemes.get("snGradSchemes", {}) if isinstance(fv_schemes, dict) else {}
    current_laplacian = str(laplacian.get("default", "")) if isinstance(laplacian, dict) else ""
    current_sn_grad = str(sn_grad.get("default", "")) if isinstance(sn_grad, dict) else ""
    if "limited" in current_laplacian and "limited" in current_sn_grad:
        return None
    return {
        "tool_name": "set_limited_nonorthogonal_schemes",
        "arguments": {
            "limiter": 0.333,
            "upwind_velocity": False,
        },
        "evidence": {
            "mesh_risk_flags": risk_flags,
            "max_non_orthogonality": max_non_orthogonality,
            "laplacian_default": current_laplacian,
            "snGrad_default": current_sn_grad,
        },
    }


def _transonic_compressible_upwind_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    solver = str(packet.get("solver") or ((packet.get("execution") or {}).get("artifacts") or {}).get("solver") or "")
    if solver.strip() != "rhoSimpleFoam":
        return None
    if not packet.get("log_summaries"):
        return None
    indicators = packet["log_summaries"][-1].get("instability_indicators", {})
    if not isinstance(indicators, dict) or not indicators.get("has_fpe"):
        return None
    max_p = _safe_float(indicators.get("max_pressure_control_pmax"))
    continuity = _safe_float(indicators.get("max_continuity_error"))
    if (max_p is None or max_p < 1.0e7) and (continuity is None or continuity < 1.0e3):
        return None
    numerical_settings = packet.get("numerical_settings") or {}
    fv_solution = numerical_settings.get("fvSolution", {}) if isinstance(numerical_settings, dict) else {}
    fv_schemes = numerical_settings.get("fvSchemes", {}) if isinstance(numerical_settings, dict) else {}
    if not isinstance(fv_solution, dict) or not isinstance(fv_schemes, dict):
        return None
    simple = fv_solution.get("SIMPLE") if isinstance(fv_solution.get("SIMPLE"), dict) else {}
    simple_entries = simple.get("entries", {}) if isinstance(simple, dict) else {}
    transonic = str(simple_entries.get("transonic") or "").strip().lower()
    if transonic not in {"yes", "true", "on"}:
        return None
    div_schemes = fv_schemes.get("divSchemes", {}) if isinstance(fv_schemes.get("divSchemes"), dict) else {}
    if not isinstance(div_schemes, dict):
        return None
    watched = {
        "div(phi,U)": div_schemes.get("div(phi,U)"),
        "div(phid,p)": div_schemes.get("div(phid,p)"),
        "div(phi,e)": div_schemes.get("div(phi,e)"),
        "div(phi,h)": div_schemes.get("div(phi,h)"),
    }
    active = {key: str(value) for key, value in watched.items() if value is not None}
    if active and all("upwind" in value.lower() and ("bounded" in value.lower() or key == "div(phid,p)") for key, value in active.items()):
        return None
    return {
        "tool_name": "set_limited_nonorthogonal_schemes",
        "arguments": {
            "limiter": 0.333,
            "upwind_velocity": True,
            "upwind_compressible": True,
        },
        "evidence": {
            "solver": solver.strip(),
            "transonic": transonic,
            "max_pressure_control_pmax": max_p,
            "max_continuity_error": continuity,
            "current_div_schemes": active,
            "reason": "transonic rhoSimpleFoam FPE or pressure runaway with non-upwind compressible convection schemes",
        },
    }


def _bounded_turbulence_convection_action(packet: dict[str, Any]) -> dict[str, Any] | None:
    if not packet.get("log_summaries"):
        return None
    indicators = packet["log_summaries"][-1].get("instability_indicators", {})
    if not isinstance(indicators, dict) or not indicators.get("has_fpe"):
        return None
    turbulence_fields = [str(field) for field in indicators.get("turbulence_bounding_fields") or []]
    if not turbulence_fields:
        return None
    fv_schemes = ((packet.get("numerical_settings") or {}).get("fvSchemes") or {})
    div_schemes = fv_schemes.get("divSchemes", {}) if isinstance(fv_schemes, dict) else {}
    if not isinstance(div_schemes, dict):
        return None
    aggressive_entries = {}
    for field in turbulence_fields:
        key = f"div(phi,{field})"
        value = str(div_schemes.get(key) or "")
        if not value:
            continue
        normalized = value.lower()
        if "upwind" in normalized and "bounded" in normalized:
            continue
        aggressive_entries[key] = value
    if not aggressive_entries:
        return None
    return {
        "tool_name": "set_limited_nonorthogonal_schemes",
        "arguments": {
            "limiter": 1.0,
            "upwind_velocity": False,
            "upwind_turbulence": True,
        },
        "evidence": {
            "has_fpe": True,
            "turbulence_bounding_fields": turbulence_fields,
            "aggressive_turbulence_div_schemes": aggressive_entries,
            "reason": "FPE after negative turbulence-field bounding with non-upwind turbulence transport schemes",
        },
    }


def _turbulence_positive_internal_field_actions(packet: dict[str, Any]) -> list[dict[str, Any]]:
    solver = str(packet.get("solver") or ((packet.get("execution") or {}).get("artifacts") or {}).get("solver") or "")
    if solver.strip() not in {"simpleFoam", "pimpleFoam", "pisoFoam"}:
        return []
    indicators = _latest_indicators(packet)
    if not indicators.get("has_fpe"):
        return []
    turbulence_fields = {str(field) for field in indicators.get("turbulence_bounding_fields") or []}
    stack_text = " ".join(
        str((signature.get("evidence") or {}).get("stack_trace") or signature.get("message") or signature)
        for signature in packet.get("failure_signatures") or []
        if isinstance(signature, dict)
    )
    has_turbulence_divide_stack = "incompressibleTurbulenceModels" in stack_text or "Foam::divide" in stack_text
    if not turbulence_fields and not has_turbulence_divide_stack:
        return []
    fields = ((packet.get("initial_fields") or {}).get("fields") or {})
    if not isinstance(fields, dict):
        return []
    actions: list[dict[str, Any]] = []
    for field_name in ("k", "epsilon", "omega", "nuTilda"):
        field_info = fields.get(field_name)
        if not isinstance(field_info, dict):
            continue
        source = _positive_boundary_source_for_internal_field(field_info)
        if source is None:
            continue
        internal = field_info.get("internalField_parsed") if isinstance(field_info.get("internalField_parsed"), dict) else {}
        internal_magnitude = _safe_float(internal.get("magnitude"))
        source_magnitude = _safe_float(source.get("magnitude"))
        if source_magnitude is None or source_magnitude <= 0:
            continue
        if internal_magnitude is None:
            continue
        near_zero_internal = internal_magnitude <= 1.0e-12
        inconsistent_small_internal = internal_magnitude < 1.0e-8 and source_magnitude / max(internal_magnitude, 1.0e-300) >= 1000.0
        if not (near_zero_internal or inconsistent_small_internal):
            continue
        actions.append(
            {
                "tool_name": "set_internal_field_from_boundary_value",
                "arguments": {
                    "field_name": field_name,
                    "patch_name": source["patch_name"],
                    "value_key": source["value_key"],
                },
                "evidence": {
                    "field": field_name,
                    "internal_magnitude": internal_magnitude,
                    "source_patch": source["patch_name"],
                    "source_value_key": source["value_key"],
                    "source_magnitude": source_magnitude,
                    "turbulence_bounding_fields": sorted(turbulence_fields),
                    "has_turbulence_divide_stack": has_turbulence_divide_stack,
                    "reason": "runtime turbulence-model FPE has zero or near-zero startup turbulence internalField while the same field already has a positive boundary value",
                },
            }
        )
    return actions


def _positive_boundary_source_for_internal_field(field_info: dict[str, Any]) -> dict[str, Any] | None:
    boundary = field_info.get("boundaryField")
    if not isinstance(boundary, dict):
        return None
    candidates: list[dict[str, Any]] = []
    for patch_name, patch_info in boundary.items():
        if not isinstance(patch_info, dict):
            continue
        patch_type = str(patch_info.get("type") or "")
        type_rank = 3
        if patch_type == "fixedValue":
            type_rank = 0
        elif patch_type in {"freestream", "freestreamPressure", "freestreamVelocity"}:
            type_rank = 1
        elif patch_type == "inletOutlet":
            type_rank = 2
        elif "WallFunction" in patch_type:
            type_rank = 4
        for value_key in ("value", "freestreamValue", "inletValue", "uniformValue"):
            parsed = patch_info.get(f"{value_key}_parsed")
            if not isinstance(parsed, dict):
                continue
            magnitude = _safe_float(parsed.get("magnitude"))
            if magnitude is None or magnitude <= 0:
                continue
            candidates.append(
                {
                    "patch_name": str(patch_name),
                    "value_key": value_key,
                    "magnitude": magnitude,
                    "rank": type_rank,
                }
            )
    if not candidates:
        return None
    return sorted(candidates, key=lambda item: (int(item["rank"]), -float(item["magnitude"]), item["patch_name"]))[0]


def _latest_indicators(packet: dict[str, Any]) -> dict[str, Any]:
    if not packet.get("log_summaries"):
        return {}
    indicators = packet["log_summaries"][-1].get("instability_indicators", {})
    return indicators if isinstance(indicators, dict) else {}


def _initial_field_names(packet: dict[str, Any]) -> set[str]:
    fields = ((packet.get("initial_fields") or {}).get("fields") or {})
    return {str(name) for name in fields} if isinstance(fields, dict) else set()


def _fvsolution_solvers(packet: dict[str, Any]) -> dict[str, Any]:
    fv_solution = ((packet.get("numerical_settings") or {}).get("fvSolution") or {})
    solvers = fv_solution.get("solvers") if isinstance(fv_solution, dict) else {}
    return solvers if isinstance(solvers, dict) else {}


def _is_spalart_allmaras_case(packet: dict[str, Any]) -> bool:
    signatures = packet.get("failure_signatures") or []
    if isinstance(signatures, list):
        for signature in signatures:
            if not isinstance(signature, dict):
                continue
            physics_tags = signature.get("physics_tags")
            if isinstance(physics_tags, list) and any(str(tag) == "SpalartAllmaras" for tag in physics_tags):
                return True
    fields = _initial_field_names(packet)
    return "nuTilda" in fields and not fields.intersection({"omega", "epsilon"})


def _is_simplefoam_pressure_gamg_runaway(packet: dict[str, Any]) -> bool:
    solver = str(packet.get("solver") or ((packet.get("execution") or {}).get("artifacts") or {}).get("solver") or "")
    if solver.strip() != "simpleFoam":
        return False
    indicators = _latest_indicators(packet)
    if not (
        indicators.get("has_fpe")
        or indicators.get("pressure_solver_stress")
        or indicators.get("pressure_linear_solver_fpe_stack")
    ):
        return False
    solvers = _fvsolution_solvers(packet)
    has_pressure_gamg = any(
        isinstance(entries, dict)
        and _pressure_solver_key_covers_pressure(str(name))
        and str(entries.get("solver") or "").strip() == "GAMG"
        for name, entries in solvers.items()
    )
    if not has_pressure_gamg:
        return False
    high_fields = {str(item).strip().strip('"') for item in indicators.get("high_iteration_fields") or []}
    pressure_high = bool(high_fields & {"p", "pFinal", "p_rgh", "p_rghFinal", "pd", "pdFinal"})
    continuity = _safe_float(indicators.get("max_continuity_error"))
    max_iterations = int(indicators.get("max_iterations") or 0)
    pressure_stress = bool(indicators.get("pressure_solver_stress") or indicators.get("pressure_linear_solver_fpe_stack"))
    return (
        pressure_high
        or (continuity is not None and continuity >= 1.0e3)
        or (pressure_stress and max_iterations >= 1000)
    )


def _is_transonic_rhosimplefoam(packet: dict[str, Any]) -> bool:
    solver = str(packet.get("solver") or ((packet.get("execution") or {}).get("artifacts") or {}).get("solver") or "")
    if solver.strip() != "rhoSimpleFoam":
        return False
    numerical_settings = packet.get("numerical_settings") or {}
    fv_solution = numerical_settings.get("fvSolution", {}) if isinstance(numerical_settings, dict) else {}
    simple = fv_solution.get("SIMPLE") if isinstance(fv_solution, dict) and isinstance(fv_solution.get("SIMPLE"), dict) else {}
    simple_entries = simple.get("entries", {}) if isinstance(simple, dict) else {}
    transonic = str(simple_entries.get("transonic") or "").strip().lower()
    return transonic in {"yes", "true", "on"}


def _has_transonic_pressure_runaway(indicators: dict[str, Any]) -> bool:
    if not indicators.get("has_fpe") and not indicators.get("pressure_solver_stress"):
        return False
    max_p = _safe_float(indicators.get("max_pressure_control_pmax"))
    continuity = _safe_float(indicators.get("max_continuity_error"))
    max_iterations = int(indicators.get("max_iterations") or 0)
    return (max_p is not None and max_p >= 1.0e7) or (continuity is not None and continuity >= 1.0e3) or max_iterations >= 1000


def _transport_fields_with_smooth_solver(solvers: dict[str, Any], candidates: list[str]) -> list[str]:
    result: list[str] = []
    for name, entries in solvers.items():
        if not isinstance(entries, dict):
            continue
        if str(entries.get("solver") or "").strip() != "smoothSolver":
            continue
        if _pressure_solver_key_covers_pressure(str(name)):
            continue
        key = str(name).strip().strip('"')
        if "Final" in key:
            continue
        for field in candidates:
            if field in result:
                continue
            if _solver_key_covers_field(key, field):
                result.append(field)
    return result


def _solver_key_covers_field(key: str, field: str) -> bool:
    cleaned = key.strip().strip('"')
    if cleaned == field:
        return True
    if cleaned.startswith("(") and ")" in cleaned:
        body = cleaned[1 : cleaned.index(")")]
        tokens = {item.strip() for item in body.split("|")}
        return field in tokens
    if any(char in cleaned for char in ".*[]+?|"):
        try:
            return re.fullmatch(cleaned, field) is not None
        except re.error:
            return False
    return False


def _relaxation_value_for_field(equations: dict[str, Any], field: str) -> float | None:
    for key, value in equations.items():
        if _solver_key_covers_field(str(key), field):
            return _safe_float(value)
    return None


def _safe_float(value: object) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _dedupe_list(values: list[Any]) -> list[Any]:
    result = []
    seen = set()
    for value in values:
        key = json.dumps(value, sort_keys=True, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result
