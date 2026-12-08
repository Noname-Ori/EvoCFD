from __future__ import annotations

import gzip
from pathlib import Path
import re


class ToolError(ValueError):
    """Raised when an MCP tool request is invalid before execution."""


def resolve_case_path(case_path: str | Path) -> Path:
    path = Path(case_path).expanduser().resolve()
    if not path.exists():
        raise ToolError(f"case path does not exist: {path}")
    if not path.is_dir():
        raise ToolError(f"case path is not a directory: {path}")
    return path


def resolve_relative_case_file(
    case_path: str | Path,
    relative_path: str | Path,
    *,
    must_exist: bool = True,
) -> Path:
    case_root = resolve_case_path(case_path)
    rel = Path(relative_path)
    if rel.is_absolute():
        raise ToolError(f"relative path expected, got absolute path: {relative_path}")
    if any(part == ".." for part in rel.parts):
        raise ToolError(f"path traversal is not allowed: {relative_path}")
    target = (case_root / rel).resolve()
    if case_root not in target.parents and target != case_root:
        raise ToolError(f"target escapes case root: {target}")
    if must_exist and not target.exists():
        raise ToolError(f"case file does not exist: {rel.as_posix()}")
    return target


def find_mesh_boundary_file(root: Path) -> Path | None:
    candidates = [
        root / "constant" / "polyMesh" / "boundary",
        root / "constant" / "polyMesh" / "boundary.gz",
        root / "polyMesh" / "boundary",
        root / "polyMesh" / "boundary.gz",
        root / "boundary",
        root / "boundary.gz",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def read_text(path: Path) -> str:
    if path.suffix == ".gz":
        data = gzip.decompress(path.read_bytes())
        for encoding in ("utf-8", "utf-8-sig", "gbk", "latin-1"):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError:
                continue
        return data.decode(errors="replace")
    for encoding in ("utf-8", "utf-8-sig", "gbk", "latin-1"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_text(errors="replace")


def tail_text(text: str, max_lines: int = 80) -> str:
    lines = text.splitlines()
    window = lines[-max(max_lines, max_lines * 8) :]
    compressed = compress_repeated_openfoam_warnings("\n".join(window)).splitlines()
    return "\n".join(compressed[-max_lines:])


def compress_repeated_openfoam_warnings(text: str) -> str:
    return "\n".join(_compress_repeated_openfoam_warning_blocks(text.splitlines()))


def _compress_repeated_openfoam_warning_blocks(lines: list[str]) -> list[str]:
    output: list[str] = []
    warning_counts: dict[str, int] = {}
    warning_positions: dict[str, int] = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        if _is_orphaned_wedge_warning_fragment(line):
            index += 1
            continue
        if line.strip() == "--> FOAM Warning :":
            block_end = min(index + 10, len(lines))
            block = lines[index:block_end]
            message = _wedge_warning_message(block)
            if message:
                warning_counts[message] = warning_counts.get(message, 0) + 1
                if message not in warning_positions:
                    warning_positions[message] = len(output)
                    output.append(message)
                index = _warning_block_end(lines, index)
                continue
        output.append(line)
        index += 1
    for message, position in warning_positions.items():
        count = warning_counts[message]
        output[position] = f"[compressed OpenFOAM warning repeated {count} time{'s' if count != 1 else ''}: {message}]"
    return output


def _is_orphaned_wedge_warning_fragment(line: str) -> bool:
    return "Either correct the patch or split it into planar parts" in line or (
        "At local face at" in line and "average normal" in line
    )


def _wedge_warning_message(block: list[str]) -> str | None:
    text = "\n".join(block)
    match = re.search(r"Wedge patch '[^']+' is not planar\.", text)
    return match.group(0) if match else None


def _warning_block_end(lines: list[str], start: int) -> int:
    index = start + 1
    while index < len(lines):
        if index > start + 1 and lines[index].strip() == "--> FOAM Warning :":
            return index
        if "Either correct the patch or split it into planar parts" in lines[index]:
            return index + 1
        index += 1
    return index
