from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evocfd.mcp_server.tools.common import read_text
from evocfd.mcp_server.tools.foam_dict import parse_boundary_file, primitive_entry


STANDARD_CASE_FILES = {
    "controlDict": "system/controlDict",
    "fvSchemes": "system/fvSchemes",
    "fvSolution": "system/fvSolution",
    "decomposeParDict": "system/decomposeParDict",
    "blockMeshDict": "system/blockMeshDict",
    "transportProperties": "constant/transportProperties",
    "turbulenceProperties": "constant/turbulenceProperties",
    "thermophysicalProperties": "constant/thermophysicalProperties",
    "phaseProperties": "constant/phaseProperties",
    "dynamicMeshDict": "constant/dynamicMeshDict",
    "waveProperties": "constant/waveProperties",
    "g": "constant/g",
    "fvOptions": "constant/fvOptions",
}

DIRECTORY_ALIASES = {
    "0.orig": "0",
    "0.org": "0",
    "0.original": "0",
    "0.initial": "0",
    "common": "shared",
}

SCRIPT_NAMES = {
    "Allrun",
    "Allclean",
    "Allrun.pre",
    "Allrun-parallel",
    "Alltest",
    "Allcollect",
}


@dataclass
class TutorialCaseRecord:
    case_id: str
    case_path: str
    category: str | None
    solver_family: str | None
    case_name: str
    application: str | None
    usefulness: str
    normalized_paths: dict[str, str] = field(default_factory=dict)
    alias_mappings: list[dict[str, str]] = field(default_factory=list)
    missing_core_files: list[str] = field(default_factory=list)
    initial_field_dirs: list[str] = field(default_factory=list)
    initial_field_files: list[str] = field(default_factory=list)
    mesh_status: str = "missing"
    mesh_patch_count: int = 0
    region_names: list[str] = field(default_factory=list)
    finite_area: bool = False
    scripts: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "case_path": self.case_path,
            "category": self.category,
            "solver_family": self.solver_family,
            "case_name": self.case_name,
            "application": self.application,
            "usefulness": self.usefulness,
            "normalized_paths": self.normalized_paths,
            "alias_mappings": self.alias_mappings,
            "missing_core_files": self.missing_core_files,
            "initial_field_dirs": self.initial_field_dirs,
            "initial_field_files": self.initial_field_files,
            "mesh_status": self.mesh_status,
            "mesh_patch_count": self.mesh_patch_count,
            "region_names": self.region_names,
            "finite_area": self.finite_area,
            "scripts": self.scripts,
            "tags": self.tags,
            "notes": self.notes,
        }


def scan_tutorials(tutorials_root: str | Path) -> dict[str, Any]:
    root = Path(tutorials_root).resolve()
    control_dicts = sorted(root.rglob("system/controlDict"))
    records = [_record_from_control_dict(root, path) for path in control_dicts]
    summary = _build_summary(records)
    return {
        "tutorials_root": str(root),
        "case_count": len(records),
        "alias_policy": _alias_policy(),
        "summary": summary,
        "cases": [record.to_dict() for record in records],
    }


def write_tutorial_inventory(tutorials_root: str | Path, output_path: str | Path) -> dict[str, Any]:
    inventory = scan_tutorials(tutorials_root)
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(inventory, indent=2, ensure_ascii=False), encoding="utf-8")
    return inventory


def _record_from_control_dict(root: Path, control_dict: Path) -> TutorialCaseRecord:
    case_path = control_dict.parent.parent
    rel_case = case_path.relative_to(root).as_posix()
    parts = rel_case.split("/")
    category = parts[0] if parts else None
    solver_family = parts[1] if len(parts) > 1 else None
    case_name = parts[-1] if parts else case_path.name
    application = primitive_entry(read_text(control_dict), "application")
    normalized_paths: dict[str, str] = {"controlDict": control_dict.relative_to(case_path).as_posix()}
    alias_mappings: list[dict[str, str]] = []
    notes: list[str] = []
    tags: list[str] = []

    for label, rel_path in STANDARD_CASE_FILES.items():
        path = case_path / rel_path
        if path.is_file():
            normalized_paths[label] = rel_path

    missing_core = [
        label
        for label in ("controlDict", "fvSchemes", "fvSolution")
        if label not in normalized_paths
    ]

    initial_dirs = _initial_field_dirs(case_path)
    initial_files: list[str] = []
    for initial_dir in initial_dirs:
        normalized = DIRECTORY_ALIASES.get(initial_dir, initial_dir)
        if normalized != initial_dir:
            alias_mappings.append(
                {
                    "source": initial_dir,
                    "target": normalized,
                    "kind": "initial_fields_template",
                }
            )
        for field in sorted((case_path / initial_dir).iterdir()):
            if field.is_file():
                initial_files.append(f"{initial_dir}/{field.name}")

    mesh_status, mesh_patch_count = _mesh_status(case_path)
    region_names = _region_names(case_path)
    finite_area = (case_path / "system" / "finite-area").is_dir() or any(
        path.name.startswith("fa") for path in (case_path / "system").glob("**/*") if path.is_file()
    )
    scripts = sorted(item.name for item in case_path.iterdir() if item.is_file() and item.name in SCRIPT_NAMES)

    if case_path.name == "common" or (case_path / "common").is_dir():
        alias_mappings.append({"source": "common", "target": "shared", "kind": "shared_case_fragment"})
        tags.append("has_common_shared_fragment")
        notes.append("case contains common/ shared fragments; merge rules are needed before direct use")
    if region_names:
        tags.append("multi_region_or_regioned")
    if finite_area:
        tags.append("finite_area")
    if mesh_status == "generated_by_script":
        tags.append("mesh_generated")
    if "0.orig" in initial_dirs and "0" not in initial_dirs:
        notes.append("0.orig should be treated as initial field template and normalized to 0")

    usefulness = _classify_usefulness(missing_core, initial_dirs, mesh_status, tags)
    return TutorialCaseRecord(
        case_id=rel_case.replace("/", "__"),
        case_path=rel_case,
        category=category,
        solver_family=solver_family,
        case_name=case_name,
        application=application,
        usefulness=usefulness,
        normalized_paths=normalized_paths,
        alias_mappings=alias_mappings,
        missing_core_files=missing_core,
        initial_field_dirs=initial_dirs,
        initial_field_files=initial_files,
        mesh_status=mesh_status,
        mesh_patch_count=mesh_patch_count,
        region_names=region_names,
        finite_area=finite_area,
        scripts=scripts,
        tags=tags,
        notes=notes,
    )


