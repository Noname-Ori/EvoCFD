from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from .common import read_text
from .foam_dict import find_named_block, primitive_entries, primitive_entry

UNIVERSAL_GAS_CONSTANT_BY_KMOL = 8314.46261815324
STANDARD_TEMPERATURE = 298.15


def perfect_gas_sensible_internal_energy_for_temperature(root: Path, temperature: float) -> float | None:
    thermo_path = root / "constant" / "thermophysicalProperties"
    if not thermo_path.is_file():
        return None
    thermo_text = read_text(thermo_path)
    thermo = find_named_block(thermo_text, "thermoType")
    if not thermo:
        return None
    thermo_entries = _inline_aware_entries(thermo.body)
    if thermo_entries.get("equationOfState") != "perfectGas":
        return None
    if thermo_entries.get("energy") != "sensibleInternalEnergy":
        return None
    contract = _hconst_perfect_gas_energy_contract(thermo_text)
    if contract is None:
        return None
    return _sensible_internal_energy_from_temperature(float(temperature), contract)


def perfect_gas_sensible_internal_energy_state(
    root: Path,
    *,
    include_values: bool = False,
) -> dict[str, Any] | None:
    thermo_path = root / "constant" / "thermophysicalProperties"
    t_path = root / "0" / "T"
    e_path = root / "0" / "e"
    if not thermo_path.is_file() or not t_path.is_file() or not e_path.is_file():
        return None
    thermo_text = read_text(thermo_path)
    thermo = find_named_block(thermo_text, "thermoType")
    if not thermo:
        return None
    thermo_entries = _inline_aware_entries(thermo.body)
    if thermo_entries.get("equationOfState") != "perfectGas":
        return None
    if thermo_entries.get("energy") != "sensibleInternalEnergy":
        return None
    contract = _hconst_perfect_gas_energy_contract(thermo_text)
    if contract is None:
        return None
    temperature_profile = _scalar_internal_field_profile(read_text(t_path), include_values=include_values)
    energy_profile = _scalar_internal_field_profile(read_text(e_path), include_values=include_values)
    if temperature_profile is None or energy_profile is None:
        return None
    expected_profile = _expected_energy_profile(temperature_profile, contract, include_values=include_values)
    return {
        "thermophysical_file": "constant/thermophysicalProperties",
        "temperature_field": "0/T",
        "energy_field": "0/e",
        "temperature": temperature_profile.get("value"),
        "energy": energy_profile.get("value"),
        "temperature_profile": _compact_profile(temperature_profile),
        "energy_profile": _compact_profile(energy_profile),
        "expected_energy_profile": _compact_profile(expected_profile),
        "cp": contract["cp"],
        "cv": contract["cv"],
        "gas_constant": contract["gas_constant"],
        "t_ref": contract["t_ref"],
        "h_ref": contract["h_ref"],
        "expected_energy": expected_profile.get("value"),
        "thermo_energy": "sensibleInternalEnergy",
        "equation_of_state": "perfectGas",
        "formula": "e = Cp*(T - Tref) + Href - R*T",
        **(
            {
                "temperature_values": temperature_profile.get("values"),
                "energy_values": energy_profile.get("values"),
                "recommended_energy_values": expected_profile.get("values"),
            }
            if include_values
            else {}
        ),
    }


