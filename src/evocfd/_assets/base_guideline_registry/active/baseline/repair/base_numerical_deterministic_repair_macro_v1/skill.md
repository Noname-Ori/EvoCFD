# Base Numerical Deterministic Repair Macro

Use this deterministic router only after the runtime numerical diagnostic agent reports `bounded_repair_possible` and emits concrete `recommended_mcp_actions` from current case evidence.

The router may authorize bounded numerical MCP actions such as pressure solver fallback, SIMPLE stabilization, limited non-orthogonal schemes, field relaxation, positive thermodynamic startup energy, transport solver fallback, velocity startup guards, and direct internal-field initialization when the diagnostic evidence proves the action is mechanical.

It must not choose physical models, invent missing freestream or turbulence quantities, or replay actions from older logs. If the diagnostic status is `diagnosis_only` or `insufficient_evidence`, continue to guidance or LLM repair instead.

Every modifying action must be followed by static or legality validation before the next solver attempt.
