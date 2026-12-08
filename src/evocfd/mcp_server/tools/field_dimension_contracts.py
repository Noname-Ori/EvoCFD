from __future__ import annotations

from pathlib import Path
import re

from .common import read_text


DIMENSION_CONTRACTS = {
    "U": "[0 1 -1 0 0 0 0]",
    "T": "[0 0 0 1 0 0 0]",
    "k": "[0 2 -2 0 0 0 0]",
    "epsilon": "[0 2 -3 0 0 0 0]",
    "omega": "[0 0 -1 0 0 0 0]",
    "nu": "[0 2 -1 0 0 0 0]",
    "nut": "[0 2 -1 0 0 0 0]",
    "nuTilda": "[0 2 -1 0 0 0 0]",
    "R": "[0 2 -2 0 0 0 0]",
    "v2": "[0 2 -2 0 0 0 0]",
    "f": "[0 0 -1 0 0 0 0]",
    "mu": "[1 -1 -1 0 0 0 0]",
    "mut": "[1 -1 -1 0 0 0 0]",
    "rho": "[1 -3 0 0 0 0 0]",
    "e": "[0 2 -2 0 0 0 0]",
}

SHALLOW_WATER_FIELD_DIMENSIONS = {
    "h": "[0 1 0 0 0 0 0]",
    "h0": "[0 1 0 0 0 0 0]",
    "hTotal": "[0 1 0 0 0 0 0]",
    "hU": "[0 2 -1 0 0 0 0]",
}

SHALLOW_WATER_SOLVERS = {
    "shallowWaterFoam",
}

DYNAMIC_PRESSURE_SOLVERS = {
    "buoyantPimpleFoam",
    "buoyantSimpleFoam",
    "cavitatingFoam",
    "compressibleInterFoam",
    "compressibleInterIsoFoam",
    "driftFluxFoam",
    "interFoam",
    "interIsoFoam",
    "multiphaseEulerFoam",
    "multiphaseInterFoam",
    "reactingTwoPhaseEulerFoam",
    "twoPhaseEulerFoam",
}

KINEMATIC_PRESSURE_SOLVERS = {
    "boundaryFoam",
    "buoyantBoussinesqPimpleFoam",
    "buoyantBoussinesqSimpleFoam",
    "icoFoam",
    "pimpleFoam",
    "pisoFoam",
    "potentialFoam",
    "simpleFoam",
}


def case_field_contract_violations(root: Path) -> list[dict[str, str]]:
    violations: list[dict[str, str]] = []
    for path in candidate_field_files(root):
        text = read_text(path)
        current = field_dimensions(text)
        contract = field_dimension_contract(root, path.name, text)
        if current and contract and current != contract:
            violations.append(
                {
                    "field": path.name,
                    "relative_path": path.relative_to(root).as_posix(),
                    "current_dimensions": current,
                    "contract_dimensions": contract,
                    "contract_source": contract_source(root, path.name),
                }
            )
    return violations


def candidate_field_files(root: Path, field_relative_path: str | None = None) -> list[Path]:
    if field_relative_path:
        candidate = root / str(field_relative_path).replace("\\", "/").strip("/")
        return [candidate] if candidate.is_file() else []
    zero = root / "0"
    if not zero.is_dir():
        return []
    return sorted(
        path
        for path in zero.iterdir()
        if path.is_file() and not path.name.endswith(".bak") and path.name != "include"
    )


def normalize_dimensions(value: str) -> str | None:
    match = re.fullmatch(r"\s*\[\s*([^\]]+)\s*\]\s*", str(value))
    if not match:
        return None
    components = match.group(1).split()
    if len(components) != 7:
        return None
    return "[" + " ".join(components) + "]"


def field_dimensions(text: str) -> str | None:
    match = re.search(r"(?m)^\s*dimensions\s+(\[[^\]]+\])\s*;", text)
    return normalize_dimensions(match.group(1)) if match else None


