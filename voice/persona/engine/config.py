"""The one object every path and limit comes from. Nothing here has a default path."""
import json
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Callable, Optional

DIALS = ("humor", "directness", "warmth", "initiative", "persistence", "detail", "casual")

Judge = Callable[[str], bool]


@dataclass(frozen=True)
class Config:
    enabled: bool = True
    traits_dir: Optional[Path] = None      # None: trait files are not checked
    readings_file: Optional[Path] = None   # None: nothing is remembered
    reactions_file: Optional[Path] = None  # None: no kind of joke is preferred
    moments_file: Optional[Path] = None    # None: no callbacks
    late_from: int = 1                     # hour the late window opens
    late_to: int = 6                       # hour it closes
    dry_remark: Optional[Judge] = None     # reply text -> True or False
    unasked_idea: Optional[Judge] = None   # reply text -> True or False


_TYPES = {"enabled": bool, "traits_dir": str, "readings_file": str, "reactions_file": str, "moments_file": str,
          "late_from": int, "late_to": int}


def load(path) -> Config:
    """Read a JSON config. Relative paths in it start at the file's own folder. Raises ValueError or OSError."""
    path = Path(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("config must be a JSON object")
    allowed = [f.name for f in fields(Config) if f.name in _TYPES]
    for key, value in raw.items():
        if key not in allowed:
            raise ValueError(f"unknown config key {key!r}, known: {', '.join(allowed)}")
        if type(value) is not _TYPES[key]:
            raise ValueError(f"config key {key!r} must be {_TYPES[key].__name__}")
    for key in ("late_from", "late_to"):
        if not 0 <= raw.get(key, 0) <= 24:
            raise ValueError(f"config key {key!r} must be an hour, 0 to 24")
    for key in ("traits_dir", "readings_file", "reactions_file", "moments_file"):
        if key in raw:
            raw[key] = path.parent / raw[key]
    return Config(**raw)
