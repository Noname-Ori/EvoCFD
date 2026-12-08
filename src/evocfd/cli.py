from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from evocfd.agent import DeepSeekClient, GlmClient, QwenClient
from evocfd.agents import RepairAgent
from evocfd.case_setup import CaseConstructor, parse_case_intent
from evocfd.controller import EndToEndWorkflowController, SetupController, WorkflowBudget, WorkflowController
from evocfd.experiments import RepairBenchmarkItem, run_repair_benchmark
from evocfd.mcp_server import MCPDispatcher
from evocfd.reference_retrieval import ReferenceRetriever
from evocfd.skills import SkillPlanExecutor, SkillRegistry, audit_active_skill_mcp_compatibility, maintain_guidance_candidates, seed_registry
from evocfd.skills import propose_repair_skills_from_trace, propose_setup_skills_from_trace, verify_candidate_by_replay
from evocfd.skills import (
    WorkflowRunSummary,
    decide_candidate_workflow_improvement,
    prepare_candidate_workflow_registry,
    record_candidate_workflow_decision,
)
from evocfd.skills import enforce_active_skill_maintenance, enforce_active_skill_thresholds, run_skill_evolution_from_trace
from evocfd.tmr import DEFAULT_TMR_CATALOG_PATH, load_tmr_catalog
from evocfd.traces import TraceStore


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="evocfd")
    subparsers = parser.add_subparsers(dest="command", required=True)

    parse_parser = subparsers.add_parser("parse-intent")
    _add_requirement_args(parse_parser)

    retrieve_parser = subparsers.add_parser("retrieve")
    _add_requirement_args(retrieve_parser)
    retrieve_parser.add_argument("--limit", type=int, default=5)

    prepare_parser = subparsers.add_parser("prepare-case")
    _add_requirement_args(prepare_parser)
    prepare_parser.add_argument("--output-root", required=True)
    prepare_parser.add_argument("--case-name")
    prepare_parser.add_argument("--solver")
    prepare_parser.add_argument("--trace-root", default="artifacts/traces")
    prepare_parser.add_argument("--trace-id")
    prepare_parser.add_argument("--skill-registry-root")
    prepare_parser.add_argument("--skill-registry-version", default="baseline")
    prepare_parser.add_argument("--base-guideline-registry-root")
    prepare_parser.add_argument("--base-guideline-registry-version", default="baseline")
    prepare_parser.add_argument("--disable-postprocessing", action="store_true")

    workflow_parser = subparsers.add_parser("run-workflow")
    _add_requirement_args(workflow_parser)
    workflow_parser.set_defaults(use_agent=True)
    workflow_parser.add_argument("--output-root", required=True)
    workflow_parser.add_argument("--case-name")
    workflow_parser.add_argument("--solver")
    workflow_parser.add_argument("--backend", choices=["auto", "native", "wsl"], default="auto")
    workflow_parser.add_argument("--timeout-seconds", type=int, default=120)
    workflow_parser.add_argument("--smoke-end-time", type=float)
    workflow_parser.add_argument("--smoke-write-interval", type=float)
    workflow_parser.add_argument("--smoke-max-steps", type=int)
    _add_convergence_run_args(workflow_parser)
    workflow_parser.add_argument("--clean-before-execute", action="store_true")
    workflow_parser.add_argument("--max-repair-attempts", type=int, default=5)
    workflow_parser.add_argument("--disable-postprocessing", action="store_true")
    workflow_parser.add_argument("--no-repair-postprocess-failures", action="store_true")
    workflow_parser.add_argument("--postprocess-quality-mode", choices=["strict", "trend"], default="strict")
    workflow_parser.add_argument("--trace-root", default="artifacts/traces")
    workflow_parser.add_argument("--trace-id")
    workflow_parser.add_argument("--skill-registry-root")
    workflow_parser.add_argument("--skill-registry-version", default="baseline")
    workflow_parser.add_argument("--base-guideline-registry-root")
    workflow_parser.add_argument("--base-guideline-registry-version", default="baseline")
    workflow_parser.add_argument("--evolve-successful-skills", action="store_true")
    workflow_parser.add_argument("--no-evolution-auto-promote", action="store_true")
    workflow_parser.add_argument("--allow-rule-fallback", action="store_true")
    _add_skill_evolution_args(workflow_parser)
    _add_missing_agent_args(workflow_parser, default_use_agent=True)

    subparsers.add_parser("list-mcp-tools")

    list_tmr_parser = subparsers.add_parser("list-tmr-cases")
    list_tmr_parser.add_argument("--catalog-path", default=str(DEFAULT_TMR_CATALOG_PATH))
    list_tmr_parser.add_argument("--role", default="setup_pilot")
    list_tmr_parser.add_argument("--items", action="store_true")

    seed_parser = subparsers.add_parser("seed-skills")
    seed_parser.add_argument("--registry-root", default="artifacts/skill_registry")
    seed_parser.add_argument("--version", default="baseline")

    list_skills_parser = subparsers.add_parser("list-skills")
    list_skills_parser.add_argument("--registry-root", default="artifacts/skill_registry")
    list_skills_parser.add_argument("--version", default="baseline")

    invoke_parser = subparsers.add_parser("invoke-skill")
    invoke_parser.add_argument("--registry-root", default="artifacts/skill_registry")
    invoke_parser.add_argument("--version", default="baseline")
    invoke_parser.add_argument("--skill-id", required=True)
    invoke_parser.add_argument("--case-path", required=True)
    invoke_parser.add_argument("--trace-root", default="artifacts/traces")
    invoke_parser.add_argument("--trace-id")

    repair_parser = subparsers.add_parser("repair-case-static")
    repair_parser.add_argument("--case-path", required=True)
    repair_parser.add_argument("--trace-root", default="artifacts/traces")
    repair_parser.add_argument("--trace-id")

    execute_parser = subparsers.add_parser("execute-case")
    execute_parser.add_argument("--case-path", required=True)
    execute_parser.add_argument("--solver")
    execute_parser.add_argument("--backend", choices=["auto", "native", "wsl"], default="auto")
    execute_parser.add_argument("--timeout-seconds", type=int, default=300)
    execute_parser.add_argument("--smoke-end-time", type=float)
    execute_parser.add_argument("--smoke-write-interval", type=float)
    execute_parser.add_argument("--smoke-max-steps", type=int)
    execute_parser.add_argument("--clean-before-execute", action="store_true")
    execute_parser.add_argument("--openfoam-source")
    execute_parser.add_argument("--log-suffix", default="")
    execute_parser.add_argument("--trace-root", default="artifacts/traces")
    execute_parser.add_argument("--trace-id")

    repair_exec_parser = subparsers.add_parser("repair-case-execution")
    repair_exec_parser.add_argument("--case-path", required=True)
    repair_exec_parser.add_argument("--log-path", action="append", required=True)
    repair_exec_parser.add_argument("--solver")
    repair_exec_parser.add_argument("--trace-root", default="artifacts/traces")
    repair_exec_parser.add_argument("--trace-id")
    repair_exec_parser.add_argument("--skill-registry-root")
    repair_exec_parser.add_argument("--skill-registry-version", default="baseline")
    repair_exec_parser.add_argument("--base-guideline-registry-root")
    repair_exec_parser.add_argument("--base-guideline-registry-version", default="baseline")
    repair_exec_parser.add_argument("--skill-context-top-n", type=int, default=3)
    _add_agent_args(repair_exec_parser, default_use_agent=True)

    repair_loop_parser = subparsers.add_parser("run-repair-loop")
    repair_loop_parser.add_argument("--case-path", required=True)
    repair_loop_parser.add_argument("--solver")
    repair_loop_parser.add_argument("--backend", choices=["auto", "native", "wsl"], default="auto")
    repair_loop_parser.add_argument("--timeout-seconds", type=int, default=120)
    repair_loop_parser.add_argument("--smoke-end-time", type=float)
    repair_loop_parser.add_argument("--smoke-write-interval", type=float)
    repair_loop_parser.add_argument("--smoke-max-steps", type=int)
    _add_convergence_run_args(repair_loop_parser)
    repair_loop_parser.add_argument("--clean-before-execute", action="store_true")
    repair_loop_parser.add_argument("--max-repair-attempts", type=int, default=5)
    repair_loop_parser.add_argument("--trace-root", default="artifacts/traces")
    repair_loop_parser.add_argument("--trace-id")
    repair_loop_parser.add_argument("--skill-registry-root")
    repair_loop_parser.add_argument("--skill-registry-version", default="baseline")
    repair_loop_parser.add_argument("--base-guideline-registry-root")
    repair_loop_parser.add_argument("--base-guideline-registry-version", default="baseline")
    repair_loop_parser.add_argument("--skill-context-top-n", type=int, default=3)
    repair_loop_parser.add_argument("--evolve-successful-skills", action="store_true")
    repair_loop_parser.add_argument("--no-evolution-auto-promote", action="store_true")
    repair_loop_parser.add_argument("--allow-rule-fallback", action="store_true")
    _add_skill_evolution_args(repair_loop_parser)
    _add_agent_args(repair_loop_parser, default_use_agent=True)

    repair_benchmark_parser = subparsers.add_parser("run-repair-benchmark")
    repair_benchmark_parser.add_argument("--source-case", action="append", required=True)
    repair_benchmark_parser.add_argument(
        "--error-type",
        action="append",
        choices=[
            "missing_include_file",
            "missing_fvsolution_solver",
            "missing_fvschemes_block",
            "missing_field_file",
            "boundary_missing_patch",
            "dictionary_text_encoding",
            "dictionary_nested_block",
            "dictionary_path_block",
        ],
        required=True,
    )
    repair_benchmark_parser.add_argument("--output-root", required=True)
    repair_benchmark_parser.add_argument("--solver")
    repair_benchmark_parser.add_argument("--backend", choices=["auto", "native", "wsl"], default="auto")
    repair_benchmark_parser.add_argument("--timeout-seconds", type=int, default=120)
    repair_benchmark_parser.add_argument("--smoke-end-time", type=float)
    repair_benchmark_parser.add_argument("--max-repair-attempts", type=int, default=5)
    repair_benchmark_parser.add_argument("--trace-root", default="artifacts/traces")
    repair_benchmark_parser.add_argument("--skill-registry-root")
    repair_benchmark_parser.add_argument("--skill-registry-version", default="baseline")
    repair_benchmark_parser.add_argument("--skill-context-top-n", type=int, default=3)
    repair_benchmark_parser.add_argument("--system-name", default="repair-seed-skill")
    repair_benchmark_parser.add_argument("--summary-path")
    repair_benchmark_parser.add_argument("--evolve-successful-skills", action="store_true")
    repair_benchmark_parser.add_argument("--no-evolution-auto-promote", action="store_true")
    repair_benchmark_parser.add_argument("--allow-rule-fallback", action="store_true")
    _add_skill_evolution_args(repair_benchmark_parser)
    _add_agent_args(repair_benchmark_parser, default_use_agent=True)

    propose_repair_parser = subparsers.add_parser("propose-repair-skills")
    propose_repair_parser.add_argument("--trace-id", required=True)
    propose_repair_parser.add_argument("--trace-root", default="artifacts/traces")
    propose_repair_parser.add_argument("--registry-root", default="artifacts/skill_registry")

    propose_setup_parser = subparsers.add_parser("propose-setup-skills")
    propose_setup_parser.add_argument("--trace-id", required=True)
    propose_setup_parser.add_argument("--trace-root", default="artifacts/traces")
    propose_setup_parser.add_argument("--registry-root", default="artifacts/skill_registry")

    audit_skills_parser = subparsers.add_parser("audit-skills")
    audit_skills_parser.add_argument("--registry-root", default="artifacts/skill_registry")
    audit_skills_parser.add_argument("--version", default="baseline")

    verify_candidate_parser = subparsers.add_parser("verify-candidate-replay")
    verify_candidate_parser.add_argument("--proposal-id", required=True)
    verify_candidate_parser.add_argument("--case-path", required=True)
    verify_candidate_parser.add_argument("--registry-root", default="artifacts/skill_registry")
    verify_candidate_parser.add_argument("--trace-root", default="artifacts/traces")
    verify_candidate_parser.add_argument("--trace-id")

    workflow_candidate_parser = subparsers.add_parser("evaluate-candidate-workflow")
    workflow_candidate_parser.add_argument("--proposal-id", required=True)
    workflow_candidate_parser.add_argument("--case-path", required=True)
    workflow_candidate_parser.add_argument("--registry-root", default="artifacts/skill_registry")
    workflow_candidate_parser.add_argument("--baseline-registry-root")
    workflow_candidate_parser.add_argument("--target-registry-root")
    workflow_candidate_parser.add_argument("--version", default="baseline")
    workflow_candidate_parser.add_argument("--evaluation-root", default="artifacts/candidate_workflow_eval")
    workflow_candidate_parser.add_argument("--trace-root", default="artifacts/traces")
    workflow_candidate_parser.add_argument("--trace-id-prefix")
    workflow_candidate_parser.add_argument("--solver")
    workflow_candidate_parser.add_argument("--backend", choices=["auto", "native", "wsl"], default="auto")
    workflow_candidate_parser.add_argument("--timeout-seconds", type=int, default=120)
    workflow_candidate_parser.add_argument("--smoke-end-time", type=float)
    workflow_candidate_parser.add_argument("--smoke-write-interval", type=float)
    workflow_candidate_parser.add_argument("--smoke-max-steps", type=int)
    _add_convergence_run_args(workflow_candidate_parser)
    workflow_candidate_parser.add_argument("--clean-before-execute", action="store_true")
    workflow_candidate_parser.add_argument("--max-repair-attempts", type=int, default=5)
    workflow_candidate_parser.add_argument("--skill-context-top-n", type=int, default=3)
    workflow_candidate_parser.add_argument("--base-guideline-registry-root")
    workflow_candidate_parser.add_argument("--base-guideline-registry-version", default="baseline")
    workflow_candidate_parser.add_argument("--promote-on-improvement", action="store_true")
    _add_agent_args(workflow_candidate_parser, default_use_agent=True)

    evolve_parser = subparsers.add_parser("evolve-skills")
    evolve_parser.add_argument("--trace-id", required=True)
    evolve_parser.add_argument("--trace-root", default="artifacts/traces")
    evolve_parser.add_argument("--registry-root", default="artifacts/skill_registry")
    evolve_parser.add_argument("--version", default="baseline")
    evolve_parser.add_argument("--case-path")
    evolve_parser.add_argument("--skill-type", action="append", choices=["repair", "setup"], dest="skill_types")
    evolve_parser.add_argument("--no-auto-promote", action="store_true")
    evolve_parser.add_argument("--keep-failed-candidates", action="store_true")
    evolve_parser.add_argument("--skip-threshold-maintenance", action="store_true")
    evolve_parser.add_argument("--allow-rule-fallback", action="store_true")
    evolve_parser.add_argument("--max-quality-feedback-revisions", type=int, default=2)
    _add_agent_args(evolve_parser, default_use_agent=True)

    maintain_parser = subparsers.add_parser("maintain-skills")
    maintain_parser.add_argument("--registry-root", default="artifacts/skill_registry")
    maintain_parser.add_argument("--version", default="baseline")

    maintain_candidates_parser = subparsers.add_parser("maintain-candidates")
    maintain_candidates_parser.add_argument("--registry-root", default="artifacts/skill_registry")
    maintain_candidates_parser.add_argument("--version", default="baseline")
    maintain_candidates_parser.add_argument("--similarity-threshold", type=float, default=0.62)
    maintain_candidates_parser.add_argument("--reviewer-min-merge-similarity", type=float, default=0.45)
    maintain_candidates_parser.add_argument("--proposal-id", action="append", dest="proposal_ids")
    maintain_candidates_parser.add_argument("--use-agent-reviewer", action="store_true")
    _add_agent_args(maintain_candidates_parser, default_use_agent=False)

    args = parser.parse_args(argv)
    if args.command == "list-mcp-tools":
        _print_json(MCPDispatcher().dispatch("list_mcp_tools", {}).model_dump(mode="json"))
        return 0

    if args.command == "list-tmr-cases":
        catalog = load_tmr_catalog(args.catalog_path)
        if args.items:
            _print_json(
                {
                    "dataset_id": catalog.dataset_id,
                    "role": args.role,
                    "items": catalog.setup_items(role=args.role),
                }
            )
            return 0
        _print_json(
            {
                "dataset_id": catalog.dataset_id,
                "role": args.role,
                "cases": [case.model_dump(mode="json") for case in catalog.cases_for_role(args.role)],
            }
        )
        return 0

    if args.command == "seed-skills":
        registry = SkillRegistry(args.registry_root)
        written = seed_registry(registry, version=args.version)
        _print_json({"version": args.version, "written_skill_ids": written})
        return 0

    if args.command == "list-skills":
        registry = SkillRegistry(args.registry_root)
        skills = registry.load_active_skills(version=args.version)
        _print_json({"version": args.version, "skills": [item.model_dump(mode="json") for item in skills]})
        return 0

    if args.command == "invoke-skill":
        registry = SkillRegistry(args.registry_root)
        store = TraceStore(args.trace_root)
        if args.trace_id:
            try:
                store.load(args.trace_id)
            except FileNotFoundError:
                store.create(args.trace_id, Path(args.case_path).name)
        dispatcher = MCPDispatcher(trace_store=store)
        skill = registry.load_active_skill(args.skill_id, version=args.version)
        result = SkillPlanExecutor(
            dispatcher,
            registry=registry,
            trace_store=store,
            registry_version=args.version,
        ).execute(
            skill,
            {"case_path": args.case_path},
            trace_id=args.trace_id,
        )
        _print_json(
            {
                "skill_id": result.skill_id,
                "status": result.status,
                "results": [item.model_dump(mode="json") for item in result.results],
            }
        )
        return 0

    if args.command == "repair-case-static":
        store = TraceStore(args.trace_root)
        trace_id = args.trace_id
        if trace_id:
            try:
                store.load(trace_id)
            except FileNotFoundError:
                store.create(trace_id, Path(args.case_path).name)
        dispatcher = MCPDispatcher(trace_store=store)
        validation = dispatcher.dispatch(
            "validate_case_static",
            {"case_path": args.case_path},
            trace_id=trace_id,
        )
        if validation.status == "success":
            _print_json(
                {
                    "status": "skipped",
                    "reason": "static validation already succeeds",
                    "validation": validation.model_dump(mode="json"),
                }
            )
            return 0
        repair = RepairAgent(dispatcher, trace_store=store).repair_static_findings(
            args.case_path,
            validation.artifacts.get("findings", []),
            trace_id=trace_id,
        )
        _print_json(
            {
                "status": repair.status,
                "plan": repair.plan.model_dump(mode="json") if repair.plan else None,
                "results": [item.model_dump(mode="json") for item in repair.results],
            }
        )
        return 0

    if args.command == "execute-case":
        store = TraceStore(args.trace_root)
        trace_id = args.trace_id
        if trace_id:
            try:
                store.load(trace_id)
            except FileNotFoundError:
                store.create(trace_id, Path(args.case_path).name)
        dispatcher = MCPDispatcher(trace_store=store)
        if args.clean_before_execute:
            dispatcher.dispatch(
                "clean_case_outputs",
                {"case_path": args.case_path, "dry_run": False},
                trace_id=trace_id,
            )
        if args.smoke_end_time is not None or args.smoke_write_interval is not None or args.smoke_max_steps is not None:
            smoke_run = True
            dispatcher.dispatch(
                "set_solver_smoke_controls",
                {
                    "case_path": args.case_path,
                    "end_time": args.smoke_end_time,
                    "write_interval": args.smoke_write_interval,
                    "max_steps": args.smoke_max_steps,
                },
                trace_id=trace_id,
            )
        else:
            smoke_run = False
        result = dispatcher.dispatch(
            "run_openfoam_solver",
            {
                "case_path": args.case_path,
                "solver": args.solver,
                "backend": args.backend,
                "timeout_seconds": args.timeout_seconds,
                "openfoam_source": args.openfoam_source,
                "log_suffix": args.log_suffix,
                "disable_function_objects": smoke_run,
            },
            trace_id=trace_id,
        )
        _print_json(result.model_dump(mode="json"))
        return 0

    if args.command == "repair-case-execution":
        store = TraceStore(args.trace_root)
        trace_id = args.trace_id
        if trace_id:
            try:
                store.load(trace_id)
            except FileNotFoundError:
                store.create(trace_id, Path(args.case_path).name)
        dispatcher = MCPDispatcher(trace_store=store)
        registry = SkillRegistry(args.skill_registry_root) if args.skill_registry_root else None
        base_registry = SkillRegistry(args.base_guideline_registry_root) if args.base_guideline_registry_root else None
        planning_client = _agent_client_from_args(args)
        repair = RepairAgent(
            dispatcher,
            trace_store=store,
            skill_registry=registry,
            skill_registry_version=args.skill_registry_version,
            base_guideline_registry=base_registry,
            base_guideline_registry_version=args.base_guideline_registry_version,
            planning_client=planning_client,
            skill_context_top_n=args.skill_context_top_n,
        ).repair_execution_failure(
            args.case_path,
            {"case_path": args.case_path, "solver": args.solver, "log_files": args.log_path},
            trace_id=trace_id,
        )
        _print_json(
            {
                "status": repair.status,
                "plan": repair.plan.model_dump(mode="json") if repair.plan else None,
                "results": [item.model_dump(mode="json") for item in repair.results],
                "diagnostics": repair.diagnostics,
            }
        )
        return 0

    if args.command == "run-repair-loop":
        if args.evolve_successful_skills and not args.skill_registry_root:
            raise SystemExit("--evolve-successful-skills requires --skill-registry-root")
        _validate_convergence_run_args(args)
        store = TraceStore(args.trace_root)
        dispatcher = MCPDispatcher(trace_store=store)
        registry = SkillRegistry(args.skill_registry_root) if args.skill_registry_root else None
        base_registry = SkillRegistry(args.base_guideline_registry_root) if args.base_guideline_registry_root else None
        repair_client = _agent_client_from_args(args)
        external_repair_evidence: dict[str, Any] = {}
        if args.trace_id:
            try:
                existing_trace = store.load(args.trace_id)
            except Exception:
                existing_trace = None
            if existing_trace is not None and existing_trace.intent is not None:
                external_repair_evidence["case_intent"] = existing_trace.intent.model_dump(mode="json")
        result = WorkflowController(
            dispatcher=dispatcher,
            trace_store=store,
            skill_registry=registry,
            skill_registry_version=args.skill_registry_version,
            base_guideline_registry=base_registry,
            base_guideline_registry_version=args.base_guideline_registry_version,
            repair_client=repair_client,
            budget=WorkflowBudget(
                max_repair_attempts=args.max_repair_attempts,
                solver_timeout_seconds=args.timeout_seconds,
                backend=args.backend,
                skill_context_top_n=args.skill_context_top_n,
                smoke_end_time=args.smoke_end_time,
                smoke_write_interval=args.smoke_write_interval,
                smoke_max_steps=args.smoke_max_steps,
                run_to_convergence=args.run_to_convergence,
                convergence_end_time=args.convergence_end_time,
                convergence_write_interval=args.convergence_write_interval,
                convergence_residual_threshold=args.convergence_residual_threshold,
                solver_continuation_fraction_of_latest_time=args.solver_continuation_fraction_of_latest_time,
                max_solver_continuations=args.max_solver_continuations,
                max_uncertain_solver_continuations_before_agent=(
                    args.max_uncertain_solver_continuations_before_agent
                ),
                max_slow_convergence_solver_continuations_before_agent=(
                    args.max_slow_convergence_solver_continuations_before_agent
                ),
                clean_outputs_before_solver=args.clean_before_execute,
                external_repair_evidence=external_repair_evidence,
                postprocess_default_series_mare_tolerance=args.postprocess_default_series_mare_tolerance,
                enable_residual_vlm_convergence_gate=args.enable_residual_vlm_gate,
                residual_vlm_model=args.residual_vlm_model,
                residual_vlm_base_url=args.residual_vlm_base_url,
                residual_vlm_timeout_seconds=args.residual_vlm_timeout_seconds,
                residual_vlm_max_tokens=args.residual_vlm_max_tokens,
            ),
        ).run_existing_case(args.case_path, trace_id=args.trace_id, solver=args.solver)
        evolution_result = None
        if args.evolve_successful_skills and registry is not None and result.status == "success":
            skill_evolution_client = _skill_evolution_client_from_args(args)
            evolution_result = run_skill_evolution_from_trace(
                store.load(result.trace_id),
                registry=registry,
                dispatcher=dispatcher,
                trace_store=store,
                case_path=result.case_path,
                version=args.skill_registry_version,
                skill_types=["repair"],
                skill_evolution_client=skill_evolution_client,
                allow_rule_fallback=args.allow_rule_fallback,
                auto_promote=not args.no_evolution_auto_promote,
                max_quality_feedback_revisions=args.max_quality_feedback_revisions,
            )
        _print_json(
            {
                "trace_id": result.trace_id,
                "case_path": str(result.case_path),
                "status": result.status,
                "final_execution": result.final_execution.model_dump(mode="json") if result.final_execution else None,
                "diagnostics": result.diagnostics,
                "skill_evolution": _skill_evolution_result_to_json(evolution_result) if evolution_result else None,
            }
        )
        return _workflow_status_exit_code(result.status)

    if args.command == "run-repair-benchmark":
        if args.evolve_successful_skills and not args.skill_registry_root:
            raise SystemExit("--evolve-successful-skills requires --skill-registry-root")
        repair_client = _agent_client_from_args(args)
        items = []
        for source_case in args.source_case:
            source = Path(source_case)
            for error_type in args.error_type:
                items.append(
                    RepairBenchmarkItem(
                        case_id=source.name,
                        source_case=source,
                        error_type=error_type,
                        solver=args.solver,
                    )
                )
        result = run_repair_benchmark(
            items,
            output_root=args.output_root,
            trace_root=args.trace_root,
            registry_root=args.skill_registry_root,
            registry_version=args.skill_registry_version,
            system_name=args.system_name,
            backend=args.backend,
            solver_timeout_seconds=args.timeout_seconds,
            max_repair_attempts=args.max_repair_attempts,
            repair_client=repair_client,
            skill_context_top_n=args.skill_context_top_n,
            evolve_successful_skills=args.evolve_successful_skills,
            skill_evolution_client=_skill_evolution_client_from_args(args)
            if args.evolve_successful_skills
            else None,
            evolution_auto_promote=not args.no_evolution_auto_promote,
            allow_rule_fallback=args.allow_rule_fallback,
            max_quality_feedback_revisions=args.max_quality_feedback_revisions,
            smoke_end_time=args.smoke_end_time,
            summary_path=args.summary_path,
        )
        _print_json(result.summary)
        return 0

    if args.command == "propose-repair-skills":
        store = TraceStore(args.trace_root)
        registry = SkillRegistry(args.registry_root)
        trace = store.load(args.trace_id)
        proposals = propose_repair_skills_from_trace(trace)
        written = []
        for proposal in proposals:
            registry.write_candidate(proposal)
            written.append(proposal.proposal_id)
        _print_json(
            {
                "trace_id": args.trace_id,
                "proposal_count": len(proposals),
                "proposal_ids": written,
            }
        )
        return 0

    if args.command == "propose-setup-skills":
        store = TraceStore(args.trace_root)
        registry = SkillRegistry(args.registry_root)
        trace = store.load(args.trace_id)
        proposals = propose_setup_skills_from_trace(trace)
        written = []
        for proposal in proposals:
            registry.write_candidate(proposal)
            written.append(proposal.proposal_id)
        _print_json(
            {
                "trace_id": args.trace_id,
                "proposal_count": len(proposals),
                "proposal_ids": written,
            }
        )
        return 0

    if args.command == "audit-skills":
        issues = audit_active_skill_mcp_compatibility(
            SkillRegistry(args.registry_root),
            version=args.version,
        )
        _print_json(
            {
                "version": args.version,
                "issue_count": len(issues),
                "issues": [issue.__dict__ for issue in issues],
            }
        )
        return 0

    if args.command == "verify-candidate-replay":
        store = TraceStore(args.trace_root)
        trace_id = args.trace_id
        if trace_id:
            try:
                store.load(trace_id)
            except FileNotFoundError:
                store.create(trace_id, Path(args.case_path).name)
        dispatcher = MCPDispatcher(trace_store=store)
        result = verify_candidate_by_replay(
            SkillRegistry(args.registry_root),
            args.proposal_id,
            case_path=args.case_path,
            dispatcher=dispatcher,
            trace_store=store,
            trace_id=trace_id,
        )
        _print_json(
            {
                "proposal_id": result.proposal_id,
                "status": result.status,
                "promoted_recommended": result.promoted_recommended,
                "cost": result.cost,
                "diagnostics": result.diagnostics,
                "results": [item.model_dump(mode="json") for item in result.results],
            }
        )
        return 0

    if args.command == "evaluate-candidate-workflow":
        _validate_convergence_run_args(args)
        candidate_source_registry = SkillRegistry(args.registry_root)
        evaluation_root = Path(args.evaluation_root).resolve()
        cases_root = evaluation_root / "cases" / args.proposal_id
        baseline_case = cases_root / "baseline"
        candidate_case = cases_root / "candidate"
        for path in (baseline_case, candidate_case):
            if path.exists():
                shutil.rmtree(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(Path(args.case_path), path)

        candidate_eval_registry_root = evaluation_root / "registries" / args.proposal_id / "candidate_active"
        prepare_candidate_workflow_registry(
            proposal_id=args.proposal_id,
            candidate_registry=candidate_source_registry,
            evaluation_registry_root=candidate_eval_registry_root,
            baseline_registry_root=args.baseline_registry_root,
            version=args.version,
        )

        store = TraceStore(args.trace_root)
        dispatcher = MCPDispatcher(trace_store=store)
        repair_client = _agent_client_from_args(args)
        base_guideline_registry = (
            SkillRegistry(args.base_guideline_registry_root) if args.base_guideline_registry_root else None
        )
        budget = WorkflowBudget(
            max_repair_attempts=args.max_repair_attempts,
            solver_timeout_seconds=args.timeout_seconds,
            backend=args.backend,
            skill_context_top_n=args.skill_context_top_n,
            smoke_end_time=args.smoke_end_time,
            smoke_write_interval=args.smoke_write_interval,
            smoke_max_steps=args.smoke_max_steps,
            run_to_convergence=args.run_to_convergence,
            convergence_end_time=args.convergence_end_time,
            convergence_write_interval=args.convergence_write_interval,
            convergence_residual_threshold=args.convergence_residual_threshold,
            solver_continuation_fraction_of_latest_time=args.solver_continuation_fraction_of_latest_time,
            clean_outputs_before_solver=args.clean_before_execute,
            postprocess_default_series_mare_tolerance=args.postprocess_default_series_mare_tolerance,
            enable_residual_vlm_convergence_gate=args.enable_residual_vlm_gate,
            residual_vlm_model=args.residual_vlm_model,
            residual_vlm_base_url=args.residual_vlm_base_url,
            residual_vlm_timeout_seconds=args.residual_vlm_timeout_seconds,
            residual_vlm_max_tokens=args.residual_vlm_max_tokens,
        )
        trace_prefix = args.trace_id_prefix or f"candidate-workflow-{_safe_id(args.proposal_id)}"
        baseline_result = WorkflowController(
            dispatcher=dispatcher,
            trace_store=store,
            skill_registry=SkillRegistry(args.baseline_registry_root) if args.baseline_registry_root else None,
            skill_registry_version=args.version,
            base_guideline_registry=base_guideline_registry,
            base_guideline_registry_version=args.base_guideline_registry_version,
            repair_client=repair_client,
            budget=budget,
        ).run_existing_case(
            baseline_case,
            trace_id=f"{trace_prefix}-baseline",
            solver=args.solver,
        )
        candidate_result = WorkflowController(
            dispatcher=dispatcher,
            trace_store=store,
            skill_registry=SkillRegistry(candidate_eval_registry_root),
            skill_registry_version=args.version,
            base_guideline_registry=base_guideline_registry,
            base_guideline_registry_version=args.base_guideline_registry_version,
            repair_client=repair_client,
            budget=budget,
        ).run_existing_case(
            candidate_case,
            trace_id=f"{trace_prefix}-candidate",
            solver=args.solver,
        )
        decision = decide_candidate_workflow_improvement(
            proposal_id=args.proposal_id,
            baseline=_workflow_summary(baseline_result, store),
            candidate=_workflow_summary(candidate_result, store),
        )
        record_candidate_workflow_decision(
            candidate_source_registry,
            decision,
            trace_id=f"{trace_prefix}-candidate",
        )
        promoted_path = None
        if decision.promoted_recommended and args.promote_on_improvement:
            target_root = args.target_registry_root or args.baseline_registry_root
            if not target_root:
                raise SystemExit("--promote-on-improvement requires --target-registry-root or --baseline-registry-root")
            promoted_path = _promote_candidate_into_registry(
                candidate_source_registry,
                SkillRegistry(target_root),
                args.proposal_id,
                version=args.version,
            )
        _print_json(
            {
                "proposal_id": decision.proposal_id,
                "status": decision.status,
                "promoted_recommended": decision.promoted_recommended,
                "improvement_type": decision.improvement_type,
                "promoted_path": str(promoted_path) if promoted_path else None,
                "evaluation_root": str(evaluation_root),
                "candidate_eval_registry_root": str(candidate_eval_registry_root),
                "baseline": decision.baseline.__dict__,
                "candidate": decision.candidate.__dict__,
                "diagnostics": decision.diagnostics,
            }
        )
        return 0

    if args.command == "evolve-skills":
        store = TraceStore(args.trace_root)
        trace = store.load(args.trace_id)
        registry = SkillRegistry(args.registry_root)
        dispatcher = MCPDispatcher(trace_store=store) if args.case_path else None
        skill_evolution_client = _agent_client_from_args(args)
        result = run_skill_evolution_from_trace(
            trace,
            registry=registry,
            dispatcher=dispatcher,
            trace_store=store,
            case_path=args.case_path,
            version=args.version,
            skill_types=args.skill_types or ["repair", "setup"],
            skill_evolution_client=skill_evolution_client,
            allow_rule_fallback=args.allow_rule_fallback,
            auto_promote=not args.no_auto_promote,
            reject_failed=not args.keep_failed_candidates,
            enforce_thresholds=not args.skip_threshold_maintenance,
            max_quality_feedback_revisions=args.max_quality_feedback_revisions,
        )
        _print_json(_skill_evolution_result_to_json(result))
        return 0

    if args.command == "maintain-skills":
        records = enforce_active_skill_maintenance(SkillRegistry(args.registry_root), version=args.version)
        _print_json({"version": args.version, "records": [record.__dict__ for record in records]})
        return 0

    if args.command == "maintain-candidates":
        if args.use_agent_reviewer:
            args.use_agent = True
        reviewer_client = _agent_client_from_args(args) if args.use_agent_reviewer else None
        records = maintain_guidance_candidates(
            SkillRegistry(args.registry_root),
            version=args.version,
            proposal_ids=args.proposal_ids,
            similarity_threshold=args.similarity_threshold,
            reviewer_client=reviewer_client,
            reviewer_min_merge_similarity=args.reviewer_min_merge_similarity,
        )
        _print_json({"version": args.version, "records": [record.__dict__ for record in records]})
        return 0

    client = _agent_client_from_args(args)
    requirement = _read_requirement(args)

    if args.command == "parse-intent":
        intent = parse_case_intent(requirement, mesh_path=args.mesh_path, client=client)
        _print_json(intent.model_dump(mode="json"))
        return 0

    retriever = ReferenceRetriever(args.inventory_path, args.index_scope_path)
    if args.command == "retrieve":
        intent = parse_case_intent(requirement, mesh_path=args.mesh_path, client=client)
        candidates = retriever.retrieve(intent, limit=args.limit)
        _print_json(
            {
                "intent": intent.model_dump(mode="json"),
                "references": [item.model_dump(mode="json") for item in candidates],
            }
        )
        return 0

    if args.command == "prepare-case":
        trace_store = TraceStore(args.trace_root)
        dispatcher = MCPDispatcher(trace_store=trace_store)
        registry = SkillRegistry(args.skill_registry_root) if args.skill_registry_root else None
        base_registry = SkillRegistry(args.base_guideline_registry_root) if args.base_guideline_registry_root else None
        constructor = CaseConstructor(_tutorials_root_from_inventory(retriever), dispatcher=dispatcher)
        controller = SetupController(
            retriever=retriever,
            constructor=constructor,
            dispatcher=dispatcher,
            trace_store=trace_store,
            intent_client=client,
            setup_client=client,
            skill_registry=registry,
            skill_registry_version=args.skill_registry_version,
            base_guideline_registry=base_registry,
            base_guideline_registry_version=args.base_guideline_registry_version,
            enable_postprocessing=not args.disable_postprocessing,
        )
        result = controller.prepare_case(
            requirement,
            args.output_root,
            mesh_path=args.mesh_path,
            solver=args.solver,
            trace_id=args.trace_id,
            case_name=args.case_name,
        )
        _print_json(
            {
                "trace_id": result.trace_id,
                "intent": result.intent.model_dump(mode="json"),
                "case_path": str(result.construction.artifact.case_path),
                "selected_reference": result.references[0].model_dump(mode="json"),
                "static_validation": result.static_validation.model_dump(mode="json"),
            }
        )
        return 0

    if args.command == "run-workflow":
        if args.evolve_successful_skills and not args.skill_registry_root:
            raise SystemExit("--evolve-successful-skills requires --skill-registry-root")
        _validate_convergence_run_args(args)
        trace_store = TraceStore(args.trace_root)
        dispatcher = MCPDispatcher(trace_store=trace_store)
        registry = SkillRegistry(args.skill_registry_root) if args.skill_registry_root else None
        base_registry = SkillRegistry(args.base_guideline_registry_root) if args.base_guideline_registry_root else None
        constructor = CaseConstructor(_tutorials_root_from_inventory(retriever), dispatcher=dispatcher)
        setup_controller = SetupController(
            retriever=retriever,
            constructor=constructor,
            dispatcher=dispatcher,
            trace_store=trace_store,
            intent_client=client,
            setup_client=client,
            skill_registry=registry,
            skill_registry_version=args.skill_registry_version,
            base_guideline_registry=base_registry,
            base_guideline_registry_version=args.base_guideline_registry_version,
            enable_postprocessing=not args.disable_postprocessing,
        )
        workflow_controller = WorkflowController(
            dispatcher=dispatcher,
            trace_store=trace_store,
            skill_registry=registry,
            skill_registry_version=args.skill_registry_version,
            base_guideline_registry=base_registry,
            base_guideline_registry_version=args.base_guideline_registry_version,
            repair_client=client,
            budget=WorkflowBudget(
                max_repair_attempts=args.max_repair_attempts,
                solver_timeout_seconds=args.timeout_seconds,
                backend=args.backend,
                smoke_end_time=args.smoke_end_time,
                smoke_write_interval=args.smoke_write_interval,
                smoke_max_steps=args.smoke_max_steps,
                run_to_convergence=args.run_to_convergence,
                convergence_end_time=args.convergence_end_time,
                convergence_write_interval=args.convergence_write_interval,
                convergence_residual_threshold=args.convergence_residual_threshold,
                solver_continuation_fraction_of_latest_time=args.solver_continuation_fraction_of_latest_time,
                max_solver_continuations=args.max_solver_continuations,
                max_uncertain_solver_continuations_before_agent=(
                    args.max_uncertain_solver_continuations_before_agent
                ),
                max_slow_convergence_solver_continuations_before_agent=(
                    args.max_slow_convergence_solver_continuations_before_agent
                ),
                clean_outputs_before_solver=args.clean_before_execute,
                enable_postprocess_feedback=not args.disable_postprocessing,
                repair_postprocess_failures=not args.no_repair_postprocess_failures,
                postprocess_quality_mode=args.postprocess_quality_mode,
                postprocess_default_series_mare_tolerance=args.postprocess_default_series_mare_tolerance,
                enable_residual_vlm_convergence_gate=args.enable_residual_vlm_gate,
                residual_vlm_model=args.residual_vlm_model,
                residual_vlm_base_url=args.residual_vlm_base_url,
                residual_vlm_timeout_seconds=args.residual_vlm_timeout_seconds,
                residual_vlm_max_tokens=args.residual_vlm_max_tokens,
            ),
        )
        result = EndToEndWorkflowController(
            setup_controller=setup_controller,
            workflow_controller=workflow_controller,
            trace_store=trace_store,
            skill_registry=registry,
            skill_registry_version=args.skill_registry_version,
            skill_evolution_client=_skill_evolution_client_from_args(args),
            allow_rule_fallback=args.allow_rule_fallback,
            evolution_auto_promote=not args.no_evolution_auto_promote,
            skill_evolution_timeout_seconds=args.skill_evolution_timeout_seconds,
            max_quality_feedback_revisions=args.max_quality_feedback_revisions,
        ).run(
            requirement,
            args.output_root,
            mesh_path=args.mesh_path,
            trace_id=args.trace_id,
            case_name=args.case_name,
            solver=args.solver,
            evolve_successful_skills=args.evolve_successful_skills,
        )
        _print_json(
            {
                "trace_id": result.trace_id,
                "case_path": str(result.case_path),
                "status": result.status,
                "intent": result.setup.intent.model_dump(mode="json"),
                "selected_reference": result.setup.references[0].model_dump(mode="json"),
                "static_validation": result.setup.static_validation.model_dump(mode="json"),
                "final_execution": result.workflow.final_execution.model_dump(mode="json")
                if result.workflow.final_execution
                else None,
                "diagnostics": result.workflow.diagnostics,
                "skill_evolution": _skill_evolution_result_to_json(result.skill_evolution)
                if result.skill_evolution
                else None,
            }
        )
        return _workflow_status_exit_code(result.status)

    raise AssertionError(f"unhandled command: {args.command}")


def _workflow_status_exit_code(status: str) -> int:
    return 0 if status == "success" else 1


def _workflow_summary(result: Any, store: TraceStore) -> WorkflowRunSummary:
    trace = store.load(result.trace_id)
    actions = list(trace.actions)
    results = list(trace.results)
    repair_events = [
        event for event in trace.workflow_events if isinstance(event, dict) and event.get("type") == "workflow_repair_attempt"
    ]
    solver_events = [
        event for event in trace.workflow_events if isinstance(event, dict) and event.get("type") == "workflow_solver_attempt"
    ]
    final_metrics: dict[str, Any] = {}
    if solver_events:
        metrics = solver_events[-1].get("run_metrics")
        if isinstance(metrics, dict):
            final_metrics = metrics
    return WorkflowRunSummary(
        status=result.status,
        trace_id=result.trace_id,
        case_path=str(result.case_path),
        openfoam_executions=sum(1 for item in actions if item.tool_name == "run_openfoam_solver"),
        static_validations=sum(1 for item in actions if item.tool_name == "validate_case_static"),
        repair_attempts=len(repair_events),
        mcp_actions=len(actions),
        failed_mcp_actions=sum(1 for item in results if item.status != "success"),
        solver_step_count=int(final_metrics.get("solver_step_count") or 0),
        last_time=_optional_float(final_metrics.get("last_time")),
        score=_optional_float(final_metrics.get("score")),
    )


def _promote_candidate_into_registry(
    source_registry: SkillRegistry,
    target_registry: SkillRegistry,
    proposal_id: str,
    *,
    version: str,
) -> Path:
    if source_registry.root.resolve() != target_registry.root.resolve():
        source = source_registry.root / "candidates" / proposal_id
        if not source.is_dir():
            raise FileNotFoundError(f"candidate proposal not found: {proposal_id}")
        target = target_registry.root / "candidates" / proposal_id
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target)
    return target_registry.promote_candidate(proposal_id, version=version)


