"""Tests for the script that starts Home Assistant against the mock controller."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .conftest import SAMPLE_CLIENT_WIRED, SAMPLE_CLIENT_WIRELESS
from .run_home_assistant import describe, problems, write_config


def test_write_config(tmp_path: Path) -> None:
    write_config(tmp_path, "http://127.0.0.1:1", 2)
    link = tmp_path / "custom_components" / "omada_open_api"
    assert (link / "manifest.json").is_file()
    assert "server_port: 2\n" in (tmp_path / "configuration.yaml").read_text()
    stored = json.loads((tmp_path / ".storage/core.config_entries").read_text())
    (entry,) = stored["data"]["entries"]
    assert entry["data"]["api_url"] == "http://127.0.0.1:1"
    assert entry["options"]["selected_clients"] == [
        SAMPLE_CLIENT_WIRELESS["mac"],
        SAMPLE_CLIENT_WIRED["mac"],
    ]


def test_describe_groups_entities_by_device() -> None:
    def entity(name: str, device: str | None, **extra: Any) -> dict[str, Any]:
        return {
            "entity_id": name,
            "device_id": device,
            "platform": "omada_open_api",
            "disabled_by": None,
            **extra,
        }

    lines = describe(
        [
            {
                "id": "d1",
                "name": "Site",
                "model": "Omada Site",
                "config_entries": ["mock_controller"],
            },
            {"id": "d2", "name": "Sun", "model": None, "config_entries": ["sun"]},
        ],
        [
            entity("switch.b", "d1"),
            entity("sensor.a", "d1", disabled_by="integration"),
            entity("button.c", None),
            entity("sun.sun", None, platform="sun"),
        ],
        [{"entity_id": "switch.b", "state": "on"}],
    )
    assert lines == [
        "Site (Omada Site): 2 entities",
        "  sensor.a = disabled by integration",
        "  switch.b = on",
        "NO DEVICE: 1 entities",
        "  button.c = no state",
    ]
    assert describe([], [], []) == []


def test_problems_are_errors_and_warnings_of_the_integration() -> None:
    error = "2026-01-01 00:00:00.000 ERROR (MainThread) [homeassistant.core] Boom"
    warning = (
        "2026-01-01 00:00:00.000 WARNING (MainThread) "
        "[custom_components.omada_open_api.coordinator] Failed to fetch SSIDs"
    )
    log = [
        error,
        warning,
        (
            "2026-01-01 00:00:00.000 WARNING (MainThread) [homeassistant.loader] "
            "We found a custom integration omada_open_api"
        ),
        "2026-01-01 00:00:00.000 WARNING (MainThread) [homeassistant.core] Other",
        "2026-01-01 00:00:00.000 INFO (MainThread) [custom_components.omada_open_api]",
        (
            "2026-01-01 00:00:00.000 ERROR (ImportExecutor_0) "
            "[homeassistant.components.camera.img_util] Error loading libturbojpeg; x"
        ),
    ]
    assert problems("\n".join(log)) == [error, warning]
