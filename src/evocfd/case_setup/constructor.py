from __future__ import annotations

import shutil
from pathlib import Path
from uuid import uuid4

from evocfd.contracts import (
    CaseArtifact,
    CaseConstructionResult,
    CaseIntent,
    MCPResult,
    ReferenceCaseCandidate,
)
from evocfd.mcp_server import MCPDispatcher

from .reference_inheritance import ReferenceInheritanceEngine


IGNORED_NAMES = {
    "log",
    "logs",
    "postProcessing",
    "processor0",
    "processor1",
    "processor2",
    "processor3",
    "dynamicCode",
}
SCRIPT_NAMES = {"Allrun", "Allclean", "Allrun.pre", "Allrun-parallel", "Alltest", "Allcollect"}


class CaseConstructor:
    """Construct a new working case from a normalized tutorial reference."""

    def __init__(
        self,
        tutorials_root: str | Path,
        *,
        dispatcher: MCPDispatcher | None = None,
    ) -> None:
        self.tutorials_root = Path(tutorials_root).resolve()
        self.dispatcher = dispatcher

    def construct_from_reference(
        self,
        intent: CaseIntent,
        reference: ReferenceCaseCandidate,
        output_root: str | Path,
        *,
        case_name: str | None = None,
        trace_id: str | None = None,
        copy_reference_files: bool = True,
    ) -> CaseConstructionResult:
        source = (self.tutorials_root / reference.case_path).resolve()
        if not source.is_dir():
            raise FileNotFoundError(f"reference case does not exist: {source}")
        if self.tutorials_root not in source.parents and source != self.tutorials_root:
            raise ValueError(f"reference case escapes tutorials root: {source}")

        target = (Path(output_root).resolve() / _safe_dir_name(case_name or intent.case_id)).resolve()
        if target.exists():
            raise FileExistsError(f"target case already exists: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.mkdir()

        copied_paths: list[str] = []
        normalized_aliases: list[dict[str, str]] = []
        diagnostics: list[dict[str, str]] = []

        if copy_reference_files:
            copied_paths.extend(_copy_common_case_dirs(source, target))
            copied_paths.extend(_copy_initial_fields(source, target, reference, normalized_aliases, intent=intent))
            copied_paths.extend(_copy_scripts(source, target))
            copied_paths.extend(_merge_common_fragment(source, target))
        else:
            (target / "system").mkdir(parents=True, exist_ok=True)
            (target / "constant").mkdir(parents=True, exist_ok=True)
            (target / "0").mkdir(parents=True, exist_ok=True)
        mesh_override = _copy_external_mesh(intent.mesh_path, target) if intent.mesh_path else []
        copied_paths.extend(mesh_override)
        if not mesh_override and not copy_reference_files:
            reference_mesh = source / "constant" / "polyMesh"
            if reference_mesh.is_dir():
                copied_paths.extend(_copytree_contents(reference_mesh, target / "constant" / "polyMesh", case_root=target))

        mcp_results: list[MCPResult] = []
        if copy_reference_files and intent.solver_hint and (target / "system" / "controlDict").is_file():
            result = self._patch_application(target, intent.solver_hint, trace_id=trace_id)
            mcp_results.append(result)
            if result.status != "success":
                diagnostics.extend(result.diagnostics)

        assumptions = ReferenceInheritanceEngine().collect(
            target if copy_reference_files else source,
            intent=intent,
            reference=reference,
        )
        artifact = CaseArtifact(
            case_id=intent.case_id,
            case_path=target,
            version_id=f"constructed-{uuid4().hex[:12]}",
            provenance={
                "source_reference": reference.model_dump(mode="json"),
                "source_path": str(source),
                "construction": {
                    "copy_reference_files": copy_reference_files,
                    "copied_paths": copied_paths,
                    "normalized_aliases": normalized_aliases,
                    "mesh_override": mesh_override,
                },
                "assumptions": [item.model_dump(mode="json") for item in assumptions],
            },
        )
        return CaseConstructionResult(
            artifact=artifact,
            reference=reference,
            copied_paths=sorted(copied_paths),
            normalized_aliases=normalized_aliases,
            assumptions=assumptions,
            mcp_results=mcp_results,
            diagnostics=diagnostics,
        )

    def _patch_application(
        self,
        case_path: Path,
        solver_hint: str,
        *,
        trace_id: str | None,
    ) -> MCPResult:
        dispatcher = self.dispatcher or MCPDispatcher()
        return dispatcher.dispatch(
            "patch_dictionary_entry",
            {
                "case_path": str(case_path),
                "relative_path": "system/controlDict",
                "key": "application",
                "value": solver_hint,
            },
            trace_id=trace_id,
        )


def _copy_common_case_dirs(source: Path, target: Path) -> list[str]:
    copied: list[str] = []
    for dirname in ("system", "constant"):
        src = source / dirname
        if src.is_dir():
            copied.extend(_copytree_contents(src, target / dirname, case_root=target))
    return copied


def _copy_initial_fields(
    source: Path,
    target: Path,
    reference: ReferenceCaseCandidate,
    normalized_aliases: list[dict[str, str]],
    *,
    intent: CaseIntent,
) -> list[str]:
    copied: list[str] = []
    if intent.mesh_path and not _should_copy_initial_fields_with_external_mesh(intent, reference):
        (target / "0").mkdir(parents=True, exist_ok=True)
        return copied
    field_dirs = sorted({Path(item).parts[0] for item in reference.initial_field_files})
    if not field_dirs:
        field_dirs = [item.name for item in source.iterdir() if item.is_dir() and _is_initial_dir(item.name)]
    if not field_dirs:
        return copied

    selected = "0" if "0" in field_dirs else field_dirs[0]
    src = source / selected
    if not src.is_dir():
        return copied
    dst = target / "0"
    copied.extend(_copytree_contents(src, dst, case_root=target))
    if selected != "0":
        normalized_aliases.append(
            {"source": selected, "target": "0", "kind": "initial_fields_template"}
        )
    return copied


def _copy_scripts(source: Path, target: Path) -> list[str]:
    copied: list[str] = []
    for script in SCRIPT_NAMES:
        src = source / script
        if src.is_file():
            shutil.copy2(src, target / script)
            copied.append(script)
    return copied


def _merge_common_fragment(source: Path, target: Path) -> list[str]:
    common = source / "common"
    if not common.is_dir():
        return []
    return _copytree_contents(common, target, case_root=target, overwrite=False)


def _copy_external_mesh(mesh_path: Path | str | None, target: Path) -> list[str]:
    if mesh_path is None:
        return []
    source = Path(mesh_path).expanduser().resolve()
    if _mesh_boundary_exists(source / "constant" / "polyMesh"):
        source = source / "constant" / "polyMesh"
    elif _mesh_boundary_exists(source / "polyMesh"):
        source = source / "polyMesh"
    elif not _mesh_boundary_exists(source):
        raise FileNotFoundError(f"mesh_path does not contain a polyMesh boundary file: {source}")

    target_mesh = target / "constant" / "polyMesh"
    if target_mesh.exists():
        shutil.rmtree(target_mesh)
    return _copytree_contents(source, target_mesh, case_root=target)


def _mesh_boundary_exists(poly_mesh: Path) -> bool:
    return (poly_mesh / "boundary").is_file() or (poly_mesh / "boundary.gz").is_file()


def _copytree_contents(
    source: Path,
    target: Path,
    *,
    case_root: Path,
    overwrite: bool = True,
) -> list[str]:
    copied: list[str] = []
    target.mkdir(parents=True, exist_ok=True)
    for item in sorted(source.iterdir()):
        if item.name in IGNORED_NAMES or item.name.startswith("processor"):
            continue
        dst = target / item.name
        if item.is_dir():
            copied.extend(_copytree_contents(item, dst, case_root=case_root, overwrite=overwrite))
        elif item.is_file():
            if dst.exists() and not overwrite:
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dst)
            copied.append(dst.relative_to(case_root).as_posix())
    return copied


def _is_initial_dir(name: str) -> bool:
    return name == "0" or name.startswith("0.")


def _should_copy_initial_fields_with_external_mesh(
    intent: CaseIntent,
    reference: ReferenceCaseCandidate,
) -> bool:
    if not intent.mesh_path:
        return True
    return False


def _safe_dir_name(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in value.strip())
    return cleaned[:80] or "case"