def _optional_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_id(value: str) -> str:
    return "".join(char if char.isalnum() or char in {"-", "_"} else "-" for char in value)[:96]


def _add_requirement_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--requirement")
    group.add_argument("--requirement-file")
    parser.add_argument("--mesh-path")
    _add_agent_args(parser, default_use_agent=False)
    parser.add_argument(
        "--inventory-path",
        default="artifacts/reference_inventory/tutorial_case_inventory.json",
    )
    parser.add_argument(
        "--index-scope-path",
        default="artifacts/reference_inventory/openfoam_v2406_index_scope.json",
    )


def _add_agent_args(parser: argparse.ArgumentParser, *, default_use_agent: bool) -> None:
    parser.set_defaults(use_agent=default_use_agent)
    parser.add_argument("--use-agent", dest="use_agent", action="store_true")
    parser.add_argument("--no-agent", dest="use_agent", action="store_false")
    parser.add_argument("--agent-provider", choices=["deepseek", "qwen", "glm"], default="deepseek")
    parser.add_argument("--agent-timeout-seconds", type=int, default=None)
    parser.add_argument("--agent-max-retries", type=int, default=None)
    parser.add_argument("--use-deepseek", dest="use_agent", action="store_true")
    parser.add_argument("--use-qwen", action="store_true")
    parser.add_argument("--use-glm", action="store_true")


