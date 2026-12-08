from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class FoamBlock:
    name: str
    body: str
    start: int
    end: int


def strip_foam_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    text = re.sub(r"//.*", "", text)
    return text


def find_named_block(text: str, name: str) -> FoamBlock | None:
    pattern = re.compile(rf"(?m)(^|\s)({re.escape(name)})\s*\{{")
    for match in pattern.finditer(text):
        name_start = match.start(2)
        if _match_is_commented(text, name_start):
            continue
        open_brace = text.find("{", name_start)
        depth = 0
        for index in range(open_brace, len(text)):
            char = text[index]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return FoamBlock(
                        name=name,
                        body=text[open_brace + 1 : index],
                        start=name_start,
                        end=index + 1,
                    )
    return None


def _match_is_commented(text: str, position: int) -> bool:
    line_start = text.rfind("\n", 0, position) + 1
    if text.find("//", line_start, position) != -1:
        return True
    last_block_open = text.rfind("/*", 0, position)
    if last_block_open == -1:
        return False
    last_block_close = text.rfind("*/", 0, position)
    return last_block_close < last_block_open


def primitive_entry(text: str, key: str) -> str | None:
    cleaned = strip_foam_comments(text)
    match = re.search(rf"(?m)^\s*{re.escape(key)}\s+([^;]+);", cleaned)
    if not match:
        return None
    return match.group(1).strip()


def primitive_entries(text: str) -> dict[str, str]:
    cleaned = strip_foam_comments(text)
    masked = _top_level_only(cleaned)
    entries: dict[str, str] = {}
    key_pattern = r'(?:"[^"\n]+"|[A-Za-z_][\w.\-]*|[A-Za-z_][^\s;{}\n]*)'
    for match in re.finditer(rf"(?m)^[ \t]*({key_pattern})[ \t]+([^;{{}}\n][^;{{}}\n]*);", masked):
        entries[_unquote_name(match.group(1))] = match.group(2).strip()
    return entries


def dictionary_macro_graph(text: str) -> dict[str, object]:
    """Return same-effective-file OpenFOAM $macro definitions and uses.

    OpenFOAM dictionaries often define primitive values or reusable blocks in
    the same file and reference them later as $name or ${name}. This function is
    intentionally read-only: it reports what can be resolved without rewriting
    the dictionary.
    """

    cleaned = strip_foam_comments(text)
    definitions: dict[str, dict[str, object]] = {}
    _collect_macro_definitions(cleaned, definitions, scope="<top>")

    references: list[dict[str, object]] = []
    unresolved: list[dict[str, object]] = []
    for match in re.finditer(r"\$(?:\{([A-Za-z_][\w.\-]*)\}|([A-Za-z_][\w.\-]*))", cleaned):
        name = match.group(1) or match.group(2)
        line = cleaned.count("\n", 0, match.start()) + 1
        resolved = name in definitions
        record: dict[str, object] = {
            "name": name,
            "line": line,
            "resolved": resolved,
            "definition_kind": definitions.get(name, {}).get("kind"),
            "definition_scope": definitions.get(name, {}).get("scope"),
            "context": _line_at(cleaned, match.start()).strip()[:240],
        }
        references.append(record)
        if not resolved:
            unresolved.append(record)
    return {
        "definitions": definitions,
        "references": references,
        "unresolved_references": unresolved,
    }


def _collect_macro_definitions(text: str, definitions: dict[str, dict[str, object]], *, scope: str) -> None:
    for name, value in _macro_primitive_entries(text).items():
        _add_macro_definition(
            definitions,
            name,
            {"kind": "entry", "scope": scope, "value_preview": value[:240]},
        )
    for block in named_blocks(text):
        if block.name == "FoamFile":
            continue
        block_scope = block.name if scope == "<top>" else f"{scope}/{block.name}"
        _add_macro_definition(
            definitions,
            block.name,
            {"kind": "block", "scope": scope, "value_preview": block.body.strip()[:240]},
        )
        _collect_macro_definitions(block.body, definitions, scope=block_scope)


def _add_macro_definition(
    definitions: dict[str, dict[str, object]],
    name: str,
    candidate: dict[str, object],
) -> None:
    if name in definitions and definitions[name].get("value_preview") != candidate.get("value_preview"):
        definitions[name]["ambiguous"] = True
        additional = definitions[name].setdefault("additional_scopes", [])
        if isinstance(additional, list):
            additional.append(candidate.get("scope"))
        return
    definitions.setdefault(name, candidate)


