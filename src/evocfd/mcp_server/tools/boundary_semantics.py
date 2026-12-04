from __future__ import annotations

import re


CONSTRAINT_PATCH_TYPES = {
    "cyclic",
    "cyclicAMI",
    "cyclicACMI",
    "cyclicPeriodicAMI",
    "cyclicSlip",
    "empty",
    "nonuniformTransformCyclic",
    "overset",
    "processor",
    "processorCyclic",
    "symmetry",
    "symmetryPlane",
    "wedge",
}


def is_constraint_patch_type(patch_type: str | None) -> bool:
    return str(patch_type or "") in CONSTRAINT_PATCH_TYPES


def field_uses_set_constraint_types(text: str) -> bool:
    return re.search(
        r'#\s*includeEtc\s+(?:"|<)\s*caseDicts/setConstraintTypes\s*(?:"|>)',
        text,
    ) is not None


def implicit_constraint_patches(
    mesh_patches: dict[str, str | None],
    field_text: str,
) -> set[str]:
    if not field_uses_set_constraint_types(field_text):
        return set()
    return {
        patch_name
        for patch_name, patch_type in mesh_patches.items()
        if is_constraint_patch_type(patch_type)
    }


def required_field_patch_type(mesh_patch_type: str | None) -> str | None:
    if mesh_patch_type == "cyclicPeriodicAMI":
        return "cyclicAMI"
    if is_constraint_patch_type(mesh_patch_type):
        return str(mesh_patch_type)
    return None


def field_patch_type_allowed_for_mesh(
    field_patch_type: str | None,
    mesh_patch_type: str | None,
) -> bool:
    if mesh_patch_type == "cyclicPeriodicAMI":
        return field_patch_type == "cyclicAMI"
    if is_constraint_patch_type(field_patch_type):
        return str(field_patch_type) == str(mesh_patch_type)
    return True