def _add_missing_agent_args(parser: argparse.ArgumentParser, *, default_use_agent: bool) -> None:
    parser.set_defaults(use_agent=default_use_agent)
    existing = set(parser._option_string_actions)  # argparse has no public option lookup API.
    if "--use-agent" not in existing:
        parser.add_argument("--use-agent", dest="use_agent", action="store_true")
    if "--no-agent" not in existing:
        parser.add_argument("--no-agent", dest="use_agent", action="store_false")
    if "--agent-provider" not in existing:
        parser.add_argument("--agent-provider", choices=["deepseek", "qwen", "glm"], default="deepseek")
    if "--agent-timeout-seconds" not in existing:
        parser.add_argument("--agent-timeout-seconds", type=int, default=None)
    if "--agent-max-retries" not in existing:
        parser.add_argument("--agent-max-retries", type=int, default=None)
    if "--use-deepseek" not in existing:
        parser.add_argument("--use-deepseek", dest="use_agent", action="store_true")
    if "--use-qwen" not in existing:
        parser.add_argument("--use-qwen", action="store_true")
    if "--use-glm" not in existing:
        parser.add_argument("--use-glm", action="store_true")


def _add_skill_evolution_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--skill-evolution-timeout-seconds", type=int, default=30)
    parser.add_argument("--skill-evolution-max-retries", type=int, default=1)
    parser.add_argument("--max-quality-feedback-revisions", type=int, default=2)


