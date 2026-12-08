from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from typing import Literal

from evocfd.mcp_server.tools.common import read_text
from evocfd.mcp_server.tools.foam_dict import (
    find_named_block,
    parse_boundary_field,
    parse_boundary_file,
    replace_named_block_body,
)


InjectedErrorType = Literal[
    "missing_include_file",
    "missing_fvsolution_solver",
    "missing_fvschemes_block",
    "missing_field_file",
    "boundary_missing_patch",
    "dictionary_text_encoding",
    "dictionary_nested_block",
    "dictionary_path_block",
]


@dataclass(frozen=True)
class InjectedRepairCase:
    case_id: str
    source_case: Path
    working_case: Path
    error_type: InjectedErrorType
    injected_files: list[str]
    notes: list[str]
    metadata: dict[str, Any] | None = None


def create_injected_repair_case(
    source_case: str | Path,
    output_root: str | Path,
    *,
    case_id: str,
    error_type: InjectedErrorType,
) -> InjectedRepairCase:
    source = Path(source_case).resolve()
    target = Path(output_root).resolve() / case_id
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target, ignore=_ignore_generated_openfoam_artifacts)
    _normalize_initial_time_directory(target)
    if error_type == "missing_include_file":
        return _inject_missing_include(source, target, case_id)
    if error_type == "missing_fvsolution_solver":
        return _inject_missing_fvsolution_solver(source, target, case_id)
    if error_type == "missing_fvschemes_block":
        return _inject_missing_fvschemes_block(source, target, case_id)
    if error_type == "missing_field_file":
        return _inject_missing_field_file(source, target, case_id)
    if error_type == "boundary_missing_patch":
        return _inject_boundary_missing_patch(source, target, case_id)
    if error_type == "dictionary_text_encoding":
        return _inject_dictionary_text_encoding(source, target, case_id)
    if error_type == "dictionary_nested_block":
        return _inject_dictionary_nested_block(source, target, case_id)
    if error_type == "dictionary_path_block":
        return _inject_dictionary_path_block(source, target, case_id)
    raise ValueError(f"unsupported injected error type: {error_type}")


def _inject_missing_include(source: Path, target: Path, case_id: str) -> InjectedRepairCase:
    control = target / "system" / "controlDict"
    text = read_text(control)
    if "functions" not in text:
        text = text.rstrip() + "\nfunctions\n{\n    #include \"missingInjectedFunction\"\n}\n"
    else:
        block = find_named_block(text, "functions")
        body = block.body if block else ""
        if "missingInjectedFunction" not in body:
            body = body.rstrip() + "\n    #include \"missingInjectedFunction\""
        text = replace_named_block_body(text, "functions", body)
    missing = target / "system" / "missingInjectedFunction"
    if missing.exists():
        missing.unlink()
    control.write_text(text, encoding="utf-8")
    return InjectedRepairCase(
        case_id=case_id,
        source_case=source,
        working_case=target,
        error_type="missing_include_file",
        injected_files=["system/controlDict"],
        notes=["Inserted a missing local include under system/controlDict/functions."],
    )


def _inject_missing_fvsolution_solver(source: Path, target: Path, case_id: str) -> InjectedRepairCase:
    fv_solution = target / "system" / "fvSolution"
    text = read_text(fv_solution)
    block = find_named_block(text, "solvers")
    if block:
        text = replace_named_block_body(text, "solvers", "")
    else:
        text = text.rstrip() + "\nsolvers\n{\n}\n"
    fv_solution.write_text(text, encoding="utf-8")
    return InjectedRepairCase(
        case_id=case_id,
        source_case=source,
        working_case=target,
        error_type="missing_fvsolution_solver",
        injected_files=["system/fvSolution"],
        notes=["Cleared the fvSolution solvers block to trigger missing solver-entry repair."],
    )


def _inject_missing_fvschemes_block(source: Path, target: Path, case_id: str) -> InjectedRepairCase:
    fv_schemes = target / "system" / "fvSchemes"
    text = read_text(fv_schemes)
    block = find_named_block(text, "divSchemes")
    if block:
        text = text[: block.start] + text[block.end :]
    else:
        text = text.replace("divSchemes", "missingDivSchemes", 1)
    fv_schemes.write_text(text, encoding="utf-8")
    return InjectedRepairCase(
        case_id=case_id,
        source_case=source,
        working_case=target,
        error_type="missing_fvschemes_block",
        injected_files=["system/fvSchemes"],
        notes=["Removed the divSchemes block to trigger missing fvSchemes repair."],
    )


def _inject_missing_field_file(source: Path, target: Path, case_id: str) -> InjectedRepairCase:
    zero_dir = target / "0"
    candidates = [zero_dir / name for name in ("U", "p", "k", "epsilon") if (zero_dir / name).is_file()]
    if not candidates:
        candidates = sorted(path for path in zero_dir.iterdir() if path.is_file()) if zero_dir.is_dir() else []
    if not candidates:
        raise FileNotFoundError(f"no initial field file found in {zero_dir}")
    removed = candidates[0]
    source_file = _source_field_file(source, removed.relative_to(target))
    removed.unlink()
    return InjectedRepairCase(
        case_id=case_id,
        source_case=source,
        working_case=target,
        error_type="missing_field_file",
        injected_files=[str(removed.relative_to(target)).replace("\\", "/")],
        notes=[f"Removed initial field file {removed.name}."],
        metadata={
            "removed_file": removed.relative_to(target).as_posix(),
            "field_name": removed.name,
            "source_case_path": str(source),
            "source_file": str(source_file),
        },
    )