def _macro_primitive_entries(text: str) -> dict[str, str]:
    entries = primitive_entries(text)
    cleaned = strip_foam_comments(text)
    masked = _top_level_only(cleaned)
    key_pattern = r'(?:"[^"\n]+"|[A-Za-z_][\w.\-]*|[A-Za-z_][^\s;{}\n]*)'
    for match in re.finditer(rf"(?m)^[ \t]*({key_pattern})[ \t]+([^;\n]+);", masked):
        entries.setdefault(_unquote_name(match.group(1)), match.group(2).strip())
    for match in re.finditer(rf"(?m)^[ \t]*({key_pattern})[ \t]+(#[A-Za-z_][\w]*\{{[^;\n]*\}});", cleaned):
        entries.setdefault(_unquote_name(match.group(1)), match.group(2).strip())
    return entries


def named_blocks(text: str) -> list[FoamBlock]:
    cleaned = strip_foam_comments(text)
    blocks: list[FoamBlock] = []
    index = 0
    while index < len(cleaned):
        match = re.search(r'(?m)(^|\s)("[^"]+"|[A-Za-z_][\w.\-]*)\s*\{', cleaned[index:])
        if not match:
            break
        name = match.group(2)
        start = index + match.start(2)
        block = find_named_block(cleaned[start:], name)
        if block:
            blocks.append(
                FoamBlock(
                    name=_unquote_name(name),
                    body=block.body,
                    start=start + block.start,
                    end=start + block.end,
                )
            )
            index = start + block.end
        else:
            index = start + len(name)
    return blocks


def parse_boundary_file(text: str) -> list[dict[str, str | int | None]]:
    cleaned = strip_foam_comments(text)
    entries: list[dict[str, str | int | None]] = []
    for match in re.finditer(r"(?m)^\s*([A-Za-z_][\w.\-]*)\s*\{", cleaned):
        name = match.group(1)
        if name in {"FoamFile", "boundaryField"}:
            continue
        block = find_named_block(cleaned[match.start() :], name)
        if not block:
            continue
        body = block.body
        patch_type = primitive_entry(body, "type")
        n_faces = primitive_entry(body, "nFaces")
        start_face = primitive_entry(body, "startFace")
        entry: dict[str, str | int | None] = {
            "name": name,
            "type": patch_type,
            "nFaces": int(n_faces) if n_faces and n_faces.isdigit() else None,
            "startFace": int(start_face) if start_face and start_face.isdigit() else None,
        }
        for key in ("neighbourPatch", "nonOverlapPatch", "transform", "inGroups"):
            value = primitive_entry(body, key)
            if value is not None:
                entry[key] = value
        entries.append(entry)
    return entries


def parse_boundary_field(text: str) -> dict[str, dict[str, str | None]]:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return {}
    result: dict[str, dict[str, str | None]] = {}
    body = strip_foam_comments(boundary.body)
    for block in _top_level_named_blocks(body):
        patch_name = block.name
        result[patch_name] = {"type": primitive_entry(block.body, "type")}
    return result


def replace_or_add_primitive_entry(text: str, key: str, value: str) -> str:
    value = _primitive_value(value)
    pattern = re.compile(rf"(?m)^([ \t]*){re.escape(key)}[ \t]+[^;{{}}\n]+;")
    match = pattern.search(text)
    if match:
        indent = match.group(1)
        return text[: match.start()] + f"{indent}{key} {value};" + text[match.end() :]
    block = find_named_block(text, key)
    if block:
        line_start = text.rfind("\n", 0, block.start) + 1
        indent_match = re.match(r"[ \t]*", text[line_start:block.start])
        indent = indent_match.group(0) if indent_match else ""
        return text[: block.start] + f"{indent}{key} {value};" + text[block.end :]
    insert = f"{key} {value};\n"
    return text.rstrip() + "\n" + insert


def replace_or_add_dictionary_entry(text: str, key: str, value: str) -> str:
    value = normalize_openfoam_text(value)
    if "/" not in key:
        return replace_or_add_primitive_entry(text, key, value)
    parts = [part.strip() for part in key.split("/") if part.strip()]
    if not parts:
        return text
    if _looks_like_block_value(value):
        return replace_nested_named_block_body(text, key, _strip_outer_braces(value))
    parent_name = parts[0]
    parent = find_named_block(text, parent_name)
    parent_body = _replace_entry_path_in_body(parent.body if parent else "", parts[1:], value)
    replacement = f"{parent_name}\n{{\n{parent_body.rstrip()}\n}}"
    if parent:
        return text[: parent.start] + replacement + text[parent.end :]
    return text.rstrip() + "\n" + replacement + "\n"


def replace_named_block_body(text: str, name: str, body: str) -> str:
    body = normalize_openfoam_text(body)
    if "/" in name:
        return replace_nested_named_block_body(text, name, body)
    body = strip_redundant_named_block_body(name, body)
    if name == "solvers":
        body = normalize_fvsolution_solver_block_body(body)
    block = find_named_block(text, name)
    replacement = f"{name}\n{{\n{body.rstrip()}\n}}"
    if block:
        return text[: block.start] + replacement + text[block.end :]
    return text.rstrip() + "\n" + replacement + "\n"


