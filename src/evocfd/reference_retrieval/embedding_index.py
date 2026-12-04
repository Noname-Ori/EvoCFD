from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evocfd.contracts import CaseIntent


INDEX_VERSION = 1
DEFAULT_DIMENSIONS = 1024


@dataclass(frozen=True)
class HashRagMatch:
    score: float
    similarity: float
    hits: list[str]


class ReferenceHashRagIndex:
    def __init__(self, records: list[dict[str, Any]], *, dimensions: int = DEFAULT_DIMENSIONS) -> None:
        self.dimensions = dimensions
        self.records = records

    @classmethod
    def load_or_build(
        cls,
        cases: list[dict[str, Any]],
        inventory_path: Path,
        *,
        cache_path: Path | None = None,
        dimensions: int = DEFAULT_DIMENSIONS,
    ) -> "ReferenceHashRagIndex":
        resolved_cache = cache_path or inventory_path.with_name("tutorial_case_hashrag_index.json")
        signature = _inventory_signature(inventory_path)
        payload = _read_cache(resolved_cache)
        if _cache_matches(payload, signature=signature, dimensions=dimensions, case_count=len(cases)):
            return cls(_records_from_payload(payload), dimensions=dimensions)

        index = cls(_build_records(cases, dimensions=dimensions), dimensions=dimensions)
        _write_cache(
            resolved_cache,
            {
                "version": INDEX_VERSION,
                "dimensions": dimensions,
                "inventory_signature": signature,
                "case_count": len(cases),
                "records": [
                    {
                        "case_id": record["case_id"],
                        "tokens": record["tokens"],
                        "vector": {str(key): value for key, value in record["vector"].items()},
                    }
                    for record in index.records
                ],
            },
        )
        return index

    def score_intent(self, intent: CaseIntent) -> dict[str, HashRagMatch]:
        query_tokens = intent_tokens(intent)
        if not query_tokens:
            return {}
        query_set = set(query_tokens)
        query_vector = hashed_token_vector(query_tokens, dimensions=self.dimensions)
        matches: dict[str, HashRagMatch] = {}
        for record in self.records:
            hits = sorted(set(record["tokens"]) & query_set)
            if len(hits) < 2:
                continue
            similarity = sparse_cosine(record["vector"], query_vector)
            if similarity < 0.08:
                continue
            score = min(10.5, 2.5 + similarity * 7.0 + min(3.0, 0.6 * len(hits)))
            matches[str(record["case_id"])] = HashRagMatch(score=score, similarity=similarity, hits=hits)
        return matches


def _build_records(cases: list[dict[str, Any]], *, dimensions: int) -> list[dict[str, Any]]:
    records = []
    for case in cases:
        tokens = identity_tokens(_case_embedding_text(case))
        records.append(
            {
                "case_id": str(case.get("case_id") or ""),
                "tokens": tokens,
                "vector": hashed_token_vector(tokens, dimensions=dimensions),
            }
        )
    return records


def _case_embedding_text(case: dict[str, Any]) -> str:
    normalized_paths = case.get("normalized_paths", {})
    path_tokens: list[str] = []
    if isinstance(normalized_paths, dict):
        path_tokens = [str(item) for pair in normalized_paths.items() for item in pair]
    return " ".join(
        [
            str(case.get("case_id", "")),
            str(case.get("case_path", "")),
            str(case.get("case_name", "")),
            str(case.get("application", "")),
            str(case.get("solver_family", "")),
            str(case.get("category", "")),
            str(case.get("usefulness", "")),
            " ".join(str(tag) for tag in case.get("tags", [])),
            " ".join(str(path) for path in case.get("initial_field_files", [])),
            " ".join(path_tokens),
            " ".join(str(note) for note in case.get("notes", [])),
        ]
    )


def intent_tokens(intent: CaseIntent) -> list[str]:
    requirement_text = " ".join(
        " ".join(str(requirement.get(key) or "") for key in ("patch", "type", "value"))
        for requirement in intent.boundary_requirements
    )
    return identity_tokens(
        " ".join(
            [
                intent.case_id,
                intent.description,
                str(intent.solver_hint or ""),
                " ".join(str(tag) for tag in intent.physics_tags),
                requirement_text,
                mesh_identity_text(intent.mesh_path),
            ]
        )
    )


def mesh_identity_text(mesh_path: Path | str | None) -> str:
    if mesh_path is None:
        return ""
    path = Path(mesh_path)
    useful_parts = [
        part
        for part in path.parts
        if part
        and part not in {path.anchor, "constant", "polyMesh", "boundary", "OF_case_grids", "OF_case_description"}
    ]
    return " ".join(useful_parts[-8:])


def identity_tokens(text: str) -> list[str]:
    expanded = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    tokens = [
        token.lower()
        for token in re.findall(r"[A-Za-z0-9]+", expanded)
        if len(token) >= 3
    ]
    generic = {
        "basic",
        "case",
        "common",
        "constant",
        "foam",
        "full",
        "incompressible",
        "compressible",
        "inter",
        "iso",
        "laminar",
        "les",
        "pimple",
        "piso",
        "ras",
        "rho",
        "simple",
        "solver",
        "steady",
        "setup",
        "setups",
        "transient",
        "turbulent",
        "turbulence",
        "verification",
        "validation",
        "model",
        "models",
        "problem",
        "flow",
        "using",
        "with",
        "and",
        "the",
        "orig",
        "over",
        "direct",
        "reference",
        "usable",
        "normalization",
        "normalized",
        "partial",
        "fragment",
        "system",
        "control",
        "dict",
        "solution",
        "schemes",
    }
    return _dedupe([token for token in tokens if token not in generic])


def sparse_cosine(left_vec: dict[int, float], right_vec: dict[int, float]) -> float:
    if not left_vec or not right_vec:
        return 0.0
    dot = sum(value * right_vec.get(index, 0.0) for index, value in left_vec.items())
    if dot <= 0:
        return 0.0
    left_norm = math.sqrt(sum(value * value for value in left_vec.values()))
    right_norm = math.sqrt(sum(value * value for value in right_vec.values()))
    if left_norm <= 0 or right_norm <= 0:
        return 0.0
    return dot / (left_norm * right_norm)


def hashed_token_vector(tokens: list[str], *, dimensions: int) -> dict[int, float]:
    vector: dict[int, float] = {}
    for token in tokens:
        if not token:
            continue
        digest = hashlib.sha1(token.encode("utf-8")).hexdigest()
        index = int(digest[:8], 16) % dimensions
        vector[index] = vector.get(index, 0.0) + 1.0
    return vector


def _inventory_signature(path: Path) -> dict[str, Any]:
    try:
        stat = path.stat()
    except OSError:
        return {"path": str(path)}
    return {"path": str(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def _cache_matches(
    payload: dict[str, Any],
    *,
    signature: dict[str, Any],
    dimensions: int,
    case_count: int,
) -> bool:
    return (
        payload.get("version") == INDEX_VERSION
        and payload.get("dimensions") == dimensions
        and payload.get("inventory_signature") == signature
        and payload.get("case_count") == case_count
        and isinstance(payload.get("records"), list)
    )


def _records_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    records = []
    for record in payload.get("records", []):
        vector = {
            int(index): float(value)
            for index, value in dict(record.get("vector", {})).items()
        }
        records.append(
            {
                "case_id": str(record.get("case_id") or ""),
                "tokens": [str(token) for token in record.get("tokens", [])],
                "vector": vector,
            }
        )
    return records


def _read_cache(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as stream:
            payload = json.load(stream)
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_cache(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")
    except OSError:
        return


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            result.append(item)
            seen.add(item)
    return result