def _inject_boundary_missing_patch(source: Path, target: Path, case_id: str) -> InjectedRepairCase:
    boundary_path = target / "constant" / "polyMesh" / "boundary"
    mesh_patches = [str(item["name"]) for item in parse_boundary_file(read_text(boundary_path))]
    for field_path in sorted((target / "0").iterdir()) if (target / "0").is_dir() else []:
        if not field_path.is_file():
            continue
        text = read_text(field_path)
        boundary = parse_boundary_field(text)
        removable = [patch for patch in mesh_patches if patch in boundary]
        if not removable:
            continue
        patch = removable[-1]
        updated = _remove_boundary_field_patch(text, patch)
        if updated != text:
            field_path.write_text(updated, encoding="utf-8")
            return InjectedRepairCase(
                case_id=case_id,
                source_case=source,
                working_case=target,
                error_type="boundary_missing_patch",
                injected_files=[field_path.relative_to(target).as_posix()],
                notes=[f"Removed boundaryField patch {patch} from {field_path.relative_to(target).as_posix()}."],
            )
    raise FileNotFoundError(f"no removable boundaryField patch found in {target / '0'}")


def _inject_dictionary_text_encoding(source: Path, target: Path, case_id: str) -> InjectedRepairCase:
    fv_solution = target / "system" / "fvSolution"
    text = read_text(fv_solution)
    mojibake = chr(0x807D)
    if "solver" in text:
        text = text.replace("solver", f"solver{mojibake}{mojibake}", 1)
    else:
        text = text.rstrip() + f"\n// injected{mojibake}encoding\n"
    fv_solution.write_text(text, encoding="utf-8")
    return InjectedRepairCase(
        case_id=case_id,
        source_case=source,
        working_case=target,
        error_type="dictionary_text_encoding",
        injected_files=["system/fvSolution"],
        notes=["Inserted mojibake spacing into system/fvSolution."],
    )


def _inject_dictionary_nested_block(source: Path, target: Path, case_id: str) -> InjectedRepairCase:
    fv_solution = target / "system" / "fvSolution"
    text = read_text(fv_solution)
    solvers = find_named_block(text, "solvers")
    body = solvers.body if solvers else ""
    nested_body = f"solvers\n{{\n{body.rstrip()}\n}}"
    replacement = f"solvers\n{{\n{nested_body.rstrip()}\n}}"
    if solvers:
        text = text[: solvers.start] + replacement + text[solvers.end :]
    else:
        text = text.rstrip() + "\n" + replacement + "\n"
    fv_solution.write_text(text, encoding="utf-8")
    return InjectedRepairCase(
        case_id=case_id,
        source_case=source,
        working_case=target,
        error_type="dictionary_nested_block",
        injected_files=["system/fvSolution"],
        notes=["Wrapped system/fvSolution/solvers inside a redundant nested solvers block."],
    )


def _inject_dictionary_path_block(source: Path, target: Path, case_id: str) -> InjectedRepairCase:
    fv_solution = target / "system" / "fvSolution"
    text = read_text(fv_solution).rstrip()
    text += "\nsolvers/pcorrFinal\n{\n    solver PCG;\n    relTol 0;\n}\n"
    fv_solution.write_text(text, encoding="utf-8")
    return InjectedRepairCase(
        case_id=case_id,
        source_case=source,
        working_case=target,
        error_type="dictionary_path_block",
        injected_files=["system/fvSolution"],
        notes=["Inserted a slash-delimited dictionary block name into system/fvSolution."],
    )


def _remove_boundary_field_patch(text: str, patch_name: str) -> str:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return text
    patch = find_named_block(boundary.body, patch_name)
    if not patch:
        return text
    new_body = boundary.body[: patch.start] + boundary.body[patch.end :]
    return text[: boundary.start] + "boundaryField\n{" + new_body.rstrip() + "\n}" + text[boundary.end :]


def _normalize_initial_time_directory(case_path: Path) -> None:
    zero_dir = case_path / "0"
    if zero_dir.is_dir() and any(path.is_file() for path in zero_dir.iterdir()):
        return
    source_dir = _initial_field_source_dir(case_path)
    if source_dir is None:
        return
    if zero_dir.exists() and not zero_dir.is_dir():
        return
    zero_dir.mkdir(parents=True, exist_ok=True)
    for item in source_dir.iterdir():
        target = zero_dir / item.name
        if target.exists():
            continue
        if item.is_dir():
            shutil.copytree(item, target)
        elif item.is_file():
            shutil.copy2(item, target)


def _initial_field_source_dir(case_path: Path) -> Path | None:
    for name in ("0.orig", "0.org", "0.original", "0.bak"):
        directory = case_path / name
        if directory.is_dir() and any(path.is_file() for path in directory.iterdir()):
            return directory
    return None


def _ignore_generated_openfoam_artifacts(directory: str, names: list[str]) -> set[str]:
    """Skip generated OpenFOAM build/cache outputs when cloning benchmark cases."""

    current = Path(directory)
    current_parts = {part.lower() for part in current.parts}
    ignored: set[str] = set()
    ignored.update(name for name in names if name == "dynamicCode")
    if "dynamiccode" in current_parts:
        ignored.update(name for name in names if name in {"platforms", "Make", "lnInclude"} or name.startswith("linux"))
        ignored.update(name for name in names if name.endswith((".so", ".o", ".dep", ".lnk")))
    ignored.update(name for name in names if name in {"processor0", "processor1", "processor2", "processor3"})
    return ignored


def _source_field_file(source_case: Path, target_relative_path: Path) -> Path:
    direct = source_case / target_relative_path
    if direct.is_file():
        return direct
    if len(target_relative_path.parts) >= 2 and target_relative_path.parts[0] == "0":
        for name in ("0.orig", "0.org", "0.original", "0.bak"):
            candidate = source_case / name / Path(*target_relative_path.parts[1:])
            if candidate.is_file():
                return candidate
    return direct
