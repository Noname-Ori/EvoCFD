from __future__ import annotations

import json
import hashlib
import math
import re
from pathlib import Path
from typing import Any

from evocfd.contracts import CaseIntent, ReferenceCaseCandidate
from evocfd.paths import workspace_root
from evocfd.mcp_server.tools.common import read_text
from evocfd.mcp_server.tools.foam_dict import parse_boundary_field, parse_boundary_file
from evocfd.reference_retrieval.embedding_index import HashRagMatch, ReferenceHashRagIndex


DEFAULT_INVENTORY_PATH = (
    workspace_root()
    / "artifacts"
    / "reference_inventory"
    / "tutorial_case_inventory.json"
)
DEFAULT_INDEX_SCOPE_PATH = (
    workspace_root()
    / "artifacts"
    / "reference_inventory"
    / "openfoam_v2406_index_scope.json"
)


class ReferenceRetriever:
    def __init__(
        self,
        inventory_path: Path | str = DEFAULT_INVENTORY_PATH,
        index_scope_path: Path | str = DEFAULT_INDEX_SCOPE_PATH,
        *,
        rag_cache_path: Path | str | None = None,
    ) -> None:
        self.inventory_path = Path(inventory_path)
        self.index_scope_path = Path(index_scope_path)
        self.inventory = self._load_json(self.inventory_path)
        self.index_scope = self._load_json(self.index_scope_path)
        self.cases: list[dict[str, Any]] = list(self.inventory.get("cases", []))
        self.hash_rag_index = ReferenceHashRagIndex.load_or_build(
            self.cases,
            self.inventory_path,
            cache_path=Path(rag_cache_path) if rag_cache_path is not None else None,
        )
        root = self.inventory.get("tutorials_root")
        self.tutorials_root = self._resolve_tutorials_root(root)
        self._reference_patch_cache: dict[str, list[str]] = {}

    def _resolve_tutorials_root(self, root: Any) -> Path | None:
        if not root:
            return None
        raw = Path(str(root))
        if raw.is_absolute():
            return raw.resolve()
        inventory_parent = self.inventory_path.resolve().parent
        project_root = workspace_root()
        candidates = [
            inventory_parent / raw,
            project_root / raw,
            project_root.parent / raw,
            Path.cwd() / raw,
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate.resolve()
        return (inventory_parent / raw).resolve()

    def retrieve(self, intent: CaseIntent, *, limit: int = 5) -> list[ReferenceCaseCandidate]:
        scored: list[ReferenceCaseCandidate] = []
        hash_rag_matches = self.hash_rag_index.score_intent(intent)
        for case in self.cases:
            score, signals = self._score_case(case, intent, hash_rag_matches.get(str(case.get("case_id") or "")))
            if score <= 0:
                continue
            scored.append(
                ReferenceCaseCandidate(
                    case_id=case["case_id"],
                    case_path=case["case_path"],
                    application=case.get("application"),
                    category=case.get("category"),
                    usefulness=case.get("usefulness"),
                    score=round(score, 3),
                    matched_signals=signals,
                    normalized_paths=case.get("normalized_paths", {}),
                    initial_field_files=case.get("initial_field_files", []),
                    mesh_status=case.get("mesh_status"),
                    notes=case.get("notes", []),
                )
            )

        scored.sort(key=lambda item: (-item.score, item.case_path))
        return scored[:limit]

    def file_scope_for_candidate(self, candidate: ReferenceCaseCandidate) -> dict[str, Any]:
        file_index = self.index_scope.get("file_index", {})
        paths = sorted(set(candidate.normalized_paths.values()) | set(candidate.initial_field_files))
        return {path: file_index[path] for path in paths if path in file_index}

    def case_type_scope(self, application: str) -> dict[str, Any]:
        return self.index_scope.get("case_type_index", {}).get(application, {})

    def _score_case(
        self,
        case: dict[str, Any],
        intent: CaseIntent,
        hash_rag_match: HashRagMatch | None = None,
    ) -> tuple[float, list[str]]:
        score = 0.0
        signals: list[str] = []
        solver_hint = (intent.solver_hint or "").lower()
        application = str(case.get("application") or "").lower()
        category = str(case.get("category") or "").lower()
        case_text = " ".join(
            [
                str(case.get("case_path", "")),
                str(case.get("case_name", "")),
                str(case.get("solver_family", "")),
                " ".join(case.get("tags", [])),
                " ".join(case.get("initial_field_files", [])),
            ]
        ).lower()
        description = intent.description.lower()
        case_name = str(case.get("case_name") or "").lower()

        if solver_hint and application == solver_hint:
            score += 10.0
            signals.append(f"solver:{case.get('application')}")
        elif solver_hint and solver_hint in case_text:
            score += 4.0
            signals.append(f"solver_family:{intent.solver_hint}")
        elif solver_hint and application:
            return 0.0, []

        if case_name and case_name in description:
            score += 3.0
            signals.append(f"case_name:{case.get('case_name')}")
        if hash_rag_match is not None:
            score += hash_rag_match.score
            signals.append(
                f"text_hash_similarity:{hash_rag_match.similarity:.3f}:{','.join(hash_rag_match.hits[:6])}"
            )
        coupling_score, coupling_signals = _coupling_interface_score(case_text, intent)
        score += coupling_score
        signals.extend(coupling_signals)

        physics_signals = self._physics_signals(intent)
        for tag, keywords in physics_signals.items():
            if category == tag or any(keyword in case_text for keyword in keywords):
                score += 2.0
                signals.append(f"physics:{tag}")
        mismatch_score, mismatch_signals = _physics_mismatch_score(case_text, intent)
        score += mismatch_score
        signals.extend(mismatch_signals)
        turbulence_score, turbulence_signals = _turbulence_family_score(case_text, intent)
        score += turbulence_score
        signals.extend(turbulence_signals)

        for requirement in intent.boundary_requirements:
            patch = str(requirement.get("patch") or "").lower()
            bc_type = str(requirement.get("type") or "").lower()
            if patch and patch in case_text:
                score += 0.75
                signals.append(f"patch:{patch}")
            if bc_type and bc_type in case_text:
                score += 0.75
                signals.append(f"bc:{bc_type}")

        usefulness = case.get("usefulness")
        if usefulness == "direct_reference_case":
            score += 1.5
            signals.append("usefulness:direct")
        elif usefulness == "usable_after_normalization":
            score += 1.0
            signals.append("usefulness:normalized")

        generic_fragment_penalty, generic_fragment_signal = _generic_reference_fragment_penalty(case)
        if generic_fragment_penalty:
            score += generic_fragment_penalty
            signals.append(generic_fragment_signal)

        if case.get("mesh_status") in {"present", "generated"}:
            score += 0.4
            signals.append(f"mesh:{case.get('mesh_status')}")

        mesh_patch_names = self._intent_mesh_patch_names(intent)
        if mesh_patch_names:
            mesh_score, mesh_signals = self._mesh_boundary_score(case, mesh_patch_names)
            score += mesh_score
            signals.extend(mesh_signals)

        return score, _dedupe(signals)

    @staticmethod
    def _physics_signals(intent: CaseIntent) -> dict[str, list[str]]:
        tags = set(intent.physics_tags)
        signals: dict[str, list[str]] = {}
        if "incompressible" in tags:
            signals["incompressible"] = ["incompressible", "simplefoam", "pimplefoam", "icofoam"]
        if "compressible" in tags:
            signals["compressible"] = ["compressible", "rho", "sonic", "central"]
        if "multiphase" in tags:
            signals["multiphase"] = ["multiphase", "interfoam", "twophase", "free surface"]
        if "heat_transfer" in tags:
            signals["heatTransfer"] = ["heattransfer", "thermal", "temperature", "/t"]
        if "turbulent" in tags:
            signals["turbulent"] = ["k", "epsilon", "omega", "nut", "rans"]
        if "laminar" in tags:
            signals["laminar"] = ["laminar"]
        if "surface_tension" in tags:
            signals["surface_tension"] = ["capillary", "surface", "tension", "sigma"]
        if "gravity" in tags:
            signals["gravity"] = ["gravity", "buoyant", "/g"]
        if "external_flow" in tags:
            signals["external_flow"] = ["airfoil", "pitz", "motorbike", "cylinder"]
        return signals

    @staticmethod
    def _load_json(path: Path) -> dict[str, Any]:
        with path.open("r", encoding="utf-8-sig") as stream:
            return json.load(stream)

    def _intent_mesh_patch_names(self, intent: CaseIntent) -> list[str]:
        if intent.mesh_path is None:
            return []
        boundary = _boundary_file_from_mesh_path(Path(intent.mesh_path))
        if not boundary or not boundary.is_file():
            return []
        try:
            return [str(item["name"]) for item in parse_boundary_file(read_text(boundary))]
        except OSError:
            return []

    def _mesh_boundary_score(self, case: dict[str, Any], mesh_patch_names: list[str]) -> tuple[float, list[str]]:
        signals: list[str] = []
        score = 0.0
        reference_patches = self._reference_patch_names(case)
        if reference_patches:
            covered = [
                patch
                for patch in mesh_patch_names
                if any(_patch_name_matches(entry, patch) for entry in reference_patches)
            ]
            coverage = len(covered) / max(1, len(mesh_patch_names))
            extra_entries = [
                entry
                for entry in reference_patches
                if not any(_patch_name_matches(entry, patch) for patch in mesh_patch_names)
            ]
            if coverage == 1:
                score += 6.0
                signals.append("mesh_boundary:covered")
            elif coverage > 0:
                score += 4.0 * coverage
                signals.append(f"mesh_boundary:partial:{len(covered)}/{len(mesh_patch_names)}")
            else:
                score -= 4.0
                signals.append("mesh_boundary:no_patch_overlap")
            if extra_entries:
                score -= min(4.0, 0.4 * len(extra_entries))
                signals.append(f"mesh_boundary:extra_reference_patches:{len(extra_entries)}")
            return score, signals

        patch_count = case.get("mesh_patch_count")
        if isinstance(patch_count, int) and patch_count > 0:
            if patch_count == len(mesh_patch_names):
                score += 1.5
                signals.append("mesh_boundary:patch_count_match")
            elif abs(patch_count - len(mesh_patch_names)) >= max(3, len(mesh_patch_names)):
                score -= 1.0
                signals.append("mesh_boundary:patch_count_far")
        return score, signals

    def _reference_patch_names(self, case: dict[str, Any]) -> list[str]:
        case_path = str(case.get("case_path") or "")
        if not case_path or self.tutorials_root is None:
            return []
        if case_path in self._reference_patch_cache:
            return self._reference_patch_cache[case_path]
        root = (self.tutorials_root / case_path).resolve()
        patches: list[str] = []
        boundary = _boundary_file_from_mesh_path(root)
        if boundary is not None and boundary.is_file():
            patches.extend(str(item["name"]) for item in parse_boundary_file(read_text(boundary)))
        for field_rel in case.get("initial_field_files", []):
            field_path = root / str(field_rel)
            if not field_path.is_file():
                continue
            patches.extend(parse_boundary_field(read_text(field_path)).keys())
        result = _dedupe([patch for patch in patches if patch])
        self._reference_patch_cache[case_path] = result
        return result


def _boundary_file_from_mesh_path(mesh_path: Path) -> Path | None:
    source = mesh_path.expanduser()
    candidates = [
        source / "constant" / "polyMesh" / "boundary",
        source / "constant" / "polyMesh" / "boundary.gz",
        source / "polyMesh" / "boundary",
        source / "polyMesh" / "boundary.gz",
        source / "boundary",
        source / "boundary.gz",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _patch_name_matches(entry_name: str, patch_name: str) -> bool:
    if entry_name == patch_name:
        return True
    if _looks_like_patch_regex(entry_name):
        try:
            return re.fullmatch(entry_name, patch_name) is not None
        except re.error:
            return False
    return False


def _case_identity_score(case: dict[str, Any], intent: CaseIntent) -> tuple[float, str | None]:
    case_tokens = _identity_tokens(
        " ".join(
            [
                str(case.get("case_id", "")),
                str(case.get("case_path", "")),
                str(case.get("case_name", "")),
                " ".join(str(tag) for tag in case.get("tags", [])),
            ]
        )
    )
    if not case_tokens:
        return 0.0, None
    intent_tokens = _identity_tokens(f"{intent.case_id} {intent.description} {_mesh_identity_text(intent.mesh_path)}")
    hits = sorted(set(case_tokens) & set(intent_tokens))
    if len(hits) < 2:
        return 0.0, None
    similarity = _hashed_token_cosine(case_tokens, intent_tokens)
    if similarity < 0.08:
        return 0.0, None
    score = min(10.5, 2.5 + similarity * 7.0 + min(3.0, 0.6 * len(hits)))
    return score, f"text_hash_similarity:{similarity:.3f}:{','.join(hits[:6])}"


def _hashed_token_cosine(left: list[str], right: list[str], *, dimensions: int = 512) -> float:
    left_vec = _hashed_token_vector(left, dimensions=dimensions)
    right_vec = _hashed_token_vector(right, dimensions=dimensions)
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


def _hashed_token_vector(tokens: list[str], *, dimensions: int) -> dict[int, float]:
    vector: dict[int, float] = {}
    for token in tokens:
        if not token:
            continue
        index = int(hashlib.sha1(token.encode("utf-8")).hexdigest()[:8], 16) % dimensions
        vector[index] = vector.get(index, 0.0) + 1.0
    return vector


def _coupling_interface_score(case_text: str, intent: CaseIntent) -> tuple[float, list[str]]:
    intent_text = " ".join(
        [
            intent.case_id,
            intent.description,
            " ".join(intent.physics_tags),
            " ".join(
                " ".join(str(requirement.get(key) or "") for key in ("patch", "type", "value"))
                for requirement in intent.boundary_requirements
            ),
        ]
    ).lower()
    desired = _coupling_tokens(intent_text)
    if not desired:
        return 0.0, []
    available = _coupling_tokens(case_text.lower())
    score = 0.0
    signals: list[str] = []
    for token in sorted(desired):
        if token in available:
            score += 4.0 if token in {"acmi", "periodicami"} else 3.0
            signals.append(f"coupling:{token}")
    if "acmi" in desired and "ami" in available and "acmi" not in available:
        score -= 2.0
        signals.append("coupling:mismatch:requested_acmi_found_ami")
    if "periodicami" in desired and "periodicami" not in available and "ami" in available:
        score -= 1.0
        signals.append("coupling:mismatch:requested_periodicami_found_generic_ami")
    if "ami" in desired and "acmi" not in desired and "acmi" in available:
        score -= 1.0
        signals.append("coupling:mismatch:requested_ami_found_acmi")
    return score, signals


def _coupling_tokens(text: str) -> set[str]:
    compact = re.sub(r"[^a-z0-9]+", "", text.lower())
    tokens: set[str] = set()
    if "periodicami" in compact:
        tokens.update({"periodicami", "ami"})
    if "acmi" in compact:
        tokens.add("acmi")
    if "cyclicami" in compact or re.search(r"(?<![ac])\bami\b", text.lower()):
        tokens.add("ami")
    return tokens


def _physics_mismatch_score(case_text: str, intent: CaseIntent) -> tuple[float, list[str]]:
    tags = {str(tag).lower() for tag in intent.physics_tags}
    signals: list[str] = []
    score = 0.0
    if "laminar" in tags and re.search(r"(^|[/_\s-])(ras|les|rans|turbulent)([/_\s-]|$)", case_text):
        score -= 3.0
        signals.append("physics_mismatch:requested_laminar_found_turbulent")
    if "turbulent" in tags and re.search(r"(^|[/_\s-])laminar([/_\s-]|$)", case_text):
        score -= 2.0
        signals.append("physics_mismatch:requested_turbulent_found_laminar")
    return score, signals


def _turbulence_family_score(case_text: str, intent: CaseIntent) -> tuple[float, list[str]]:
    requested = _requested_turbulence_family(intent)
    if requested is None:
        return 0.0, []
    found = _case_turbulence_family(case_text)
    if found is None:
        return 0.0, []
    if found == requested:
        return 3.0, [f"turbulence_family:{requested}"]
    return -3.0, [f"turbulence_mismatch:requested_{requested}_found_{found}"]


def _requested_turbulence_family(intent: CaseIntent) -> str | None:
    text = " ".join([intent.description, " ".join(str(tag) for tag in intent.physics_tags)]).lower()
    if re.search(r"(^|[^a-z0-9])les([^a-z0-9]|$)", text):
        return "les"
    if re.search(r"(^|[^a-z0-9])ras([^a-z0-9]|$)", text) or "rans" in text:
        return "ras"
    if "laminar" in text:
        return "laminar"
    return None


def _case_turbulence_family(case_text: str) -> str | None:
    if re.search(r"(^|[/_\s-])les([/_\s-]|$)", case_text):
        return "les"
    if re.search(r"(^|[/_\s-])(ras|rans)([/_\s-]|$)", case_text):
        return "ras"
    if re.search(r"(^|[/_\s-])laminar([/_\s-]|$)", case_text):
        return "laminar"
    return None


def _generic_reference_fragment_penalty(case: dict[str, Any]) -> tuple[float, str]:
    case_name = str(case.get("case_name") or "").lower()
    case_path = str(case.get("case_path") or "").replace("\\", "/").lower()
    if case_name == "common" or case_path.endswith("/common") or "/setups.orig/" in case_path:
        return -3.0, "reference_scope:generic_fragment"
    return 0.0, ""


def _mesh_identity_text(mesh_path: Path | str | None) -> str:
    if mesh_path is None:
        return ""
    path = Path(mesh_path)
    parts = list(path.parts)
    useful_parts = [
        part
        for part in parts
        if part
        and part not in {path.anchor, "constant", "polyMesh", "boundary", "OF_case_grids", "OF_case_description"}
    ]
    return " ".join(useful_parts[-8:])


def _identity_tokens(text: str) -> list[str]:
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
    }
    return _dedupe([token for token in tokens if token not in generic])


def _looks_like_patch_regex(value: str) -> bool:
    return any(char in value for char in ("(", ")", "|", "*", "+", "?", "[", "]", "^", "$"))


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            result.append(item)
            seen.add(item)
    return result