def field_dimension_contract(root: Path, field_name: str, text: str) -> str | None:
    if _case_uses_fvdom(root) and (field_name == "IDefault" or re.fullmatch(r"I\d+", field_name)):
        return "[1 0 -3 0 0 0 0]"
    base_field = field_name.split(".", 1)[0]
    if case_solver(root) in SHALLOW_WATER_SOLVERS:
        return SHALLOW_WATER_FIELD_DIMENSIONS.get(base_field)
    if base_field == "alphat":
        if case_is_compressible(root) or "compressible::alphatWallFunction" in text:
            return "[1 -1 -1 0 0 0 0]"
        if "alphatJayatillekeWallFunction" in text:
            return "[0 2 -1 0 0 0 0]"
        return None
    if base_field == "alpha":
        return "[0 0 0 0 0 0 0]"
    if base_field in {"p", "p_rgh"}:
        family = pressure_dimension_family(root)
        if family == "dynamic":
            return "[1 -1 -2 0 0 0 0]"
        if family == "kinematic":
            return "[0 2 -2 0 0 0 0]"
        return None
    if base_field == "h":
        if case_uses_thermophysical_model(root):
            return "[0 2 -2 0 0 0 0]"
        return None
    return DIMENSION_CONTRACTS.get(base_field)


def case_solver(root: Path) -> str | None:
    control_dict = root / "system" / "controlDict"
    if not control_dict.is_file():
        return None
    match = re.search(r"(?m)^\s*application\s+([^;]+);", read_text(control_dict))
    return match.group(1).strip() if match else None


def case_is_compressible(root: Path) -> bool:
    solver = case_solver(root)
    if solver and solver.startswith("rho"):
        return True
    for path in (root / "constant").glob("thermophysicalProperties*"):
        if not path.is_file():
            continue
        text = read_text(path)
        if "thermoType" in text or "equationOfState" in text:
            return True
    return False


def case_uses_thermophysical_model(root: Path) -> bool:
    constant = root / "constant"
    if not constant.is_dir():
        return False
    return any(
        path.is_file() and re.search(r"\b(thermoType|equationOfState|energy)\b", read_text(path))
        for path in constant.glob("thermophysicalProperties*")
    )


def pressure_dimension_family(root: Path) -> str | None:
    solver = case_solver(root)
    if solver in DYNAMIC_PRESSURE_SOLVERS or (solver and solver.startswith("rho")):
        return "dynamic"
    if solver in KINEMATIC_PRESSURE_SOLVERS:
        return "kinematic"
    if case_is_compressible(root):
        return "dynamic"
    return None


def contract_source(root: Path, field_name: str) -> str:
    if _case_uses_fvdom(root) and (field_name == "IDefault" or re.fullmatch(r"I\d+", field_name)):
        return "fvDOM radiation intensity contract"
    base_field = field_name.split(".", 1)[0]
    if base_field == "alphat":
        return "compressible case context" if case_is_compressible(root) else "boundaryField patch type"
    if case_solver(root) in SHALLOW_WATER_SOLVERS and base_field in SHALLOW_WATER_FIELD_DIMENSIONS:
        return "shallowWaterFoam depth/discharge field contract"
    if base_field == "alpha":
        return "dimensionless phase-fraction contract"
    if base_field in {"p", "p_rgh"}:
        return "solver-family pressure contract"
    return "standard OpenFOAM field contract"


def _case_uses_fvdom(root: Path) -> bool:
    radiation = root / "constant" / "radiationProperties"
    if not radiation.is_file():
        return False
    return bool(re.search(r"\bradiationModel\s+fvDOM\s*;", read_text(radiation)))


def has_perfect_gas_thermo(root: Path) -> bool:
    constant = root / "constant"
    if not constant.is_dir():
        return False
    return any(
        path.is_file() and re.search(r"\bequationOfState\s+perfectGas\s*;", read_text(path))
        for path in constant.glob("thermophysicalProperties*")
    )


def uniform_scalar_internal_field(text: str) -> float | None:
    match = re.search(r"(?m)^\s*internalField\s+uniform\s+([^;\s]+)\s*;", text)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None
