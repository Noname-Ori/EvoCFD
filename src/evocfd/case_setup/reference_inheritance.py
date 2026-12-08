from __future__ import annotations

from pathlib import Path
from typing import Any

from evocfd.contracts import AssumptionRecord, CaseIntent, ReferenceCaseCandidate
from evocfd.mcp_server.tools.common import read_text
from evocfd.mcp_server.tools.foam_dict import (
    find_named_block,
    parse_boundary_field,
    primitive_entries,
    primitive_entry,
)


class ReferenceInheritanceEngine:
    """Extract explicit assumptions inherited from the selected reference case."""

    def collect(
        self,
        case_path: str | Path,
        *,
        intent: CaseIntent,
        reference: ReferenceCaseCandidate,
    ) -> list[AssumptionRecord]:
        root = Path(case_path)
        records: list[AssumptionRecord] = []
        records.extend(self._control_dict(root, intent, reference))
        records.extend(self._constant_properties(root, reference))
        records.extend(self._field_defaults(root, reference))
        return records

    def _control_dict(
        self,
        root: Path,
        intent: CaseIntent,
        reference: ReferenceCaseCandidate,
    ) -> list[AssumptionRecord]:
        path = root / "system" / "controlDict"
        if not path.is_file():
            return []
        text = read_text(path)
        entries = primitive_entries(text)
        records = []
        for key in ("application", "startFrom", "startTime", "stopAt", "endTime", "deltaT", "writeControl", "writeInterval"):
            if key in entries:
                source = "user" if key == "application" and intent.solver_hint else "reference_case"
                records.append(
                    _record(
                        key=f"system.controlDict.{key}",
                        value=entries[key],
                        source=source,
                        reference=reference,
                        file="system/controlDict",
                    )
                )
        return records

    def _constant_properties(
        self,
        root: Path,
        reference: ReferenceCaseCandidate,
    ) -> list[AssumptionRecord]:
        records: list[AssumptionRecord] = []
        for rel in (
            "constant/transportProperties",
            "constant/turbulenceProperties",
            "constant/thermophysicalProperties",
        ):
            path = root / rel
            if not path.is_file():
                continue
            entries = primitive_entries(read_text(path))
            for key, value in entries.items():
                records.append(
                    _record(
                        key=f"{rel.replace('/', '.')}.{key}",
                        value=value,
                        source="reference_case",
                        reference=reference,
                        file=rel,
                    )
                )
        return records

    def _field_defaults(
        self,
        root: Path,
        reference: ReferenceCaseCandidate,
    ) -> list[AssumptionRecord]:
        zero = root / "0"
        if not zero.is_dir():
            return []
        records: list[AssumptionRecord] = []
        for field_path in sorted(path for path in zero.iterdir() if path.is_file()):
            text = read_text(field_path)
            field_name = field_path.name
            rel = field_path.relative_to(root).as_posix()
            dimensions = primitive_entry(text, "dimensions")
            internal = primitive_entry(text, "internalField")
            if dimensions is not None:
                records.append(
                    _record(
                        key=f"fields.{field_name}.dimensions",
                        value=dimensions,
                        source="reference_case",
                        reference=reference,
                        file=rel,
                    )
                )
            if internal is not None:
                records.append(
                    _record(
                        key=f"fields.{field_name}.internalField",
                        value=internal,
                        source="reference_case",
                        reference=reference,
                        file=rel,
                    )
                )
            for patch, entries in _boundary_entries(text).items():
                records.append(
                    _record(
                        key=f"fields.{field_name}.boundaryField.{patch}",
                        value=entries,
                        source="reference_case",
                        reference=reference,
                        file=rel,
                        confidence=0.9,
                    )
                )
        return records


def _boundary_entries(text: str) -> dict[str, dict[str, Any]]:
    parsed = parse_boundary_field(text)
    result: dict[str, dict[str, Any]] = {}
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return result
    for patch_name in parsed:
        patch_block = find_named_block(boundary.body, patch_name)
        if not patch_block:
            result[patch_name] = parsed[patch_name]
        else:
            result[patch_name] = primitive_entries(patch_block.body)
    return result


def _record(
    *,
    key: str,
    value: Any,
    source: str,
    reference: ReferenceCaseCandidate,
    file: str,
    confidence: float = 1.0,
) -> AssumptionRecord:
    return AssumptionRecord(
        key=key,
        value=value,
        source=source,  # type: ignore[arg-type]
        confidence=confidence,
        requires_confirmation=False,
        evidence={
            "file": file,
            "reference_case_id": reference.case_id,
            "reference_case_path": reference.case_path,
        },
    )
