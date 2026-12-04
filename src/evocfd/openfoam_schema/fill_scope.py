from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from evocfd.contracts import ValidationFinding
from evocfd.mcp_server.tools.common import read_text
from evocfd.mcp_server.tools.foam_dict import (
    find_named_block,
    parse_boundary_field,
    parse_boundary_file,
    primitive_entry,
)


class FillScope:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    @property
    def schema_id(self) -> str:
        return str(self.payload.get("schema_id", "unknown"))

    def allowed_entry_values(self, file_key: str, entry: str) -> list[str]:
        entry_payload = self.payload.get(file_key, {}).get("entries", {}).get(entry, {})
        return [str(item) for item in entry_payload.get("allowed", [])]

    def boundary_allowed_types(self, mesh_patch_type: str, field_name: str) -> list[str]:
        rules = self.payload.get("boundaryField", {}).get("mesh_patch_type_rules", {})
        patch_rules = rules.get(mesh_patch_type, {})
        values = patch_rules.get(field_name, patch_rules.get("default", []))
        return [str(item) for item in values]


def load_fill_scope(path: str | Path) -> FillScope:
    payload = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return FillScope(payload)


def validate_case_fill_scope(case_path: str | Path, scope: FillScope) -> list[ValidationFinding]:
    root = Path(case_path)
    findings: list[ValidationFinding] = []
    findings.extend(_validate_control_dict(root, scope))
    findings.extend(_validate_boundary_fields(root, scope))
    return findings


def _validate_control_dict(root: Path, scope: FillScope) -> list[ValidationFinding]:
    path = root / "system" / "controlDict"
    if not path.is_file():
        return []
    text = read_text(path)
    findings: list[ValidationFinding] = []
    control_schema = scope.payload.get("system/controlDict", {})
    for entry in control_schema.get("required_entries", []):
        if primitive_entry(text, str(entry)) is None:
            findings.append(
                ValidationFinding(
                    type="fill_scope_missing_required_entry",
                    severity="fatal",
                    file="system/controlDict",
                    location=str(entry),
                    message=f"controlDict required entry is missing from fill scope: {entry}",
                    evidence={"schema_id": scope.schema_id},
                )
            )
    for entry, entry_schema in control_schema.get("entries", {}).items():
        value = primitive_entry(text, str(entry))
        allowed = [str(item) for item in entry_schema.get("allowed", [])]
        if value is not None and allowed and value not in allowed:
            findings.append(
                ValidationFinding(
                    type="fill_scope_value_out_of_range",
                    severity="warn",
                    file="system/controlDict",
                    location=str(entry),
                    message=f"value '{value}' is outside finite fill scope for {entry}",
                    evidence={"allowed": allowed, "schema_id": scope.schema_id},
                )
            )
    return findings


def _validate_boundary_fields(root: Path, scope: FillScope) -> list[ValidationFinding]:
    boundary_path = root / "constant" / "polyMesh" / "boundary"
    zero_dir = root / "0"
    if not boundary_path.is_file() or not zero_dir.is_dir():
        return []
    mesh_types = {str(item["name"]): str(item["type"]) for item in parse_boundary_file(read_text(boundary_path))}
    findings: list[ValidationFinding] = []
    for field_path in sorted(path for path in zero_dir.iterdir() if path.is_file()):
        field_name = field_path.name
        field_rel = field_path.relative_to(root).as_posix()
        field_text = read_text(field_path)
        patches = parse_boundary_field(field_text)
        for patch_name, patch_payload in patches.items():
            mesh_type = mesh_types.get(patch_name)
            bc_type = patch_payload.get("type")
            if not mesh_type or not bc_type:
                continue
            allowed = scope.boundary_allowed_types(mesh_type, field_name)
            if allowed and bc_type not in allowed:
                findings.append(
                    ValidationFinding(
                        type="fill_scope_boundary_type_out_of_range",
                        severity="warn",
                        file=field_rel,
                        location=f"boundaryField/{patch_name}/type",
                        message=(
                            f"boundary condition '{bc_type}' for field {field_name} on "
                            f"mesh patch type {mesh_type} is outside finite fill scope"
                        ),
                        evidence={"allowed": allowed, "schema_id": scope.schema_id},
                    )
                )
    return findings


def primitive_entry_in_block(text: str, block_name: str, entry: str) -> str | None:
    block = find_named_block(text, block_name)
    if not block:
        return None
    return primitive_entry(block.body, entry)