def replace_nested_named_block_body(text: str, block_path: str, body: str) -> str:
    parts = [part.strip() for part in block_path.split("/") if part.strip()]
    if not parts:
        return text
    if len(parts) == 1:
        return replace_named_block_body(text, parts[0], body)
    parent_name = parts[0]
    parent = find_named_block(text, parent_name)
    if parent:
        parent_body = _replace_block_path_in_body(parent.body, parts[1:], body)
    else:
        parent_body = _nested_block_text(parts[1:], body)
    replacement = f"{parent_name}\n{{\n{parent_body.rstrip()}\n}}"
    if parent:
        return text[: parent.start] + replacement + text[parent.end :]
    return text.rstrip() + "\n" + replacement + "\n"


def remove_named_block(text: str, block_path: str) -> str:
    parts = [part.strip() for part in block_path.split("/") if part.strip()]
    if not parts:
        return text
    if len(parts) == 1:
        block = find_named_block(text, parts[0])
        if not block:
            return text
        return text[: block.start] + text[block.end :]
    parent = find_named_block(text, parts[0])
    if not parent:
        return text
    new_body = remove_named_block(parent.body, "/".join(parts[1:]))
    return text[: parent.start] + f"{parts[0]}\n{{{new_body}}}" + text[parent.end :]


def strip_redundant_named_block_body(name: str, body: str) -> str:
    """Accept either a block body or a full named block and return only the body."""

    candidate = str(body).strip()
    block = find_named_block(candidate, name)
    if not block:
        if _looks_like_block_value(candidate):
            return _strip_outer_braces(candidate)
        return body
    before = candidate[: block.start].strip()
    after = candidate[block.end :].strip()
    if before or after:
        return body
    return block.body.strip()


def normalize_fvsolution_solver_block_body(body: str) -> str:
    """Quote regex-like solver keys so OpenFOAM parses them as dictionary names."""

    normalized = normalize_openfoam_text(body)
    key_pattern = r'([A-Za-z_][\w.\-]*(?:\|[A-Za-z_][\w.\-]*)+|\([^){};\n]+\)[A-Za-z_][\w.\-]*|\([^){};\n]+\))'
    inline_pattern = re.compile(rf'^(\s*){key_pattern}(\s*\{{\s*)$')
    line_pattern = re.compile(rf'^(\s*){key_pattern}(\s*)$')
    lines: list[str] = []
    for line in normalized.splitlines():
        match = inline_pattern.match(line)
        if match:
            line = f'{match.group(1)}"{match.group(2)}"{match.group(3)}'
            lines.append(line)
            continue
        match = line_pattern.match(line)
        if match:
            line = f'{match.group(1)}"{match.group(2)}"{match.group(3)}'
        lines.append(line)
    return "\n".join(lines)


def _replace_block_path_in_body(container_body: str, parts: list[str], body: str) -> str:
    if len(parts) == 1:
        return replace_named_block_body(container_body, parts[0], body)
    child_name = parts[0]
    child = find_named_block(container_body, child_name)
    if child:
        child_body = _replace_block_path_in_body(child.body, parts[1:], body)
    else:
        child_body = _nested_block_text(parts[1:], body)
    replacement = f"{child_name}\n{{\n{child_body.rstrip()}\n}}"
    if child:
        return container_body[: child.start] + replacement + container_body[child.end :]
    return container_body.rstrip() + "\n" + replacement + "\n"


def _replace_entry_path_in_body(container_body: str, parts: list[str], value: str) -> str:
    if not parts:
        return container_body
    if len(parts) == 1:
        return replace_or_add_primitive_entry(container_body, parts[0], value)
    child_name = parts[0]
    child = find_named_block(container_body, child_name)
    child_body = _replace_entry_path_in_body(child.body if child else "", parts[1:], value)
    replacement = f"{child_name}\n{{\n{child_body.rstrip()}\n}}"
    if child:
        return container_body[: child.start] + replacement + container_body[child.end :]
    return container_body.rstrip() + "\n" + replacement + "\n"


def _nested_block_text(parts: list[str], body: str) -> str:
    if not parts:
        return body
    head = parts[0]
    if len(parts) == 1:
        inner = strip_redundant_named_block_body(head, body)
    else:
        inner = _nested_block_text(parts[1:], body)
    return f"{head}\n{{\n{inner.rstrip()}\n}}"


def _looks_like_block_value(value: str) -> bool:
    stripped = str(value).strip()
    return stripped.startswith("{") and stripped.endswith("}")


