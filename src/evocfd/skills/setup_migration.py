from __future__ import annotations

from uuid import uuid4

from evocfd.contracts import MCPAction, Skill, SkillProposal


def propose_setup_prevention_skill_from_repair_skill(repair_skill: Skill) -> SkillProposal | None:
    """Create a setup-stage prevention candidate from a repair skill's observable scope."""

    if repair_skill.skill_type != "repair":
        return None
    files = sorted({str(item).replace("\\", "/") for item in repair_skill.retrieval_keys.get("files", [])})
    if not files:
        return None
    error_types = sorted({str(item) for item in repair_skill.retrieval_keys.get("error_types", [])})
    tools = _setup_prevention_tools(files, error_types)
    if not tools:
        return None
    skill_id = f"setup_prevent_{_slug_from_files(files)}_{uuid4().hex[:6]}"
    candidate = Skill(
        skill_id=skill_id,
        skill_type="setup",
        intent=(
            "Prevent setup-time OpenFOAM case defects that previously required repair: "
            + ", ".join(error_types or ["repair-derived defect"])
            + "."
        ),
        retrieval_keys={
            "error_types": ["setup_openfoam_case"],
            "files": files,
            "solvers": sorted(repair_skill.retrieval_keys.get("solvers", [])),
            "task_tags": ["setup", "setup_consistency", "repair_to_setup_migration"],
            "source_repair_error_types": error_types,
        },
        policy={
            "skill_mode": "guidance",
            "required_tools": tools,
            "allowed_tools": sorted(set(tools) | {"read_openfoam_file", "inspect_openfoam_dict"}),
            "apply_when": [
                "current setup context touches the same files as the source repair skill",
                "use this as prevention guidance before the first solver run",
            ],
            "avoid_when": [
                "source repair file evidence does not match the current setup files",
                "the user explicitly requested a conflicting setup policy",
            ],
            "source_repair_skill_id": repair_skill.skill_id,
            "source_repair_error_types": error_types,
        },
        tool_plan=[],
        forbidden_actions=[
            "do not edit constant/polyMesh files",
            "do not override explicit user requirements",
            "do not promote to macro_tool_plan without setup replay evidence",
        ],
        validation_protocol=[
            "validate_case_static must pass after setup",
            "first solver run should not reproduce the source repair error type",
            "no new fatal findings compared with the pre-skill setup baseline",
        ],
        history=[
            {
                "type": "proposed_from_repair_skill_migration",
                "source_repair_skill_id": repair_skill.skill_id,
                "source_repair_error_types": error_types,
            }
        ],
    )
    return SkillProposal(
        proposal_id=f"proposal-{candidate.skill_id}-{uuid4().hex[:8]}",
        source_trace_ids=[],
        candidate_skill=candidate,
        source_evidence={
            "extraction_method": "repair_to_setup_migration",
            "source_repair_skill_id": repair_skill.skill_id,
            "source_repair_error_types": error_types,
            "source_files": files,
            "skill_mode": "guidance",
        },
    )


def _setup_prevention_tools(files: list[str], error_types: list[str]) -> list[str]:
    tools = {"validate_case_static"}
    if any(item.startswith("0/") for item in files):
        tools.update({"inspect_mesh_boundary", "infer_patch_roles", "reconcile_boundary_fields"})
    if any(item.startswith("system/") for item in files):
        tools.update({"read_openfoam_file", "inspect_openfoam_dict"})
    if any(error in {"missing_fvsolution_entry", "missing_fvschemes_entry"} for error in error_types):
        tools.add("inspect_openfoam_dict")
    return sorted(tools)


def _slug_from_files(files: list[str]) -> str:
    first = files[0] if files else "generic"
    stem = first.replace("system/", "").replace("constant/", "").replace("0/", "")
    return "".join(char if char.isalnum() else "_" for char in stem.lower()).strip("_") or "generic"
