from __future__ import annotations

from dataclasses import dataclass, field
import re
from pathlib import Path


@dataclass(frozen=True)
class PostprocessTarget:
    """A physical quantity family that can be requested from OpenFOAM outputs."""

    target_id: str
    quantity: str
    rationale: str
    function_objects: tuple[str, ...] = ()
    required_inputs: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    metadata: dict[str, object] = field(default_factory=dict)

    def as_dict(self) -> dict[str, object]:
        return {
            "target_id": self.target_id,
            "quantity": self.quantity,
            "rationale": self.rationale,
            "function_objects": list(self.function_objects),
            "required_inputs": list(self.required_inputs),
            "tags": list(self.tags),
            "metadata": dict(self.metadata),
        }


def infer_postprocess_targets(
    *,
    description: str | None = None,
    case_id: str | None = None,
    case_path: str | Path | None = None,
) -> list[PostprocessTarget]:
    """Infer generic TMR-style post-processing targets from text and case hints.

    This module deliberately plans quantity families rather than hard-coding a
    named TMR case answer. Geometry-specific station coordinates and force
    reference values are reported as required inputs for the caller to supply.
    """

    text = _signal_text(description=description, case_id=case_id, case_path=case_path)
    targets: list[PostprocessTarget] = []
    seen: set[str] = set()

    def add(target: PostprocessTarget) -> None:
        if target.target_id not in seen:
            seen.add(target.target_id)
            targets.append(target)

    if _has_any(text, "airfoil", "aerofoil", "naca", "rae", "crm", "wing", "onera", "flat plate", "plate"):
        add(
            PostprocessTarget(
                target_id="wall_cf_cp",
                quantity="wall skin-friction and pressure coefficient basis",
                rationale="External aerodynamic and wall-bounded validation cases usually compare Cp/Cf distributions.",
                function_objects=("wallShearStress", "fieldMinMax"),
                required_inputs=("wall patch names", "freestream pressure/velocity/density for coefficient normalization"),
                tags=("external_aero", "wall_quantities"),
            )
        )
        add(
            PostprocessTarget(
                target_id="y_plus",
                quantity="near-wall yPlus",
                rationale="RANS aerodynamic validation needs near-wall resolution diagnostics.",
                function_objects=("yPlus",),
                required_inputs=("wall patch names", "active turbulence model"),
                tags=("rans", "mesh_diagnostics"),
            )
        )

    if _has_any(text, "force", "lift", "drag", "moment", "cl", "cd", "cm", "wing", "airfoil", "aerofoil"):
        add(
            PostprocessTarget(
                target_id="force_coefficients",
                quantity="integrated force and moment coefficients",
                rationale="Lift, drag, and moment comparisons require OpenFOAM forceCoeffs with explicit reference values.",
                function_objects=("forceCoeffs",),
                required_inputs=("force patches", "rhoInf", "magUInf", "lRef", "Aref", "liftDir", "dragDir", "CofR"),
                tags=("external_aero", "integral_coefficients"),
            )
        )

    if _has_any(
        text,
        "bump",
        "hump",
        "backward facing step",
        "backstep",
        "channel",
        "duct",
        "diffuser",
        "asbl",
        "boundary layer",
        "swbli",
        "shock boundary",
    ):
        add(
            PostprocessTarget(
                target_id="profile_sampling",
                quantity="velocity, pressure, temperature, and turbulence profiles",
                rationale="Internal, bump, and boundary-layer validations usually compare station-wise profiles.",
                function_objects=("sets", "surfaces"),
                required_inputs=("sample station coordinates", "fields to sample"),
                tags=("profile_validation", "wall_bounded_flow"),
            )
        )
        add(
            PostprocessTarget(
                target_id="wall_cf_cp",
                quantity="wall skin-friction and pressure coefficient basis",
                rationale="Wall-bounded separated-flow cases often compare wall Cp/Cf or shear distributions.",
                function_objects=("wallShearStress", "fieldMinMax"),
                required_inputs=("wall patch names", "reference pressure/velocity/density for coefficient normalization"),
                tags=("wall_quantities",),
            )
        )
        add(
            PostprocessTarget(
                target_id="y_plus",
                quantity="near-wall yPlus",
                rationale="Near-wall resolution diagnostics are needed before interpreting wall-bounded RANS data.",
                function_objects=("yPlus",),
                required_inputs=("wall patch names", "active turbulence model"),
                tags=("rans", "mesh_diagnostics"),
            )
        )

    if _has_any(text, "jet", "mixing", "shear layer", "wake"):
        add(
            PostprocessTarget(
                target_id="profile_sampling",
                quantity="mean-flow and turbulence profiles",
                rationale="Free-shear validations usually compare centerline or cross-stream profiles.",
                function_objects=("sets",),
                required_inputs=("sample line coordinates", "fields to sample"),
                tags=("free_shear", "profile_validation"),
            )
        )

    if _has_any(text, "temperature", "heat transfer", "adiabatic", "isothermal", "thermal", "enthalpy"):
        add(
            PostprocessTarget(
                target_id="thermal_fields",
                quantity="temperature and heat-transfer field extrema",
                rationale="Thermal validations need temperature and energy sanity checks before coefficient comparison.",
                function_objects=("fieldMinMax",),
                required_inputs=("thermal fields present in the case"),
                tags=("thermal", "field_diagnostics"),
            )
        )

    if not targets:
        add(
            PostprocessTarget(
                target_id="field_extrema",
                quantity="field extrema diagnostics",
                rationale="Generic solver-output sanity check when no TMR quantity family can be inferred from text.",
                function_objects=("fieldMinMax",),
                required_inputs=("fields present in the case"),
                tags=("generic", "field_diagnostics"),
            )
        )

    return targets


def _signal_text(
    *,
    description: str | None,
    case_id: str | None,
    case_path: str | Path | None,
) -> str:
    parts = [description or "", case_id or ""]
    if case_path is not None:
        path = Path(case_path)
        parts.extend([path.name, path.parent.name])
    return " ".join(parts).lower()


def _has_any(text: str, *needles: str) -> bool:
    return any(re.search(rf"\b{re.escape(needle.lower())}\b", text) for needle in needles)
