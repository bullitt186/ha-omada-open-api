"""The Home Assistant minimum in hacs.json matches the tested release (ADR-0006)."""

from __future__ import annotations

import json
from pathlib import Path
import tomllib

from homeassistant.const import MAJOR_VERSION, MINOR_VERSION

ROOT = Path(__file__).parent.parent
HACS_JSON = ROOT / "hacs.json"


def test_hacs_minimum_is_the_tested_release() -> None:
    """hacs.json claims no Home Assistant release older than the one under test.

    The tests run against one pinned Home Assistant version; an older minimum
    in hacs.json would promise support nothing checks (1.12.1 needed 2026.10
    while hacs.json said 2026.1.0).
    """
    minimum = json.loads(HACS_JSON.read_text(encoding="utf-8"))["homeassistant"]
    assert minimum == f"{MAJOR_VERSION}.{MINOR_VERSION}.0"


def test_mutmut_copies_hacs_json() -> None:
    """Mutation testing runs the tests in mutants/, which needs hacs.json too."""
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert HACS_JSON.name in pyproject["tool"]["mutmut"].get("also_copy", [])
