# Purpose

Route fatal `validate_case_static` findings that already carry deterministic repair evidence through a base repair skill before LLM repair is attempted.

# Typical Symptoms

- Static validation reports a fatal OpenFOAM contract issue.
- The finding evidence names a conservative MCP repair tool, or the finding type is covered by a deterministic static-contract rule.
- The repair should be a bounded dictionary/field-structure correction, not a new physical modeling decision.

# Diagnostic Checklist

1. Run `validate_case_static`.
2. Select only findings whose type and evidence match the deterministic static repair allowlist.
3. Build the minimal MCP tool plan for those findings.
4. Execute the MCP tools.
5. Run `validate_case_static` again and stop if new unsupported fatal findings remain.

# MCP Tool Guidance

This skill is implemented as a deterministic router in `RepairAgent`, not as a normal retrieved macro with a fixed tool plan. It may dispatch only allowlisted MCP tools whose arguments are determined by static validation evidence.

For ablation or demonstration runs, set `EVO_CFD_STATIC_DETERMINISTIC_REPAIR_MODE=skill_required`. In that mode, deterministic static repairs are not executed unless this base router skill is available from the base guideline registry.

# Limits

- Do not infer solver identity, turbulence model, thermophysical model, or numerical stabilization choices.
- It may add missing turbulence transport solver/scheme/wall-distance entries only after `validate_case_static` has selected the active turbulence model and named `normalize_turbulence_transport_numerics`.
- Do not patch unknown field dimensions.
- Do not treat numerical divergence as deterministic unless a separate static contract finding identifies a concrete structural repair.

# Fallback

If the router cannot form a deterministic plan, or if the deterministic repair does not clear static validation, continue to retrieved guidance skills or LLM repair.

## Embedded Router Coverage

This base deterministic skill also authorizes RepairAgent static branches that translate covered validation findings into bounded MCP tool plans. Without this skill, those embedded deterministic branches must not run as hidden no-skill behavior.
