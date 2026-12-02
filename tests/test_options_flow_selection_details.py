"""Tests for the client and application selection steps of the options flow.

Expected behaviour comes from the README ("Clients to Track": all known clients
are listed, online clients first; the SSID filter narrows wireless clients and
always keeps wired ones; selected clients the controller no longer lists stay
selected and are shown by MAC address), the `strings.json` placeholders
(`client_count`, `selected_count`, `app_count`) and the Omada Open API client
fields (`mac`, `wireless`, `ssid`, `active`) and application field
(`applicationId`, an integer).
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.omada_open_api.config_flow import OmadaOptionsFlowHandler
from custom_components.omada_open_api.const import DOMAIN

HOME_ONLINE: dict[str, Any] = {
    "mac": "AA-00-00-00-00-01",
    "wireless": True,
    "ssid": "Home",
    "active": True,
}
IOT_OFFLINE: dict[str, Any] = {
    "mac": "AA-00-00-00-00-02",
    "wireless": True,
    "ssid": "IoT",
    "active": False,
}
WIRED_ONLINE: dict[str, Any] = {
    "mac": "AA-00-00-00-00-03",
    "wireless": False,
    "active": True,
}
GONE_MAC = "AA-00-00-00-00-99"

APPS = [
    {"applicationId": 7, "family": "Streaming"},
    {"applicationId": 3, "family": "Social"},
]


def _entry(
    hass: HomeAssistant, options: dict[str, Any], sites: list[str] | None = None
) -> MockConfigEntry:
    expires = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "api_url": "https://test.example.com",
            "omada_id": "omada",
            "client_id": "cid",
            "client_secret": "secret",
            "access_token": "token",
            "refresh_token": "refresh",
            "token_expires_at": expires.isoformat(),
            "selected_sites": sites if sites is not None else ["site_1", "site_2"],
        },
        options=options,
    )
    entry.add_to_hass(hass)
    return entry


def _patch_fetch(method: str, **kwargs: Any) -> Any:
    return patch.object(OmadaOptionsFlowHandler, method, AsyncMock(**kwargs))


def _no_api_client() -> Any:
    return patch.object(OmadaOptionsFlowHandler, "_ensure_api_client")


async def _open(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> Any:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


def _field(result: Any, key: str) -> tuple[Any, Any]:
    for marker, selector in result["data_schema"].schema.items():
        if str(marker) == key:
            return marker, selector
    raise AssertionError(f"{key} not in form")


def _option_values(result: Any, key: str) -> list[str]:
    _, selector = _field(result, key)
    return [option["value"] for option in selector.config["options"]]


def _suggested(result: Any, key: str) -> Any:
    marker, _ = _field(result, key)
    return marker.description["suggested_value"]


async def test_client_form_lists_every_client_online_first(
    hass: HomeAssistant,
) -> None:
    """All clients of all selected sites are offered, online ones first."""
    entry = _entry(hass, {"selected_clients": [HOME_ONLINE["mac"]]})
    fetch = AsyncMock(side_effect=[[IOT_OFFLINE], [HOME_ONLINE, WIRED_ONLINE]])

    with _no_api_client(), patch.object(OmadaOptionsFlowHandler, "_get_clients", fetch):
        result = await _open(hass, entry, "client_selection")

    assert result["type"] is FlowResultType.FORM
    assert [call.args[0] for call in fetch.await_args_list] == ["site_1", "site_2"]
    assert _option_values(result, "selected_clients") == [
        HOME_ONLINE["mac"],
        WIRED_ONLINE["mac"],
        IOT_OFFLINE["mac"],
    ]
    assert _option_values(result, "ssid_filter") == ["Home", "IoT"]
    assert _suggested(result, "selected_clients") == [HOME_ONLINE["mac"]]
    assert result["description_placeholders"] == {
        "client_count": "3",
        "selected_count": "1",
    }


async def test_client_form_keeps_selected_clients_the_controller_lost(
    hass: HomeAssistant,
) -> None:
    """A selected client missing from the list stays offered and selected."""
    entry = _entry(
        hass, {"selected_clients": [GONE_MAC, HOME_ONLINE["mac"]]}, sites=["site_1"]
    )

    with _no_api_client(), _patch_fetch("_get_clients", return_value=[HOME_ONLINE]):
        result = await _open(hass, entry, "client_selection")

    assert _option_values(result, "selected_clients") == [
        HOME_ONLINE["mac"],
        GONE_MAC,
    ]
    _, selector = _field(result, "selected_clients")
    assert GONE_MAC in selector.config["options"][1]["label"]
    assert sorted(_suggested(result, "selected_clients")) == sorted(
        [GONE_MAC, HOME_ONLINE["mac"]]
    )


async def test_client_form_shows_stored_mac_in_the_list_spelling(
    hass: HomeAssistant,
) -> None:
    """A MAC stored with colons is shown selected in the list's spelling."""
    stored = HOME_ONLINE["mac"].replace("-", ":").lower()
    entry = _entry(hass, {"selected_clients": [stored]}, sites=["site_1"])

    with _no_api_client(), _patch_fetch("_get_clients", return_value=[HOME_ONLINE]):
        result = await _open(hass, entry, "client_selection")

    assert _suggested(result, "selected_clients") == [HOME_ONLINE["mac"]]
    assert _option_values(result, "selected_clients") == [HOME_ONLINE["mac"]]


