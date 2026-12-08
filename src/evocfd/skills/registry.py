from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Literal
from uuid import uuid4

from evocfd.contracts import Skill, SkillProposal
from evocfd.contracts.models import utc_now

from .records import append_history_event, read_skill_record, record_to_skill, skill_to_record, write_skill_record
from .records import SkillRecord
from .text_hygiene import skill_markdown_hygiene_issues


RegistryBucket = Literal["active", "candidates", "applied", "rejected", "retired", "snapshots"]


class SkillRegistry:
    """Filesystem-backed skill registry with candidate isolation."""

    def __init__(self, root: str | Path = "artifacts/skill_registry") -> None:
        self.root = Path(root)
        for bucket in ("active", "candidates", "applied", "rejected", "retired", "snapshots"):
            (self.root / bucket).mkdir(parents=True, exist_ok=True)

    def write_active_skill(self, skill: Skill, *, version: str = "baseline") -> Path:
        path = self.root / "active" / version / skill.skill_type / skill.skill_id
        write_skill_record(path, skill_to_record(skill, status="active"))
        return path

    def load_active_skill(self, skill_id: str, *, version: str = "baseline") -> Skill:
        matches = [skill for skill in self.load_active_skills(version=version) if skill.skill_id == skill_id]
        if not matches:
            raise FileNotFoundError(f"active skill not found in version {version}: {skill_id}")
        return matches[0]

    def load_active_skill_record(self, skill_id: str, *, version: str = "baseline") -> SkillRecord:
        skill_dir = self._find_active_skill_dir(skill_id, version=version)
        if not skill_dir or not (skill_dir / "metadata.yaml").is_file():
            raise FileNotFoundError(f"active directory skill not found in version {version}: {skill_id}")
        return read_skill_record(skill_dir)

    def append_skill_history(
        self,
        skill_id: str,
        event: dict[str, object],
        *,
        version: str = "baseline",
    ) -> Path:
        skill = self.load_active_skill(skill_id, version=version)
        event_with_time = {"created_at": utc_now().isoformat(), **event}
        skill_dir = self._find_active_skill_dir(skill_id, version=version)
        if skill_dir and (skill_dir / "metadata.yaml").is_file():
            append_history_event(skill_dir, event_with_time)
            return skill_dir / "history.jsonl"
        skill.history.append(event_with_time)
        return self.write_active_skill(skill, version=version)

    def update_skill_score(
        self,
        skill_id: str,
        *,
        event_type: str,
        version: str = "baseline",
        trace_id: str | None = None,
        outcome: str | None = None,
        token_delta: int | None = None,
    ) -> dict[str, object]:
        skill_dir = self._find_active_skill_dir(skill_id, version=version)
        if not skill_dir or not (skill_dir / "metadata.yaml").is_file():
            raise FileNotFoundError(f"active directory skill not found in version {version}: {skill_id}")
        record = read_skill_record(skill_dir)
        delta = _score_delta(event_type, token_delta=token_delta)
        score_block = record.score.setdefault("score", {})
        current = int(score_block.get("current", score_block.get("initial", 60)))
        maximum = int(score_block.get("max", 100))
        minimum = int(score_block.get("min", 0))
        updated = max(minimum, min(maximum, current + delta))
        score_block["current"] = updated
        counters = record.score.setdefault("counters", {})
        _increment_counter(counters, event_type)
        record.score["last_evaluation"] = {
            "trace_id": trace_id,
            "outcome": outcome or event_type,
            "score_delta": delta,
            "token_delta": token_delta,
        }
        write_skill_record(skill_dir, record)
        event = {
            "type": "score_update",
            "event_type": event_type,
            "trace_id": trace_id,
            "outcome": outcome,
            "score_delta": delta,
            "score_before": current,
            "score_after": updated,
            "token_delta": token_delta,
        }
        append_history_event(skill_dir, {"created_at": utc_now().isoformat(), **event})
        return event

    def load_active_skills(self, *, version: str = "baseline") -> list[Skill]:
        root = self.root / "active" / version
        return self._load_skills_under(root)

    def write_candidate(self, proposal: SkillProposal) -> Path:
        path = self.root / "candidates" / proposal.proposal_id / "proposal.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(proposal.model_dump_json(indent=2), encoding="utf-8")
        write_skill_record(
            path.parent / "skill",
            skill_to_record(proposal.candidate_skill, status="candidate"),
        )
        return path

    def load_candidate(self, proposal_id: str) -> SkillProposal:
        path = self.root / "candidates" / proposal_id / "proposal.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        return SkillProposal.model_validate(payload)

    def reject_candidate(self, proposal_id: str, reason: str) -> Path:
        proposal = self.load_candidate(proposal_id)
        proposal.status = "rejected"
        proposal.source_evidence = {**proposal.source_evidence, "rejection_reason": reason}
        source = self.root / "candidates" / proposal_id
        target = self.root / "rejected" / proposal_id
        if target.exists():
            shutil.rmtree(target)
        shutil.move(str(source), str(target))
        (target / "proposal.json").write_text(proposal.model_dump_json(indent=2), encoding="utf-8")
        return target

    def promote_candidate(self, proposal_id: str, *, version: str) -> Path:
        proposal = self.load_candidate(proposal_id)
        proposal.status = "applied"
        active_path = self.root / "active" / version / proposal.candidate_skill.skill_type / proposal.candidate_skill.skill_id
        candidate_skill_path = self.root / "candidates" / proposal_id / "skill"
        if _is_complete_skill_record(candidate_skill_path):
            record = read_skill_record(candidate_skill_path)
            hygiene_issues = skill_markdown_hygiene_issues(record.semantic_doc)
            if hygiene_issues:
                record.review["review_status"] = "quality_gate_failed"
                record.review["blocking_issues"] = [
                    {
                        "type": "candidate_quality_gate",
                        "severity": "error",
                        "issue_type": issue.issue_type,
                        "message": issue.message,
                        "evidence": {"markers": issue.markers[:8]},
                    }
                    for issue in hygiene_issues
                ]
                record.review.setdefault("promotion_decision", {})["status"] = "rejected"
                record.review.setdefault("promotion_decision", {})["basis"] = []
                record.review["promotion_decision"]["basis"].append(
                    {
                        "type": "candidate_skill_md_hygiene",
                        "status": "rejected",
                        "diagnostics": record.review["blocking_issues"],
                    }
                )
                write_skill_record(candidate_skill_path, record)
                return self.reject_candidate(proposal_id, "candidate skill.md failed text hygiene check")
            record.metadata["status"] = "active"
            record.review["review_status"] = "active"
            record.review["review_required"] = False
            record.review.setdefault("approval", {})["approved"] = True
            write_skill_record(active_path, record)
        else:
            self.write_active_skill(proposal.candidate_skill, version=version)
        source = self.root / "candidates" / proposal_id
        target = self.root / "applied" / proposal_id
        if target.exists():
            shutil.rmtree(target)
        shutil.move(str(source), str(target))
        (target / "proposal.json").write_text(proposal.model_dump_json(indent=2), encoding="utf-8")
        return target

    def snapshot_active(self, *, version: str = "baseline", snapshot_id: str | None = None) -> Path:
        snapshot_id = snapshot_id or f"{version}-{uuid4().hex[:8]}"
        source = self.root / "active" / version
        target = self.root / "snapshots" / snapshot_id
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        if source.exists():
            shutil.copytree(source, target / "skills")
        else:
            (target / "skills").mkdir()
        manifest = {
            "snapshot_id": snapshot_id,
            "source_version": version,
            "created_at": utc_now().isoformat(),
            "skill_count": len(self._load_skills_under(target / "skills")),
        }
        (target / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return target

    def list_versions(self) -> list[str]:
        active = self.root / "active"
        return sorted(path.name for path in active.iterdir() if path.is_dir())

    def list_candidates(self) -> list[str]:
        candidates = self.root / "candidates"
        return sorted(path.name for path in candidates.iterdir() if path.is_dir())

    def _load_skills_under(self, root: Path) -> list[Skill]:
        if not root.exists():
            return []
        skills: list[Skill] = []
        record_dirs = sorted(path.parent for path in root.rglob("metadata.yaml"))
        seen: set[Path] = set()
        for directory in record_dirs:
            seen.add(directory)
            skills.append(record_to_skill(read_skill_record(directory)))
        for path in sorted(root.rglob("skill.json")):
            if path.parent in seen:
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            skills.append(Skill.model_validate(payload))
        return skills

    def _find_active_skill_dir(self, skill_id: str, *, version: str) -> Path | None:
        root = self.root / "active" / version
        for metadata in root.rglob("metadata.yaml"):
            if metadata.parent.name == skill_id:
                return metadata.parent
        legacy = list(root.rglob(f"{skill_id}/skill.json"))
        return legacy[0].parent if legacy else None


def _score_delta(event_type: str, *, token_delta: int | None) -> int:
    rules = {
        "success": 8,
        "success_reduced_solver_runs": 10,
        "policy_rejected": 0,
        "failure_unresolved": -6,
        "repair_failed_after_adoption": -16,
        "failure": -12,
        "introduced_new_fatal_error": -18,
        "failure_with_damage": -22,
        "broad_key_mismatch": -8,
        "safety_violation": -25,
    }
    delta = rules.get(event_type, 0)
    if token_delta is not None:
        if event_type.startswith("success") and token_delta < 0:
            delta += 3
        if event_type.startswith("success") and token_delta > 0:
            delta -= 2
        if event_type.startswith("failure") and token_delta > 0:
            delta -= 5
    return delta


def _increment_counter(counters: dict[str, object], event_type: str) -> None:
    mapping = {
        "success": "success",
        "success_reduced_solver_runs": "success",
        "policy_rejected": "policy_rejected",
        "failure_unresolved": "failure",
        "repair_failed_after_adoption": "failure",
        "failure": "failure",
        "introduced_new_fatal_error": "failure",
        "failure_with_damage": "failure",
        "broad_key_mismatch": "failure",
        "safety_violation": "failure",
    }
    key = mapping.get(event_type)
    if not key:
        return
    counters[key] = int(counters.get(key, 0)) + 1


def _is_complete_skill_record(path: Path) -> bool:
    required = {
        "metadata.yaml",
        "skill.md",
        "key.yaml",
        "policy.yaml",
        "mcp.yaml",
        "validation.yaml",
        "review.yaml",
        "score.yaml",
    }
    return path.is_dir() and all((path / name).is_file() for name in required)