def _strip_outer_braces(value: str) -> str:
    stripped = str(value).strip()
    if not _looks_like_block_value(stripped):
        return stripped
    depth = 0
    for index, char in enumerate(stripped):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0 and index != len(stripped) - 1:
                return stripped
    return stripped[1:-1].strip()


def _primitive_value(value: str) -> str:
    return normalize_openfoam_text(value).strip().rstrip(";").strip()


def patch_boundary_field_block(text: str, patch_name: str, patch_body: str) -> str:
    patch_body = _strip_outer_braces(normalize_openfoam_text(patch_body))
    patch_body = strip_redundant_named_block_body(patch_name, patch_body)
    patch_body = _split_inline_primitive_entries(patch_body)
    boundary = find_named_block(text, "boundaryField")
    patch_block = f"    {patch_name}\n    {{\n{_indent(patch_body.rstrip(), 8)}\n    }}\n"
    if not boundary:
        return text.rstrip() + "\nboundaryField\n{\n" + patch_block + "}\n"
    body = boundary.body
    existing = find_named_block(body, patch_name)
    if existing:
        new_body = body[: existing.start] + patch_block.rstrip() + body[existing.end :]
    else:
        new_body = body.rstrip() + "\n" + patch_block
    return text[: boundary.start] + "boundaryField\n{" + new_body + "\n}" + text[boundary.end :]


def _split_inline_primitive_entries(text: str) -> str:
    return re.sub(r";[ \t]+(?=[A-Za-z_][\w.\-]*\s+)", ";\n", text)


def remove_boundary_patch_entry(text: str, patch_name: str, entry_name: str) -> str:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return text
    patch = find_named_block(boundary.body, patch_name)
    if not patch:
        return text
    pattern = re.compile(rf"(?m)^[ \t]*{re.escape(entry_name)}[ \t]+[^;]+;[ \t]*(?:\r?\n)?")
    new_patch_body = pattern.sub("", patch.body)
    new_patch = f"    {patch_name}\n    {{\n{_indent(new_patch_body.strip(), 8)}\n    }}"
    new_boundary_body = boundary.body[: patch.start] + new_patch + boundary.body[patch.end :]
    return text[: boundary.start] + "boundaryField\n{" + new_boundary_body + "\n}" + text[boundary.end :]


def remove_boundary_patch_block(text: str, patch_name: str) -> str:
    boundary = find_named_block(text, "boundaryField")
    if not boundary:
        return text
    patch = find_named_block(boundary.body, patch_name)
    if not patch:
        return text
    new_boundary_body = boundary.body[: patch.start] + boundary.body[patch.end :]
    return text[: boundary.start] + "boundaryField\n{" + new_boundary_body.rstrip() + "\n}" + text[boundary.end :]


def _indent(text: str, spaces: int) -> str:
    prefix = " " * spaces
    return "\n".join(prefix + line if line.strip() else line for line in text.splitlines())


def normalize_openfoam_text(text: str) -> str:
    """Normalize LLM-produced OpenFOAM snippets before writing them to case files."""

    normalized = str(text)
    for char in ("\u00a0", "\u2007", "\u202f", "\u3000"):
        normalized = normalized.replace(char, " ")
    # Common mojibake artifact for non-breaking spaces in copied model output.
    normalized = normalized.replace("\u807d", " ")
    return normalized


def _top_level_only(text: str) -> str:
    chars = list(text)
    depth = 0
    for index, char in enumerate(chars):
        if char == "{":
            chars[index] = "\n"
            depth += 1
        elif char == "}":
            chars[index] = "\n"
            depth = max(0, depth - 1)
        elif depth:
            chars[index] = "\n" if char == "\n" else " "
    return "".join(chars)


def _top_level_named_blocks(text: str) -> list[FoamBlock]:
    blocks: list[FoamBlock] = []
    index = 0
    while index < len(text):
        match = re.search(r'(?m)(^|\s)("[^"]+"|[A-Za-z_][\w.\-]*)\s*\{', text[index:])
        if not match:
            break
        prefix = match.group(1)
        token = match.group(2)
        start = index + match.start(2)
        if prefix and "\n" not in prefix and not prefix.isspace():
            index = start + 1
            continue
        block = find_named_block(text[start:], token)
        if not block:
            index = start + 1
            continue
        blocks.append(
            FoamBlock(
                name=_unquote_name(block.name),
                body=block.body,
                start=start + block.start,
                end=start + block.end,
            )
        )
        index = start + block.end
    return blocks


def _unquote_name(name: str) -> str:
    if len(name) >= 2 and name[0] == '"' and name[-1] == '"':
        return name[1:-1]
    return name


def _line_at(text: str, position: int) -> str:
    start = text.rfind("\n", 0, position) + 1
    end = text.find("\n", position)
    if end == -1:
        end = len(text)
    return text[start:end]
