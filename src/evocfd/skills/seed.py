from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from evocfd.contracts import Skill
from evocfd.paths import asset_path

from .records import read_skill_record, record_to_skill, write_skill_record


DEFAULT_SEED_REGISTRY_ENV = "EVOCFD_SEED_SKILL_REGISTRY_ROOT"


def default_seed_registry_root() -> Path:
    """Return the filesystem registry used for bootstrap seed skills."""

    configured = os.environ.get(DEFAULT_SEED_REGISTRY_ENV)
    if configured:
        return Path(configured)
    return asset_path("seed_skill_registry")


def default_seed_skills(
    *,
    registry_root: str | Path | None = None,
    version: str = "baseline",
) -> list[Skill]:
    """Load bootstrap skills from the seed registry.

    Skill content lives in the filesystem registry. This module only locates
    and reads those records so application code does not embed skill bodies.
    """

    return [
        record_to_skill(read_skill_record(skill_dir))
        for skill_dir in _ordered_seed_skill_dirs(
            Path(registry_root) if registry_root is not None else default_seed_registry_root(),
            version=version,
        )
    ]


def seed_registry(
    registry,
    *,
    version: str = "baseline",
    source_root: str | Path | None = None,
    source_version: str = "baseline",
) -> list[str]:
    """Copy bootstrap skill records into another registry."""

    root = Path(source_root) if source_root is not None else default_seed_registry_root()
    written: list[str] = []
    for skill_dir in _ordered_seed_skill_dirs(root, version=source_version):
        record = copy.deepcopy(read_skill_record(skill_dir))
        skill_id = str(record.metadata["skill_id"])
        skill_type = str(record.metadata["skill_type"])
        record.metadata["status"] = "active"
        record.review["review_status"] = "active"
        record.review["review_required"] = False
        record.review.setdefault("approval", {})["approved"] = True
        write_skill_record(registry.root / "active" / version / skill_type / skill_id, record)
        written.append(skill_id)
    return written


def _ordered_seed_skill_dirs(root: Path, *, version: str) -> list[Path]:
    active_root = root / "active" / version
    if not active_root.is_dir():
        raise FileNotFoundError(f"seed skill registry version not found: {active_root}")

    skill_dirs = {
        metadata.parent.name: metadata.parent
        for metadata in sorted(active_root.rglob("metadata.yaml"))
    }
    ordered_ids = _seed_manifest_order(root, version=version)
    ordered_dirs = [skill_dirs.pop(skill_id) for skill_id in ordered_ids if skill_id in skill_dirs]
    ordered_dirs.extend(path for _, path in sorted(skill_dirs.items()))
    return ordered_dirs


def _seed_manifest_order(root: Path, *, version: str) -> list[str]:
    for manifest in (root / "manifest.json", root / "active" / version / "manifest.json"):
        if not manifest.is_file():
            continue
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        values = payload.get("ordered_skill_ids", [])
        return [str(item) for item in values if item]
    return []
