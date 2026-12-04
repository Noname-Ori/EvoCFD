"""Skill registry, retrieval, applicability gates, and learning."""

from .audit import SkillCompatibilityIssue, audit_active_skill_mcp_compatibility
from .candidate_maintenance import CandidateMaintenanceRecord, CandidateReviewerDecision, maintain_guidance_candidates
from .evolution import (
    CandidateEvolutionRecord,
    SkillEvolutionResult,
    SkillMaintenanceRecord,
    enforce_active_skill_maintenance,
    enforce_active_skill_quality_gates,
    enforce_active_skill_thresholds,
    reset_case_to_segment_start,
    run_skill_evolution_from_trace,
)
from .gate import ApplicabilityDecision, evaluate_applicability
from .executor import SkillExecutionResult, SkillPlanExecutor
from .learning import (
    propose_repair_skill_from_segment,
    propose_repair_skills_from_trace,
    propose_setup_skill_from_segment,
    propose_setup_skills_from_trace,
    propose_skill_from_trace,
)
from .registry import SkillRegistry
from .quality_gate import CandidateQualityIssue, evaluate_candidate_quality
from .retriever import RetrievedSkill, retrieve_companion_skills, retrieve_skills
from .runtime_feedback import (
    RuntimeSkillFeedback,
    evaluate_repair_skill_runtime_feedback,
    evaluate_setup_skill_runtime_feedback,
    finalize_deferred_repair_skill_feedback,
    record_repair_skill_runtime_feedback,
    record_setup_skill_runtime_feedback,
)
from .seed import default_seed_skills, seed_registry
from .segmentation import TraceSegment, segment_repair_trace, segment_setup_trace
from .setup_migration import propose_setup_prevention_skill_from_repair_skill
from .setup_retriever import RetrievedSetupSkill, retrieve_setup_skills, setup_skill_context_items
from .verification import (
    CandidateReplayResult,
    CandidateWorkflowDecision,
    WorkflowRunSummary,
    decide_candidate_workflow_improvement,
    prepare_candidate_workflow_registry,
    record_candidate_workflow_decision,
    verify_candidate_by_replay,
)

__all__ = [
    "ApplicabilityDecision",
    "RetrievedSkill",
    "RetrievedSetupSkill",
    "RuntimeSkillFeedback",
    "SkillExecutionResult",
    "SkillCompatibilityIssue",
    "CandidateEvolutionRecord",
    "SkillEvolutionResult",
    "SkillMaintenanceRecord",
    "SkillPlanExecutor",
    "SkillRegistry",
    "CandidateQualityIssue",
    "CandidateMaintenanceRecord",
    "CandidateReviewerDecision",
    "default_seed_skills",
    "evaluate_applicability",
    "evaluate_candidate_quality",
    "maintain_guidance_candidates",
    "audit_active_skill_mcp_compatibility",
    "enforce_active_skill_maintenance",
    "enforce_active_skill_quality_gates",
    "enforce_active_skill_thresholds",
    "propose_skill_from_trace",
    "propose_repair_skill_from_segment",
    "propose_repair_skills_from_trace",
    "propose_setup_skill_from_segment",
    "propose_setup_skills_from_trace",
    "retrieve_skills",
    "retrieve_companion_skills",
    "retrieve_setup_skills",
    "setup_skill_context_items",
    "evaluate_repair_skill_runtime_feedback",
    "evaluate_setup_skill_runtime_feedback",
    "finalize_deferred_repair_skill_feedback",
    "record_repair_skill_runtime_feedback",
    "record_setup_skill_runtime_feedback",
    "propose_setup_prevention_skill_from_repair_skill",
    "seed_registry",
    "reset_case_to_segment_start",
    "run_skill_evolution_from_trace",
    "TraceSegment",
    "segment_repair_trace",
    "segment_setup_trace",
    "CandidateReplayResult",
    "CandidateWorkflowDecision",
    "WorkflowRunSummary",
    "decide_candidate_workflow_improvement",
    "prepare_candidate_workflow_registry",
    "record_candidate_workflow_decision",
    "verify_candidate_by_replay",
]
