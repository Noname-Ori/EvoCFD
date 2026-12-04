"""Initialize, inspect and exercise an independent EvoCFD workspace."""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
from pathlib import Path
from uuid import uuid4

from evocfd.paths import asset_path


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def index_references(workspace: Path, tutorials: Path) -> dict:
    from evocfd.reference_scanner.tutorials import scan_tutorials
    from evocfd.reference_scanner.index_scope import build_index_scope
    tutorials = tutorials.resolve()
    if not tutorials.is_dir():
        raise ValueError(f"Reference directory does not exist: {tutorials}")
    inventory = scan_tutorials(tutorials)
    if not inventory["cases"]:
        raise ValueError("No reference cases found; existing inventory was not replaced")
    scope = build_index_scope(tutorials, asset_path("configs", "openfoam_v2406_fill_scope.yaml"))
    target = workspace / "artifacts/reference_inventory"
    # Relative roots survive moving the whole initialized workspace.
    inventory["tutorials_root"] = os.path.relpath(tutorials, target).replace("\\", "/")
    write_json(target / "tutorial_case_inventory.json", inventory)
    write_json(target / "openfoam_v2406_index_scope.json", scope)
    return {"reference_cases": len(inventory["cases"]), "inventory": str(target)}


def initialize(workspace: Path) -> dict:
    workspace = workspace.resolve()
    if workspace.exists() and any(workspace.iterdir()):
        raise ValueError(f"Choose a new or empty workspace: {workspace}")
    workspace.mkdir(parents=True, exist_ok=True)
    for source, destination in [
        ("active_skill_registry", "artifacts/skill_registry"),
        ("base_guideline_registry", "artifacts/base_guideline_registry"),
        ("configs", "configs"), ("data", "data"), ("examples", "examples"),
    ]:
        shutil.copytree(asset_path(source), workspace / destination)
    result = index_references(workspace, workspace / "examples/references")
    write_json(workspace / "evocfd-workspace.json", {
        "format_version": 1, "active_skills": 39, "base_guidelines": 25,
        "reference_inventory": "artifacts/reference_inventory/tutorial_case_inventory.json",
    })
    return {"workspace": str(workspace), **result}


def doctor(workspace: Path, probe: bool = False) -> dict:
    from evocfd.mcp_server import MCPDispatcher
    from evocfd.mcp_server.schemas import OPENFOAM_MCP_TOOLS
    from evocfd.skills import SkillRegistry, audit_active_skill_mcp_compatibility
    report = {"workspace": str(workspace), "mcp_tools": len(OPENFOAM_MCP_TOOLS), "registries": {}}
    errors = []
    for name in ["skill_registry", "base_guideline_registry"]:
        root = workspace / "artifacts" / name
        if not (root / "active/baseline").is_dir():
            errors.append(f"Missing {name}; run evocfd-project init first")
            continue
        registry = SkillRegistry(root)
        issues = audit_active_skill_mcp_compatibility(registry)
        report["registries"][name] = {"skills": len(registry.load_active_skills()),
            "issues": [dataclasses.asdict(issue) for issue in issues]}
        errors.extend(issue.message for issue in issues if issue.severity == "error")
    if not (workspace / "artifacts/reference_inventory/tutorial_case_inventory.json").is_file():
        errors.append("Reference inventory missing")
    if os.environ.get("EVO_CFD_DISABLE_STATIC_VALIDATION", "").lower() in {"1", "true", "yes", "on"}:
        errors.append("Static validation is disabled by an ablation environment variable")
    if probe:
        result = MCPDispatcher().dispatch("probe_openfoam_environment", {})
        report["openfoam"] = result.model_dump(mode="json")
        if result.status != "success":
            errors.append("OpenFOAM unavailable; offline operations remain usable")
    report.update(errors=errors, status="failed" if errors else "success")
    return report


