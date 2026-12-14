"""Import compatibility of the services module."""

from __future__ import annotations

import importlib
import sys

import pytest

from custom_components.omada_open_api import services


def test_services_import_without_probatio(monkeypatch: pytest.MonkeyPatch) -> None:
    """The services module loads on Home Assistant releases without probatio.

    hacs.json declares Home Assistant 2026.1.0 as the minimum, and Home
    Assistant 2026.8 ships no ``probatio``; importing it there made the whole
    integration fail to set up.
    """
    monkeypatch.setitem(sys.modules, "probatio", None)
    try:
        fallback = importlib.reload(services).vol
    finally:
        monkeypatch.undo()
        importlib.reload(services)
    assert fallback is sys.modules["voluptuous"]
    assert services.vol is sys.modules["probatio"]
