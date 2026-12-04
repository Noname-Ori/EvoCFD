from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RANSModelContract:
    model: str
    family: str
    required_fields: frozenset[str]
    incompatible_fields: frozenset[str]
    transport_fields: frozenset[str]
    denominator_fields: frozenset[str]
    required_fvschemes_entries: frozenset[str]
    required_fvsolution_fields: frozenset[str]
    requires_wall_dist: bool = False


COMMON_RANS_MODEL_CONTRACTS: dict[str, RANSModelContract] = {
    # One-equation eddy-viscosity model.
    "spalartallmaras": RANSModelContract(
        model="SpalartAllmaras",
        family="SpalartAllmaras",
        required_fields=frozenset({"nuTilda", "nut"}),
        incompatible_fields=frozenset({"k", "epsilon", "omega", "R", "v2", "f"}),
        transport_fields=frozenset({"nuTilda"}),
        denominator_fields=frozenset(),
        required_fvschemes_entries=frozenset({"div(phi,nuTilda)"}),
        required_fvsolution_fields=frozenset({"nuTilda"}),
        requires_wall_dist=True,
    ),
    # Two-equation k-epsilon family.
    "kepsilon": RANSModelContract(
        model="kEpsilon",
        family="kEpsilon",
        required_fields=frozenset({"k", "epsilon", "nut"}),
        incompatible_fields=frozenset({"omega", "nuTilda", "R", "v2", "f"}),
        transport_fields=frozenset({"k", "epsilon"}),
        denominator_fields=frozenset({"epsilon"}),
        required_fvschemes_entries=frozenset({"div(phi,k)", "div(phi,epsilon)"}),
        required_fvsolution_fields=frozenset({"k", "epsilon"}),
    ),
    "rngkepsilon": RANSModelContract(
        model="RNGkEpsilon",
        family="kEpsilon",
        required_fields=frozenset({"k", "epsilon", "nut"}),
        incompatible_fields=frozenset({"omega", "nuTilda", "R", "v2", "f"}),
        transport_fields=frozenset({"k", "epsilon"}),
        denominator_fields=frozenset({"epsilon"}),
        required_fvschemes_entries=frozenset({"div(phi,k)", "div(phi,epsilon)"}),
        required_fvsolution_fields=frozenset({"k", "epsilon"}),
    ),
    "realizableke": RANSModelContract(
        model="realizableKE",
        family="kEpsilon",
        required_fields=frozenset({"k", "epsilon", "nut"}),
        incompatible_fields=frozenset({"omega", "nuTilda", "R", "v2", "f"}),
        transport_fields=frozenset({"k", "epsilon"}),
        denominator_fields=frozenset({"epsilon"}),
        required_fvschemes_entries=frozenset({"div(phi,k)", "div(phi,epsilon)"}),
        required_fvsolution_fields=frozenset({"k", "epsilon"}),
    ),
    "liencubicke": RANSModelContract(
        model="LienCubicKE",
        family="kEpsilon",
        required_fields=frozenset({"k", "epsilon", "nut"}),
        incompatible_fields=frozenset({"omega", "nuTilda", "R", "v2", "f"}),
        transport_fields=frozenset({"k", "epsilon"}),
        denominator_fields=frozenset({"epsilon"}),
        required_fvschemes_entries=frozenset({"div(phi,k)", "div(phi,epsilon)"}),
        required_fvsolution_fields=frozenset({"k", "epsilon"}),
    ),
    "lienleschziner": RANSModelContract(
        model="LienLeschziner",
        family="kEpsilon",
        required_fields=frozenset({"k", "epsilon", "nut"}),
        incompatible_fields=frozenset({"omega", "nuTilda", "R", "v2", "f"}),
        transport_fields=frozenset({"k", "epsilon"}),
        denominator_fields=frozenset({"epsilon"}),
        required_fvschemes_entries=frozenset({"div(phi,k)", "div(phi,epsilon)"}),
        required_fvsolution_fields=frozenset({"k", "epsilon"}),
    ),
    "laundersharmake": RANSModelContract(
        model="LaunderSharmaKE",
        family="lowRe-kEpsilon",
        required_fields=frozenset({"k", "epsilon", "nut"}),
        incompatible_fields=frozenset({"omega", "nuTilda", "R", "v2", "f"}),
        transport_fields=frozenset({"k", "epsilon"}),
        denominator_fields=frozenset({"epsilon"}),
        required_fvschemes_entries=frozenset({"div(phi,k)", "div(phi,epsilon)"}),
        required_fvsolution_fields=frozenset({"k", "epsilon"}),
    ),
    # Two-equation k-omega family.
    "komega": RANSModelContract(
        model="kOmega",
        family="kOmega",
        required_fields=frozenset({"k", "omega", "nut"}),
        incompatible_fields=frozenset({"epsilon", "nuTilda", "R", "v2", "f"}),
        transport_fields=frozenset({"k", "omega"}),
        denominator_fields=frozenset({"omega"}),
        required_fvschemes_entries=frozenset({"div(phi,k)", "div(phi,omega)"}),
        required_fvsolution_fields=frozenset({"k", "omega"}),
    ),
    "komegasst": RANSModelContract(
        model="kOmegaSST",
        family="kOmegaSST",
        required_fields=frozenset({"k", "omega", "nut"}),
        incompatible_fields=frozenset({"epsilon", "nuTilda", "R", "v2", "f"}),
        transport_fields=frozenset({"k", "omega"}),
        denominator_fields=frozenset({"omega"}),
        required_fvschemes_entries=frozenset({"div(phi,k)", "div(phi,omega)"}),
        required_fvsolution_fields=frozenset({"k", "omega"}),
        requires_wall_dist=True,
    ),
    "komegasstsas": RANSModelContract(
        model="kOmegaSSTSAS",
        family="kOmegaSST",
        required_fields=frozenset({"k", "omega", "nut"}),
        incompatible_fields=frozenset({"epsilon", "nuTilda", "R", "v2", "f"}),
        transport_fields=frozenset({"k", "omega"}),
        denominator_fields=frozenset({"omega"}),
        required_fvschemes_entries=frozenset({"div(phi,k)", "div(phi,omega)"}),
        required_fvsolution_fields=frozenset({"k", "omega"}),
        requires_wall_dist=True,
    ),
    # Additional common RANS families.
    "v2f": RANSModelContract(
        model="v2f",
        family="v2f",
        required_fields=frozenset({"k", "epsilon", "v2", "f", "nut"}),
        incompatible_fields=frozenset({"omega", "nuTilda", "R"}),
        transport_fields=frozenset({"k", "epsilon", "v2", "f"}),
        denominator_fields=frozenset({"epsilon"}),
        required_fvschemes_entries=frozenset({"div(phi,k)", "div(phi,epsilon)", "div(phi,v2)", "div(phi,f)"}),
        required_fvsolution_fields=frozenset({"k", "epsilon", "v2", "f"}),
        requires_wall_dist=True,
    ),
    "lrr": RANSModelContract(
        model="LRR",
        family="RSM",
        required_fields=frozenset({"R", "epsilon", "nut"}),
        incompatible_fields=frozenset({"k", "omega", "nuTilda", "v2", "f"}),
        transport_fields=frozenset({"R", "epsilon"}),
        denominator_fields=frozenset({"epsilon"}),
        required_fvschemes_entries=frozenset({"div(phi,R)", "div(phi,epsilon)"}),
        required_fvsolution_fields=frozenset({"R", "epsilon"}),
    ),
    "laundergibsonrstm": RANSModelContract(
        model="LaunderGibsonRSTM",
        family="RSM",
        required_fields=frozenset({"R", "epsilon", "nut"}),
        incompatible_fields=frozenset({"k", "omega", "nuTilda", "v2", "f"}),
        transport_fields=frozenset({"R", "epsilon"}),
        denominator_fields=frozenset({"epsilon"}),
        required_fvschemes_entries=frozenset({"div(phi,R)", "div(phi,epsilon)"}),
        required_fvsolution_fields=frozenset({"R", "epsilon"}),
    ),
}


