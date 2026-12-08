from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .common import read_text
from .foam_dict import named_blocks

LOCAL_INCLUDE_RE = re.compile(r'(?m)^\s*#(include|includeEtc)\s+"([^"]+)"')


def local_include_dependencies(
    file_path: Path,
    *,
    case_root: Path | None = None,
    text: str | None = None,
) -> list[dict[str, str]]:
    """Return local OpenFOAM include edges for a case file.

    This covers simple programmatic file coupling such as system/controlDict
    including functions/sampling, or 0/U including include/turbulence. Only
    includes resolving inside the same case root are reported.
    """

    if text is None:
        text = read_text(file_path)
    root = case_root.resolve() if case_root is not None else _infer_case_root(file_path)
    edges: list[dict[str, str]] = []
    for match in LOCAL_INCLUDE_RE.finditer(text):
        directive = match.group(1).strip()
        include_name = match.group(2).strip()
        if _is_external_include_etc(directive, include_name):
            edges.append(
                {
                    "directive": directive,
                    "include": include_name,
                    "source_relative_path": _case_relative_path(file_path, root),
                    "resolved_relative_path": include_name,
                    "status": "external_etc",
                }
            )
            continue
        include_path = _resolve_local_include(file_path, include_name, root, directive=directive)
        if include_path is None:
            continue
        edges.append(
            {
                "directive": directive,
                "include": include_name,
                "source_relative_path": _case_relative_path(file_path, root),
                "resolved_relative_path": _case_relative_path(include_path, root),
                "status": "found" if include_path.is_file() else "missing",
            }
        )
    return edges


def case_local_include_graph(case_root: Path) -> dict[str, Any]:
    """Return local #include dependencies across editable case files."""

    root = case_root.resolve()
    graph: dict[str, Any] = {"files": {}, "include_files": [], "missing_includes": []}
    if not root.is_dir():
        return graph
    found: set[str] = set()
    missing: set[str] = set()
    for path in _iter_include_scan_files(root):
        deps = local_include_dependencies(path, case_root=root)
        if not deps:
            continue
        graph["files"][_case_relative_path(path, root)] = deps
        for dep in deps:
            if dep["status"] == "found":
                found.add(dep["resolved_relative_path"])
            elif dep["status"] == "missing":
                missing.add(dep["resolved_relative_path"])
    graph["include_files"] = sorted(found)
    graph["missing_includes"] = sorted(missing)
    return graph


def expand_local_includes(
    file_path: Path,
    text: str,
    *,
    case_root: Path | None = None,
    _seen: set[Path] | None = None,
) -> str:
    """Expand simple local #include directives for read-only analysis."""

    root = case_root.resolve() if case_root is not None else _infer_case_root(file_path)
    seen = set(_seen or set())
    current = file_path.resolve()
    seen.add(current)

    def replace(match: re.Match[str]) -> str:
        directive = match.group(1).strip()
        include_name = match.group(2).strip()
        include_path = _resolve_local_include(file_path, include_name, root, directive=directive)
        if include_path is None:
            return match.group(0)
        include_path = include_path.resolve()
        if include_path in seen or not include_path.is_file():
            return match.group(0)
        return expand_local_includes(include_path, read_text(include_path), case_root=root, _seen=seen)

    return LOCAL_INCLUDE_RE.sub(replace, text)


def field_local_include_dependencies(field_path: Path, text: str | None = None) -> list[dict[str, str]]:
    """Return field-local include edges for a 0/<field> file."""

    return local_include_dependencies(field_path, text=text)


def field_local_include_graph(zero_dir: Path) -> dict[str, Any]:
    graph: dict[str, Any] = {"fields": {}, "include_files": []}
    if not zero_dir.is_dir():
        return graph
    include_dir = zero_dir / "include"
    if include_dir.is_dir():
        graph["include_files"] = [
            (path.relative_to(zero_dir.parent)).as_posix()
            for path in sorted(include_dir.iterdir())
            if path.is_file()
        ]
    for field_path in sorted(path for path in zero_dir.iterdir() if path.is_file()):
        deps = field_local_include_dependencies(field_path)
        if deps:
            graph["fields"][field_path.name] = deps
    return graph


def expand_field_local_includes(field_path: Path, text: str, *, _seen: set[Path] | None = None) -> str:
    """Expand simple OpenFOAM field-local includes for analysis."""

    return expand_local_includes(field_path, text, _seen=_seen)


def field_local_include_patch_sources(field_path: Path, text: str) -> dict[str, list[str]]:
    sources: dict[str, list[str]] = {}
    for match in LOCAL_INCLUDE_RE.finditer(text):
        include_name = match.group(2).strip()
        include_path = _resolve_field_local_include(field_path, include_name)
        if include_path is None or not include_path.is_file():
            continue
        for block in named_blocks(read_text(include_path)):
            if block.name in {"FoamFile", "boundaryField"}:
                continue
            sources.setdefault(block.name, []).append(include_path.relative_to(field_path.parent).as_posix())
    return sources


def _resolve_field_local_include(field_path: Path, include_name: str) -> Path | None:
    return _resolve_local_include(field_path, include_name, _infer_case_root(field_path))


def _resolve_local_include(
    file_path: Path,
    include_name: str,
    case_root: Path | None,
    *,
    directive: str = "include",
) -> Path | None:
    if case_root is not None and str(include_name).replace("\\", "/").startswith("<case>/"):
        include_path = (case_root / str(include_name).replace("\\", "/")[len("<case>/") :]).resolve()
        include_ref = include_path
    else:
        include_ref = Path(include_name)
    if isinstance(include_ref, Path) and include_ref.is_absolute():
        include_path = include_ref.resolve()
    elif directive == "includeEtc" and str(include_name).startswith("./") and case_root is not None:
        include_path = (case_root / str(include_name)[2:]).resolve()
    else:
        include_path = (file_path.parent / include_ref).resolve()
    try:
        if case_root is not None:
            root = case_root.resolve()
            if include_path != root and root not in include_path.parents:
                return None
        elif file_path.parent.resolve() not in include_path.parents:
            return None
    except OSError:
        return None
    return include_path


def _is_external_include_etc(directive: str, include_name: str) -> bool:
    if directive != "includeEtc":
        return False
    include_ref = Path(include_name)
    if include_ref.is_absolute():
        return False
    return not str(include_name).startswith("./")


def _iter_include_scan_files(case_root: Path) -> list[Path]:
    files: list[Path] = []
    for dirname in ("0", "0.orig", "system", "constant"):
        base = case_root / dirname
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(case_root).as_posix()
            if rel.startswith(("constant/polyMesh/", "constant/faMesh/", "constant/finite-area/faMesh/")):
                continue
            if path.suffix.lower() in {".gz", ".png", ".jpg", ".jpeg", ".stl", ".obj", ".vtk", ".vtp"}:
                continue
            files.append(path)
    return files


def _infer_case_root(path: Path) -> Path | None:
    resolved = path.resolve()
    for parent in [resolved.parent, *resolved.parents]:
        if parent.name in {"0", "0.orig", "system", "constant"}:
            return parent.parent
    return None


def _case_relative_path(path: Path, case_root: Path | None = None) -> str:
    if case_root is not None:
        try:
            return path.resolve().relative_to(case_root.resolve()).as_posix()
        except ValueError:
            pass
    try:
        for parent in [path.parent, *path.parents]:
            if parent.name in {"0", "0.orig", "system", "constant"}:
                return path.relative_to(parent.parent).as_posix()
    except ValueError:
        pass
    return path.as_posix()