def _add_convergence_run_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--run-to-convergence",
        action="store_true",
        help="Run the workflow in residual-convergence mode instead of smoke mode.",
    )
    parser.add_argument(
        "--convergence-end-time",
        type=float,
        help="Optional controlDict endTime to set before convergence-mode solver attempts.",
    )
    parser.add_argument(
        "--convergence-write-interval",
        type=float,
        help="Optional controlDict writeInterval to set before convergence-mode solver attempts.",
    )
    parser.add_argument(
        "--convergence-residual-threshold",
        type=float,
        default=1e-6,
        help="Residual threshold used by assess_openfoam_convergence in convergence mode.",
    )
    parser.add_argument(
        "--solver-continuation-fraction-of-latest-time",
        type=float,
        help=(
            "When continuing an unconverged solver run, add this fraction of the latest available "
            "time instead of using the default full-span extension."
        ),
    )
    parser.add_argument(
        "--max-solver-continuations",
        type=int,
        default=2,
        help="Maximum automatic solver continuations before the workflow must stop or delegate.",
    )
    parser.add_argument(
        "--max-uncertain-solver-continuations-before-agent",
        type=int,
        default=2,
        help="Maximum uncertain residual continuations before delegating to the agent.",
    )
    parser.add_argument(
        "--max-slow-convergence-solver-continuations-before-agent",
        type=int,
        default=4,
        help="Maximum slow-convergence continuations before numerical-efficiency agent review.",
    )
    parser.add_argument(
        "--postprocess-default-series-mare-tolerance",
        type=float,
        default=0.05,
        help=(
            "Default mean absolute relative error tolerance for strict postprocess curve comparisons "
            "when a reference does not provide an explicit tolerance."
        ),
    )
    parser.add_argument(
        "--enable-residual-vlm-gate",
        action="store_true",
        help=(
            "Require a residual-tail plot VLM check in addition to deterministic residual plateau "
            "criteria before accepting residual-only convergence."
        ),
    )
    parser.add_argument(
        "--residual-vlm-model",
        default="ZHIPU/GLM-5.3-Flash",
        help="OpenAI-compatible VLM model used by --enable-residual-vlm-gate.",
    )
    parser.add_argument(
        "--residual-vlm-base-url",
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
        help="OpenAI-compatible base URL used by --enable-residual-vlm-gate.",
    )
    parser.add_argument(
        "--residual-vlm-timeout-seconds",
        type=int,
        default=120,
        help="Wall-clock timeout for one residual VLM gate request.",
    )
    parser.add_argument(
        "--residual-vlm-max-tokens",
        type=int,
        default=4096,
        help="Maximum response tokens for one residual VLM gate request.",
    )


