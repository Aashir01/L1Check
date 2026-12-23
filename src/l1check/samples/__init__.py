"""Fictional presentations used by the demo, the "load an example" button and the tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent
NAMES = ("clean", "discrepant")


def load(name: str) -> dict[str, Any]:
    if name not in NAMES:
        raise KeyError(name)
    folder = ROOT / name
    spec: dict[str, Any] = json.loads((folder / "case.json").read_text())
    spec["credit_bytes"] = (folder / spec["credit"]).read_bytes()
    for d in spec["documents"]:
        d["bytes"] = (folder / d["file"]).read_bytes()
    return spec