def perfect_gas_sensible_internal_energy_mismatch(
    root: Path,
    *,
    relative_tolerance: float = 0.02,
    absolute_tolerance: float = 100.0,
    include_values: bool = False,
) -> dict[str, Any] | None:
    state = perfect_gas_sensible_internal_energy_state(root, include_values=True)
    if state is None:
        return None
    energy_profile = {
        **state["energy_profile"],
        **({"values": state["energy_values"]} if state.get("energy_values") is not None else {}),
    }
    expected_profile = {
        **state["expected_energy_profile"],
        **(
            {"values": state["recommended_energy_values"]}
            if state.get("recommended_energy_values") is not None
            else {}
        ),
    }
    comparison = _profile_mismatch(energy_profile, expected_profile)
    if comparison is None:
        return None
    mismatch = comparison["maximum_absolute_difference"]
    scale = max(comparison["maximum_expected_magnitude"], 1.0)
    tolerance = max(absolute_tolerance, scale * relative_tolerance)
    if mismatch <= tolerance:
        return None
    result = {
        **state,
        "current_energy": state.get("energy"),
        "recommended_energy": state.get("expected_energy"),
        "absolute_difference": mismatch,
        "maximum_absolute_difference": mismatch,
        "absolute_tolerance": tolerance,
        "relative_difference": mismatch / scale,
        "relative_tolerance": relative_tolerance,
        "comparison": comparison,
    }
    if not include_values:
        result.pop("temperature_values", None)
        result.pop("energy_values", None)
        result.pop("recommended_energy_values", None)
    return result


def _hconst_perfect_gas_energy_contract(text: str) -> dict[str, float] | None:
    thermo_type = find_named_block(text, "thermoType")
    if thermo_type and _inline_aware_entries(thermo_type.body).get("thermo") != "hConst":
        return None
    thermodynamics = find_named_block(text, "thermodynamics")
    if not thermodynamics:
        return None
    thermo_entries = _inline_aware_entries(thermodynamics.body)
    cp = _float_entry(thermo_entries.get("Cp"))
    if cp is None:
        return None
    t_ref = _float_entry(thermo_entries.get("Tref"))
    h_ref = _float_entry(thermo_entries.get("Href"))
    specie = find_named_block(text, "specie")
    if not specie:
        return None
    mol_weight = _float_entry(_inline_aware_entries(specie.body).get("molWeight"))
    if mol_weight is None or mol_weight <= 0:
        return None
    gas_constant = UNIVERSAL_GAS_CONSTANT_BY_KMOL / mol_weight
    cv = cp - gas_constant
    if cv <= 0:
        return None
    return {
        "cp": cp,
        "cv": cv,
        "gas_constant": gas_constant,
        "t_ref": t_ref if t_ref is not None else STANDARD_TEMPERATURE,
        "h_ref": h_ref if h_ref is not None else 0.0,
    }


def _inline_aware_entries(text: str) -> dict[str, str]:
    return primitive_entries(re.sub(r";\s*", ";\n", text))


def _float_entry(raw: str | None) -> float | None:
    if raw is None:
        return None
    value = raw.strip()
    if value.startswith("uniform "):
        value = value.split(None, 1)[1]
    try:
        return float(value)
    except ValueError:
        return None


def _uniform_scalar_internal_field(text: str) -> float | None:
    profile = _scalar_internal_field_profile(text)
    if profile is None:
        return None
    return profile.get("value")


def _uniform_value_from_nonuniform_scalar_list(text: str) -> float | None:
    profile = _scalar_internal_field_profile(text)
    if profile is None or profile["kind"] != "nonuniform":
        return None
    return profile.get("value")


def _scalar_internal_field_profile(text: str, *, include_values: bool = False) -> dict[str, Any] | None:
    value = primitive_entry(text, "internalField")
    if value:
        match = re.fullmatch(r"uniform\s+([^\s;]+)", value.strip())
        if match:
            try:
                number = float(match.group(1))
            except ValueError:
                return None
            return {
                "kind": "uniform",
                "count": 1,
                "value": number,
                "min": number,
                "max": number,
                "first": number,
                "last": number,
                **({"values": [number]} if include_values else {}),
            }
    return _nonuniform_scalar_list_profile(text, include_values=include_values)