def _validate_convergence_run_args(args: argparse.Namespace) -> None:
    run_to_convergence = bool(getattr(args, "run_to_convergence", False))
    convergence_values = [
        getattr(args, "convergence_end_time", None),
        getattr(args, "convergence_write_interval", None),
        getattr(args, "solver_continuation_fraction_of_latest_time", None),
    ]
    if any(value is not None for value in convergence_values) and not run_to_convergence:
        raise SystemExit("--convergence-* options require --run-to-convergence")
    if getattr(args, "convergence_residual_threshold", 1e-6) <= 0:
        raise SystemExit("--convergence-residual-threshold must be positive")
    if getattr(args, "postprocess_default_series_mare_tolerance", 0.05) <= 0:
        raise SystemExit("--postprocess-default-series-mare-tolerance must be positive")
    if getattr(args, "max_solver_continuations", 2) < 0:
        raise SystemExit("--max-solver-continuations must be non-negative")
    if getattr(args, "max_uncertain_solver_continuations_before_agent", 2) < 0:
        raise SystemExit("--max-uncertain-solver-continuations-before-agent must be non-negative")
    if getattr(args, "max_slow_convergence_solver_continuations_before_agent", 4) < 0:
        raise SystemExit("--max-slow-convergence-solver-continuations-before-agent must be non-negative")
    if getattr(args, "residual_vlm_timeout_seconds", 120) <= 0:
        raise SystemExit("--residual-vlm-timeout-seconds must be positive")
    if getattr(args, "residual_vlm_max_tokens", 4096) <= 0:
        raise SystemExit("--residual-vlm-max-tokens must be positive")
    if (
        getattr(args, "solver_continuation_fraction_of_latest_time", None) is not None
        and getattr(args, "solver_continuation_fraction_of_latest_time") <= 0
    ):
        raise SystemExit("--solver-continuation-fraction-of-latest-time must be positive")
    if not run_to_convergence:
        return
    if (
        getattr(args, "smoke_end_time", None) is not None
        or getattr(args, "smoke_write_interval", None) is not None
        or getattr(args, "smoke_max_steps", None) is not None
    ):
        raise SystemExit("--run-to-convergence cannot be combined with --smoke-* controls")


