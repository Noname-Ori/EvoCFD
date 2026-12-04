"""Read-only installed assets and user-owned runtime directories."""
import os
from pathlib import Path

ASSET_ROOT = Path(__file__).resolve().parent / "_assets"


def asset_path(*parts: str) -> Path:
    return ASSET_ROOT.joinpath(*parts)


def workspace_root() -> Path:
    return Path(os.environ.get("EVOCFD_WORKSPACE", Path.cwd())).expanduser().resolve()