def _initial_field_dirs(case_path: Path) -> list[str]:
    dirs = []
    for item in case_path.iterdir():
        if item.is_dir() and (item.name == "0" or item.name.startswith("0.")):
            dirs.append(item.name)
    return sorted(dirs)


def _mesh_status(case_path: Path) -> tuple[str, int]:
    boundary = case_path / "constant" / "polyMesh" / "boundary"
    if boundary.is_file():
        patches = parse_boundary_file(read_text(boundary))
        return "present", len(patches)
    if (case_path / "system" / "blockMeshDict").is_file() or (case_path / "system" / "snappyHexMeshDict").is_file():
        return "generated_by_script", 0
    return "missing", 0


def _region_names(case_path: Path) -> list[str]:
    regions = []
    constant = case_path / "constant"
    if not constant.is_dir():
        return []
    for item in constant.iterdir():
        if item.is_dir() and (item / "polyMesh").is_dir():
            regions.append(item.name)
    return sorted(regions)


def _classify_usefulness(
    missing_core: list[str],
    initial_dirs: list[str],
    mesh_status: str,
    tags: list[str],
) -> str:
    if not missing_core and initial_dirs == ["0"] and mesh_status == "present" and not tags:
        return "direct_reference_case"
    if not missing_core and initial_dirs and mesh_status in {"present", "generated_by_script"}:
        return "usable_after_normalization"
    if "controlDict" not in missing_core and len(missing_core) <= 2:
        return "partial_reference_fragment"
    return "low_value_fragment"


def _build_summary(records: list[TutorialCaseRecord]) -> dict[str, Any]:
    usefulness = Counter(record.usefulness for record in records)
    categories = Counter(record.category for record in records)
    applications = Counter(record.application or "unknown" for record in records)
    aliases = Counter(mapping["source"] + "->" + mapping["target"] for record in records for mapping in record.alias_mappings)
    tags = Counter(tag for record in records for tag in record.tags)
    missing = Counter(item for record in records for item in record.missing_core_files)
    return {
        "usefulness_counts": dict(usefulness),
        "top_categories": dict(categories.most_common(30)),
        "top_applications": dict(applications.most_common(50)),
        "alias_counts": dict(aliases),
        "tag_counts": dict(tags),
        "missing_core_counts": dict(missing),
    }


def _alias_policy() -> list[dict[str, str]]:
    return [
        {
            "source": "0.orig",
            "target": "0",
            "kind": "initial_fields_template",
            "meaning": "OpenFOAM tutorials commonly keep initial fields in 0.orig and copy them to 0 in Allrun.",
        },
        {
            "source": "0.*",
            "target": "0",
            "kind": "initial_fields_variant",
            "meaning": "Treat as an initial field variant; direct generation must choose one explicit variant.",
        },
        {
            "source": "common",
            "target": "shared",
            "kind": "shared_case_fragment",
            "meaning": "Shared files for multiple sibling cases; merge with a concrete case before use.",
        },
        {
            "source": "system/finite-area",
            "target": "system_finite_area",
            "kind": "subsystem",
            "meaning": "Finite-area dictionaries are coupled with solver/fields and should not be split into single-file skills.",
        },
        {
            "source": "constant/<region>/polyMesh",
            "target": "region_mesh",
            "kind": "multi_region",
            "meaning": "Region-specific mesh; case setup must preserve region name and coupled dictionaries.",
        },
    ]