def _agent_client_from_args(args: argparse.Namespace) -> object | None:
    if (
        not getattr(args, "use_agent", False)
        and not getattr(args, "use_qwen", False)
        and not getattr(args, "use_glm", False)
    ):
        return None
    _load_model_env_defaults()
    provider = getattr(args, "agent_provider", "deepseek")
    if getattr(args, "use_qwen", False):
        provider = "qwen"
    if getattr(args, "use_glm", False):
        provider = "glm"
    if provider == "qwen":
        client = QwenClient.from_env()
    elif provider == "glm":
        client = GlmClient.from_env()
    else:
        client = DeepSeekClient.from_env()
    timeout_seconds = getattr(args, "agent_timeout_seconds", None)
    if timeout_seconds is not None and hasattr(client, "timeout_seconds"):
        client.timeout_seconds = timeout_seconds
    max_retries = getattr(args, "agent_max_retries", None)
    if max_retries is not None and hasattr(client, "max_retries"):
        client.max_retries = max_retries
    return client


def _skill_evolution_client_from_args(args: argparse.Namespace) -> object | None:
    client = _agent_client_from_args(args)
    if client is None:
        return None
    timeout_seconds = getattr(args, "skill_evolution_timeout_seconds", None)
    if timeout_seconds is not None and hasattr(client, "timeout_seconds"):
        client.timeout_seconds = timeout_seconds
    max_retries = getattr(args, "skill_evolution_max_retries", None)
    if max_retries is not None and hasattr(client, "max_retries"):
        client.max_retries = max_retries
    return client


