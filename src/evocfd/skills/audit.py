from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from evocfd.mcp_server.schemas import OPENFOAM_MCP_TOOLS

from .registry import SkillRegistry


@dataclass(frozen=True)
class SkillCompatibilityIssue:
    skill_id: str
    severity: str
    issue_type: str
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)


def audit_active_skill_mcp_compatibility(
    registry: SkillRegistry,
    *,
    version: str = "baseline",
) -> list[SkillCompatibilityIssue]:
    issues: list[SkillCompatibilityIssue] = []
    for skill in registry.load_active_skills(version=version):
        declared_allowed = set(skill.policy.get("allowed_tools", []))
        required_tools = set(skill.policy.get("required_tools", []))
        plan_tools = {action.tool_name for action in skill.tool_plan}
        for tool_name in sorted(declared_allowed | required_tools | plan_tools):
            if tool_name not in OPENFOAM_MCP_TOOLS:
                issues.append(
                    SkillCompatibilityIssue(
                        skill_id=skill.skill_id,
                        severity="error",
                        issue_type="unknown_mcp_tool",
                        message=f"skill references unknown MCP tool: {tool_name}",
                        evidence={"tool_name": tool_name},
                    )
                )
        if declared_allowed:
            for tool_name in sorted(plan_tools - declared_allowed):
                issues.append(
                    SkillCompatibilityIssue(
                        skill_id=skill.skill_id,
                        severity="error",
                        issue_type="tool_plan_not_allowed",
                        message=f"tool_plan uses {tool_name}, but policy/mcp allowlist does not include it",
                        evidence={"tool_name": tool_name},
                    )
                )
        for action in skill.tool_plan:
            schema = OPENFOAM_MCP_TOOLS.get(action.tool_name)
            if not schema:
                continue
            missing = [key for key in schema.get("required", []) if key not in action.arguments]
            if missing:
                issues.append(
                    SkillCompatibilityIssue(
                        skill_id=skill.skill_id,
                        severity="error",
                        issue_type="tool_plan_missing_required_argument",
                        message=f"{action.tool_name} action is missing required argument(s): {', '.join(missing)}",
                        evidence={"tool_name": action.tool_name, "missing": missing},
                    )
                )
    return issues
