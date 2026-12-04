from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


from evocfd.paths import asset_path

DEFAULT_TMR_CATALOG_PATH = asset_path("data", "tmr", "tmr_catalog.yaml")


class TMRCase(BaseModel):
    case_id: str
    title: str
    tmr_kind: str
    tmr_pages: dict[str, str] = Field(default_factory=dict)
    setup_requirement: str
    physics_tags: list[str] = Field(default_factory=list)
    solver_expectation: dict[str, Any] = Field(default_factory=dict)
    mesh_input: dict[str, Any] = Field(default_factory=dict)
    boundary_role_expectations: dict[str, list[str]] = Field(default_factory=dict)
    target_quantities: list[str] = Field(default_factory=list)
    ground_truth_case: dict[str, Any] = Field(default_factory=dict)
    discovered_openfoam_files: dict[str, Any] = Field(default_factory=dict)
    benchmark_roles: list[str] = Field(default_factory=list)
    data_status: str = "unknown"


class TMRDataset(BaseModel):
    schema_version: int
    dataset_id: str
    created_at: str
    description: str
    sources: dict[str, Any] = Field(default_factory=dict)
    visibility_policy: dict[str, Any] = Field(default_factory=dict)
    local_layout: dict[str, str] = Field(default_factory=dict)
    benchmark_sets: dict[str, Any] = Field(default_factory=dict)
    cases: list[TMRCase] = Field(default_factory=list)

    def case_by_id(self, case_id: str) -> TMRCase:
        for case in self.cases:
            if case.case_id == case_id:
                return case
        raise KeyError(case_id)

    def cases_for_role(self, role: str) -> list[TMRCase]:
        expected = self.benchmark_sets.get(role, {}).get("cases", [])
        if expected:
            return [self.case_by_id(case_id) for case_id in expected]
        return [case for case in self.cases if role in case.benchmark_roles]

    def setup_items(self, role: str = "setup_pilot") -> list[dict[str, Any]]:
        items = []
        for case in self.cases_for_role(role):
            items.append(
                {
                    "case_id": case.case_id,
                    "title": case.title,
                    "requirement": case.setup_requirement,
                    "mesh_path": case.mesh_input.get("local_path"),
                    "expected_solver": case.solver_expectation.get("preferred_application"),
                    "physics_tags": case.physics_tags,
                    "boundary_role_expectations": case.boundary_role_expectations,
                    "source_pages": case.tmr_pages,
                    "data_status": case.data_status,
                }
            )
        return items


def load_tmr_catalog(path: str | Path = DEFAULT_TMR_CATALOG_PATH) -> TMRDataset:
    payload = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return TMRDataset.model_validate(payload)