MODEL_ALIASES = {
    "standardkepsilon": "kepsilon",
    "kespilon": "kepsilon",
    "realizablekepsilon": "realizableke",
    "spalartallmarasdns": "spalartallmaras",
}


def normalize_model_token(value: str | None) -> str | None:
    if not value:
        return None
    token = "".join(char for char in value if char.isalnum()).lower()
    return MODEL_ALIASES.get(token, token)


def rans_model_contract(value: str | None) -> RANSModelContract | None:
    token = normalize_model_token(value)
    if not token:
        return None
    contract = COMMON_RANS_MODEL_CONTRACTS.get(token)
    if contract:
        return contract
    if "sst" in token or "komega" in token:
        return COMMON_RANS_MODEL_CONTRACTS["komegasst" if "sst" in token else "komega"]
    if "spalart" in token or "nutilda" in token:
        return COMMON_RANS_MODEL_CONTRACTS["spalartallmaras"]
    if "v2f" in token:
        return COMMON_RANS_MODEL_CONTRACTS["v2f"]
    if "lrr" in token or "rstm" in token or "stress" in token:
        return COMMON_RANS_MODEL_CONTRACTS["lrr"]
    if "epsilon" in token or token.endswith("ke") or "kepsilon" in token:
        return COMMON_RANS_MODEL_CONTRACTS["kepsilon"]
    return None