def _tutorials_root_from_inventory(retriever: ReferenceRetriever) -> Path:
    root = retriever.tutorials_root
    if not root:
        raise ValueError("tutorial inventory does not contain tutorials_root")
    return Path(root)


def _read_requirement(args: argparse.Namespace) -> str:
    if args.requirement_file:
        return Path(args.requirement_file).read_text(encoding="utf-8", errors="replace")
    return args.requirement


def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def _skill_evolution_result_to_json(result) -> dict[str, Any]:
    return {
        "trace_id": result.trace_id,
        "candidate_records": [
            {
                "proposal_id": record.proposal_id,
                "source_trace_id": record.source_trace_id,
                "segment_id": record.segment_id,
                "skill_id": record.skill_id,
                "candidate_path": record.candidate_path,
                "review_status": record.review_status,
                "promoted": record.promoted,
                "rejected": record.rejected,
                "replay": {
                    "status": record.replay.status,
                    "promoted_recommended": record.replay.promoted_recommended,
                    "cost": record.replay.cost,
                    "diagnostics": record.replay.diagnostics,
                }
                if record.replay
                else None,
                "diagnostics": record.diagnostics,
            }
            for record in result.candidate_records
        ],
        "maintenance_records": [record.__dict__ for record in result.maintenance_records],
    }


def _load_model_env_defaults() -> None:
    """Load local model defaults without overriding the user's active shell."""
    from evocfd.paths import workspace_root
    candidates = [Path.cwd() / ".env", workspace_root() / ".env"]
    for candidate in candidates:
        if candidate.exists():
            _load_env_file_defaults(candidate)


def _load_env_file_defaults(path: Path) -> None:
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


if __name__ == "__main__":
    raise SystemExit(main())