def demo(workspace: Path, solve: bool = False, backend: str = "auto") -> dict:
    from evocfd.case_setup import CaseConstructor
    from evocfd.controller import SetupController
    from evocfd.mcp_server import MCPDispatcher
    from evocfd.reference_retrieval import ReferenceRetriever
    from evocfd.skills import SkillRegistry, SkillPlanExecutor
    from evocfd.traces import TraceStore
    if os.environ.get("EVO_CFD_DISABLE_STATIC_VALIDATION", "").lower() in {"1", "true", "yes", "on"}:
        raise ValueError("Enable static validation before running the acceptance demo")
    inventory = workspace / "artifacts/reference_inventory"
    retriever = ReferenceRetriever(inventory / "tutorial_case_inventory.json",
        inventory / "openfoam_v2406_index_scope.json")
    traces = TraceStore(workspace / "artifacts/traces")
    dispatcher = MCPDispatcher(trace_store=traces)
    registry = SkillRegistry(workspace / "artifacts/skill_registry")
    base = SkillRegistry(workspace / "artifacts/base_guideline_registry")
    controller = SetupController(retriever=retriever,
        constructor=CaseConstructor(retriever.tutorials_root, dispatcher=dispatcher),
        dispatcher=dispatcher, trace_store=traces, skill_registry=registry,
        base_guideline_registry=base, enable_postprocessing=False)
    run_id = "demo-" + uuid4().hex[:10]
    result = controller.prepare_case(
        "Transient incompressible laminar lid-driven cavity flow using icoFoam. "
        "Kinematic viscosity 0.01 m2/s, moving lid velocity (1 0 0), fixed no-slip walls.",
        workspace / "artifacts/cases", solver="icoFoam", trace_id=run_id, case_name=run_id,
    )
    case = Path(result.construction.artifact.case_path)
    skill = base.load_active_skill("base_static_deterministic_repair_macro_v1")
    invocation = SkillPlanExecutor(dispatcher, registry=base, trace_store=traces).execute(
        skill, {"case_path": str(case)}, trace_id=run_id)
    checks = [result.static_validation]
    if solve and all(c.status == "success" for c in checks) and invocation.status == "success":
        for name, args in [
            ("run_openfoam_utility", {"utility": "checkMesh"}),
            ("run_openfoam_solver", {"solver": "icoFoam", "timeout_seconds": 120}),
        ]:
            check = dispatcher.dispatch(name, {"case_path": str(case), "backend": backend, **args}, trace_id=run_id)
            checks.append(check)
            if check.status != "success":
                break
    report = {"status": "success" if all(c.status == "success" for c in checks)
        and invocation.status == "success" else "failed", "case_path": str(case),
        "trace_id": run_id, "skill_status": invocation.status,
        "skill_tool_calls": len(invocation.results), "solver_requested": solve,
        "checks": [c.model_dump(mode="json") for c in checks]}
    write_json(workspace / "artifacts" / f"{run_id}.json", report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evocfd-project")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ["init", "doctor", "demo", "index"]:
        sub = commands.add_parser(name)
        sub.add_argument("--workspace", type=Path, required=True)
        if name == "doctor": sub.add_argument("--probe-openfoam", action="store_true")
        if name == "demo":
            sub.add_argument("--solve", action="store_true")
            sub.add_argument("--backend", choices=["auto", "native", "wsl"], default="auto")
        if name == "index": sub.add_argument("--tutorials", type=Path, required=True)
    args = parser.parse_args(argv)
    workspace = args.workspace.expanduser().resolve()
    os.environ["EVOCFD_WORKSPACE"] = str(workspace)
    try:
        if args.command == "init": result = initialize(workspace)
        elif args.command == "doctor": result = doctor(workspace, args.probe_openfoam)
        elif args.command == "demo": result = demo(workspace, args.solve, args.backend)
        else: result = index_references(workspace, args.tutorials)
    except (ValueError, OSError) as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result.get("status") == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
