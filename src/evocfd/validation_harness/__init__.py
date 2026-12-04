"""Regression guards and batch validation harness."""

from .batch import CaseRunRecord, discover_case_dirs, run_static_validation_batch

__all__ = ["CaseRunRecord", "discover_case_dirs", "run_static_validation_batch"]