def _nonuniform_scalar_list_profile(text: str, *, include_values: bool = False) -> dict[str, Any] | None:
    match = re.search(
        r"(?ms)^\s*internalField\s+nonuniform\s+List<scalar>\s+(\d+)\s*\(",
        text,
    )
    if not match:
        return None
    count = int(match.group(1))
    if count <= 0:
        return None
    values_text = text[match.end() :]
    tokens = re.findall(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", values_text)
    if len(tokens) < count:
        return None
    try:
        numbers = [float(item) for item in tokens[:count]]
    except ValueError:
        return None
    first = numbers[0]
    tolerance = max(1e-12, abs(first) * 1e-10)
    uniform_value = first if all(abs(item - first) <= tolerance for item in numbers[1:]) else None
    return {
        "kind": "nonuniform",
        "count": count,
        "value": uniform_value,
        "min": min(numbers),
        "max": max(numbers),
        "first": first,
        "last": numbers[-1],
        **({"values": numbers} if include_values else {}),
    }


def _expected_energy_profile(
    temperature_profile: dict[str, Any],
    contract: dict[str, float],
    *,
    include_values: bool = False,
) -> dict[str, Any]:
    def expected(t_value: float) -> float:
        return _sensible_internal_energy_from_temperature(t_value, contract)

    values = temperature_profile.get("values")
    if values is not None:
        expected_values = [expected(float(item)) for item in values]
        return _profile_from_values(expected_values, temperature_profile["kind"], include_values=include_values)
    if temperature_profile.get("value") is not None:
        number = expected(float(temperature_profile["value"]))
        return {
            "kind": "uniform",
            "count": 1,
            "value": number,
            "min": number,
            "max": number,
            "first": number,
            "last": number,
            **({"values": [number]} if include_values else {}),
        }
    first = expected(float(temperature_profile["first"]))
    last = expected(float(temperature_profile["last"]))
    low = min(expected(float(temperature_profile["min"])), expected(float(temperature_profile["max"])))
    high = max(expected(float(temperature_profile["min"])), expected(float(temperature_profile["max"])))
    return {
        "kind": temperature_profile["kind"],
        "count": temperature_profile["count"],
        "value": None,
        "min": low,
        "max": high,
        "first": first,
        "last": last,
    }


def _sensible_internal_energy_from_temperature(t_value: float, contract: dict[str, float]) -> float:
    return (
        contract["cp"] * (t_value - contract["t_ref"])
        + contract["h_ref"]
        - contract["gas_constant"] * t_value
    )


def _profile_from_values(values: list[float], kind: str, *, include_values: bool = False) -> dict[str, Any]:
    first = values[0]
    tolerance = max(1e-12, abs(first) * 1e-10)
    uniform_value = first if all(abs(item - first) <= tolerance for item in values[1:]) else None
    return {
        "kind": kind,
        "count": len(values),
        "value": uniform_value,
        "min": min(values),
        "max": max(values),
        "first": first,
        "last": values[-1],
        **({"values": values} if include_values else {}),
    }


def _compact_profile(profile: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in profile.items() if key != "values"}


def _profile_mismatch(current: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any] | None:
    current_values = current.get("values")
    expected_values = expected.get("values")
    if current.get("value") is not None and expected_values is not None:
        current_value = float(current["value"])
        differences = [abs(current_value - float(item)) for item in expected_values]
        expected_scale = max(abs(float(item)) for item in expected_values)
    elif current_values is not None and expected.get("value") is not None:
        expected_value = float(expected["value"])
        differences = [abs(float(item) - expected_value) for item in current_values]
        expected_scale = abs(expected_value)
    elif current_values is not None and expected_values is not None:
        if len(current_values) != len(expected_values):
            return None
        differences = [abs(float(left) - float(right)) for left, right in zip(current_values, expected_values)]
        expected_scale = max(abs(float(item)) for item in expected_values)
    elif current.get("value") is not None and expected.get("value") is not None:
        expected_value = float(expected["value"])
        differences = [abs(float(current["value"]) - expected_value)]
        expected_scale = abs(expected_value)
    else:
        return None
    return {
        "maximum_absolute_difference": max(differences),
        "maximum_expected_magnitude": expected_scale,
        "compared_value_count": len(differences),
    }
