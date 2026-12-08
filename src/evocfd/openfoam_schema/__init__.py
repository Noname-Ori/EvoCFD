"""OpenFOAM version-specific fill scopes and validators."""

from .fill_scope import FillScope, load_fill_scope, validate_case_fill_scope

__all__ = ["FillScope", "load_fill_scope", "validate_case_fill_scope"]