async def test_ssid_filter_narrows_wireless_and_keeps_hidden_selections(
    hass: HomeAssistant,
) -> None:
    """Filtering keeps wired clients and does not drop hidden selections."""
    entry = _entry(
        hass,
        {"selected_clients": [IOT_OFFLINE["mac"]], "other": "kept"},
        sites=["site_1"],
    )
    clients = [HOME_ONLINE, IOT_OFFLINE, WIRED_ONLINE]

    with _no_api_client(), _patch_fetch("_get_clients", return_value=clients):
        result = await _open(hass, entry, "client_selection")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {"ssid_filter": ["Home"], "selected_clients": [IOT_OFFLINE["mac"]]},
        )
        assert result["type"] is FlowResultType.FORM
        assert _option_values(result, "selected_clients") == [
            HOME_ONLINE["mac"],
            WIRED_ONLINE["mac"],
        ]
        assert _suggested(result, "selected_clients") == []
        assert result["description_placeholders"] == {
            "client_count": "2",
            "selected_count": "1",
        }
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {"ssid_filter": ["Home"], "selected_clients": [WIRED_ONLINE["mac"]]},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert dict(entry.options) == {
        "selected_clients": [IOT_OFFLINE["mac"], WIRED_ONLINE["mac"]],
        "other": "kept",
    }


async def test_clearing_the_client_selection_saves_none(
    hass: HomeAssistant,
) -> None:
    """Submitting an empty selection removes every tracked client."""
    entry = _entry(hass, {"selected_clients": [HOME_ONLINE["mac"]]}, sites=["s"])

    with _no_api_client(), _patch_fetch("_get_clients", return_value=[HOME_ONLINE]):
        result = await _open(hass, entry, "client_selection")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["selected_clients"] == []


async def test_client_fetch_error_shows_cannot_connect(hass: HomeAssistant) -> None:
    """A failing client list keeps the form open with cannot_connect."""
    entry = _entry(hass, {"selected_clients": [GONE_MAC]})

    with _no_api_client(), _patch_fetch("_get_clients", side_effect=RuntimeError):
        result = await _open(hass, entry, "client_selection")

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert _option_values(result, "selected_clients") == [GONE_MAC]


async def test_no_clients_keeps_options_unchanged(hass: HomeAssistant) -> None:
    """Without any client there is nothing to choose; options stay as they are."""
    entry = _entry(hass, {"other": "kept"})

    with _no_api_client(), _patch_fetch("_get_clients", return_value=[]):
        result = await _open(hass, entry, "client_selection")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert dict(entry.options) == {"other": "kept"}


async def test_application_form_offers_ids_of_the_first_site(
    hass: HomeAssistant,
) -> None:
    """Applications come from the first selected site, offered by their ID."""
    entry = _entry(hass, {"selected_applications": ["7"]})
    fetch = AsyncMock(return_value=APPS)

    with (
        _no_api_client(),
        patch.object(OmadaOptionsFlowHandler, "_get_applications", fetch),
    ):
        result = await _open(hass, entry, "application_selection")

    fetch.assert_awaited_once_with("site_1")
    assert sorted(_option_values(result, "selected_applications")) == ["3", "7"]
    assert _suggested(result, "selected_applications") == ["7"]
    assert result["description_placeholders"] == {
        "app_count": "2",
        "selected_count": "1",
    }


async def test_application_selection_is_saved_next_to_other_options(
    hass: HomeAssistant,
) -> None:
    """Saving stores the chosen application IDs and keeps other options."""
    entry = _entry(hass, {"selected_applications": ["7"], "other": "kept"})

    with _no_api_client(), _patch_fetch("_get_applications", return_value=APPS):
        result = await _open(hass, entry, "application_selection")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"selected_applications": ["3"]}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert dict(entry.options) == {"selected_applications": ["3"], "other": "kept"}


@pytest.mark.parametrize(
    ("fetch", "expected"),
    [
        ({"side_effect": RuntimeError}, FlowResultType.FORM),
        ({"return_value": []}, FlowResultType.CREATE_ENTRY),
    ],
)
async def test_application_fetch_failure_or_empty_list(
    hass: HomeAssistant, fetch: dict[str, Any], expected: FlowResultType
) -> None:
    """A failure keeps the form with cannot_connect; no apps keeps options."""
    entry = _entry(hass, {"other": "kept"})

    with _no_api_client(), _patch_fetch("_get_applications", **fetch):
        result = await _open(hass, entry, "application_selection")

    assert result["type"] is expected
    if expected is FlowResultType.FORM:
        assert result["errors"] == {"base": "cannot_connect"}
    assert dict(entry.options) == {"other": "kept"}
