"""Tests for the details of the initial setup flow.

Expected behaviour comes from the README's configuration table (controller
types, regions, controller URL with protocol, TLS verification enabled by
default for local controllers, optional client and application selection),
the `strings.json` step placeholders and error keys, and the Omada Open API
client and application fields.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.omada_open_api.api import OmadaApiError
from custom_components.omada_open_api.config_flow import OmadaConfigFlow
from custom_components.omada_open_api.const import DOMAIN

EU_CLOUD_URL = "https://euw1-omada-northbound.tplinkcloud.com"
SITES = [
    {"siteId": "site_a", "name": "Home"},
    {"siteId": "site_b", "name": "Office"},
]
HOME: dict[str, Any] = {
    "mac": "AA-00-00-00-00-01",
    "wireless": True,
    "ssid": "Home",
    "active": False,
}
IOT: dict[str, Any] = {
    "mac": "AA-00-00-00-00-02",
    "wireless": True,
    "ssid": "IoT",
    "active": True,
}
WIRED: dict[str, Any] = {"mac": "AA-00-00-00-00-03", "wireless": False, "active": True}
APPS = [{"applicationId": 7, "family": "Streaming"}]
CREDENTIALS = {"omada_id": "omada_1", "client_id": "cid", "client_secret": "secret"}


@pytest.fixture(autouse=True)
def _no_setup() -> Any:
    with patch("custom_components.omada_open_api.async_setup_entry", return_value=True):
        yield


def _patch_auth(side_effect: Any = None) -> Any:
    async def _grant(flow: OmadaConfigFlow, *_args: Any) -> None:
        expires = dt.datetime.now(dt.UTC) + dt.timedelta(hours=2)
        await flow._async_store_tokens("access", "refresh", expires.isoformat())

    return patch.object(
        OmadaConfigFlow,
        "_authenticate",
        autospec=True,
        side_effect=side_effect if side_effect is not None else _grant,
    )


def _patch(method: str, **kwargs: Any) -> Any:
    return patch.object(OmadaConfigFlow, method, AsyncMock(**kwargs))


def _defaults(result: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for marker in result["data_schema"].schema:
        default = marker.default
        out[str(marker)] = default() if callable(default) else default
    return out


def _values(result: Any, key: str) -> list[str]:
    for marker, selector in result["data_schema"].schema.items():
        if str(marker) == key:
            return [
                option if isinstance(option, str) else option["value"]
                for option in selector.config["options"]
            ]
    raise AssertionError(f"{key} not in form")


async def _start(hass: HomeAssistant, controller_type: str) -> Any:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"controller_type": controller_type}
    )


async def _to_sites(hass: HomeAssistant) -> Any:
    result = await _start(hass, "cloud")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"region": "eu"}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )


async def test_user_step_offers_three_controller_types(hass: HomeAssistant) -> None:
    """The first step offers local, cloud and Fusion, local preselected."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )

    assert result["step_id"] == "user"
    assert _defaults(result) == {"controller_type": "local"}
    assert sorted(_values(result, "controller_type")) == ["cloud", "fusion", "local"]


async def test_local_step_verifies_tls_by_default(hass: HomeAssistant) -> None:
    """The local URL form suggests https:// and verifies TLS by default."""
    result = await _start(hass, "local")

    assert result["step_id"] == "local"
    assert _defaults(result)["verify_ssl"] is True
    markers = {str(marker): marker for marker in result["data_schema"].schema}
    assert markers["api_url"].description == {"suggested_value": "https://"}


async def test_local_url_without_scheme_is_rejected_on_the_field(
    hass: HomeAssistant,
) -> None:
    """A URL without http(s):// shows invalid_url on the URL field."""
    result = await _start(hass, "local")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"api_url": "omada.example:8043", "verify_ssl": True}
    )

    assert result["step_id"] == "local"
    assert result["errors"] == {"api_url": "invalid_url"}


async def test_local_url_is_stored_without_trailing_slash(
    hass: HomeAssistant,
) -> None:
    """The local URL loses its trailing slash; the TLS choice is kept."""
    result = await _start(hass, "local")
    with (
        _patch_auth() as auth,
        _patch("_get_sites", return_value=SITES[:1]),
        _patch("_get_clients", return_value=[]),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"api_url": "https://omada.example:8043/", "verify_ssl": False},
        )
        assert result["step_id"] == "credentials"
        assert result["description_placeholders"] == {
            "controller_info": "URL: https://omada.example:8043"
        }
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], CREDENTIALS
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selected_sites": ["site_a"]}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["api_url"] == "https://omada.example:8043"
    assert result["data"]["verify_ssl"] is False
    assert auth.call_args.args[1:] == (
        "https://omada.example:8043",
        "omada_1",
        "cid",
        "secret",
    )


async def test_cloud_credentials_name_the_region(hass: HomeAssistant) -> None:
    """The credentials step of a cloud setup names the chosen region."""
    result = await _start(hass, "cloud")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"region": "eu"}
    )

    assert result["step_id"] == "credentials"
    assert result["description_placeholders"] == {"controller_info": "Region: Europe"}


@pytest.mark.parametrize(
    ("auth_error", "sites", "key"),
    [
        (TimeoutError(), SITES, "timeout"),
        (OmadaApiError("rejected", http_status=401), SITES, "invalid_auth"),
        (OmadaApiError("server", http_status=500), SITES, "cannot_connect"),
        (RuntimeError("boom"), SITES, "unknown"),
        (None, [], "no_sites"),
    ],
)
async def test_credential_errors_keep_the_form(
    hass: HomeAssistant, auth_error: Any, sites: Any, key: str
) -> None:
    """A failed check or a controller without sites shows the error key."""
    with _patch_auth(side_effect=auth_error), _patch("_get_sites", return_value=sites):
        result = await _to_sites(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": key}


async def test_second_setup_of_the_same_controller_aborts(
    hass: HomeAssistant,
) -> None:
    """An Omada ID that is already set up aborts as already_configured."""
    MockConfigEntry(domain=DOMAIN, unique_id="omada_1", data={}).add_to_hass(hass)

    with _patch_auth(), _patch("_get_sites", return_value=SITES):
        result = await _to_sites(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_full_cloud_setup_stores_connection_and_selection(
    hass: HomeAssistant,
) -> None:
    """A complete cloud setup stores the region URL, tokens and choices."""
    with (
        _patch_auth(),
        _patch("_get_sites", return_value=SITES),
        _patch("_get_clients", side_effect=[[HOME], [IOT, WIRED]]) as clients,
        _patch("_get_applications", return_value=APPS) as apps,
    ):
        result = await _to_sites(hass)
        assert result["step_id"] == "sites"
        assert sorted(_values(result, "selected_sites")) == ["site_a", "site_b"]
        assert result["description_placeholders"] == {"site_count": "2"}

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selected_sites": ["site_b", "site_a"]}
        )
        assert result["step_id"] == "ssid_filter"
        assert _values(result, "ssid_filter") == ["Home", "IoT"]
        assert _defaults(result) == {"ssid_filter": []}
        assert result["description_placeholders"] == {
            "ssid_count": "2",
            "client_count": "3",
        }
        assert [c.args[0] for c in clients.await_args_list] == ["site_b", "site_a"]

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"ssid_filter": ["Home"]}
        )
        assert result["step_id"] == "clients"
        assert _values(result, "selected_clients") == [WIRED["mac"], HOME["mac"]]
        assert _defaults(result) == {"selected_clients": []}
        assert result["description_placeholders"] == {"client_count": "2"}

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selected_clients": [HOME["mac"]]}
        )
        assert result["step_id"] == "applications"
        assert _values(result, "selected_applications") == ["7"]
        assert result["description_placeholders"] == {"app_count": "1"}
        apps.assert_awaited_once_with("site_b")

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selected_applications": ["7"]}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = dict(result["data"])
    expires = dt.datetime.fromisoformat(data.pop("token_expires_at"))
    assert expires > dt.datetime.now(dt.UTC)
    assert data == {
        "controller_type": "cloud",
        "auth_mode": "openapi",
        "api_url": EU_CLOUD_URL,
        "omada_id": "omada_1",
        "client_id": "cid",
        "client_secret": "secret",
        "access_token": "access",
        "refresh_token": "refresh",
        "selected_sites": ["site_b", "site_a"],
        "verify_ssl": True,
    }
    assert result["options"] == {
        "selected_clients": [HOME["mac"]],
        "selected_applications": ["7"],
    }


@pytest.mark.parametrize(
    "clients",
    [
        {"return_value": [WIRED]},
        {"side_effect": RuntimeError("down")},
    ],
)
async def test_ssid_step_is_skipped_without_wireless_clients(
    hass: HomeAssistant, clients: dict[str, Any]
) -> None:
    """No SSID to choose (or no client list) skips the SSID filter."""
    with (
        _patch_auth(),
        _patch("_get_sites", return_value=SITES),
        _patch("_get_clients", **clients),
        _patch("_get_applications", return_value=[]),
    ):
        result = await _to_sites(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selected_sites": ["site_a"]}
        )

    if "return_value" in clients:
        assert result["step_id"] == "clients"
        assert _values(result, "selected_clients") == [WIRED["mac"]]
    else:
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["options"] == {
            "selected_clients": [],
            "selected_applications": [],
        }


@pytest.mark.parametrize(
    "apps", [{"return_value": []}, {"side_effect": RuntimeError("down")}]
)
async def test_setup_finishes_without_applications(
    hass: HomeAssistant, apps: dict[str, Any]
) -> None:
    """Without applications the entry is created with the chosen clients."""
    with (
        _patch_auth(),
        _patch("_get_sites", return_value=SITES),
        _patch("_get_clients", return_value=[WIRED]),
        _patch("_get_applications", **apps),
    ):
        result = await _to_sites(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selected_sites": ["site_a"]}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selected_clients": [WIRED["mac"]]}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {
        "selected_clients": [WIRED["mac"]],
        "selected_applications": [],
    }


def _patch_fusion(controller_id: Any) -> Any:
    kwargs = (
        {"side_effect": controller_id}
        if isinstance(controller_id, BaseException)
        else {"return_value": controller_id}
    )
    return patch(
        "custom_components.omada_open_api.config_flow.async_get_controller_id",
        AsyncMock(**kwargs),
    )


def _patch_web_login() -> Any:
    return patch(
        "custom_components.omada_open_api.config_flow.WebSessionAuth.authenticate",
        AsyncMock(),
    )


async def test_fusion_form_suggests_https_and_names_an_example(
    hass: HomeAssistant,
) -> None:
    """The Fusion form suggests https:// and shows an https example URL."""
    result = await _start(hass, "fusion")

    assert result["step_id"] == "fusion"
    markers = {str(marker): marker for marker in result["data_schema"].schema}
    assert set(markers) == {"api_url", "username", "password"}
    assert markers["api_url"].description == {"suggested_value": "https://"}
    placeholders = result["description_placeholders"]
    assert list(placeholders) == ["example_url"]
    assert placeholders["example_url"].startswith("https://")


async def test_fusion_url_is_stripped_and_http_accepted(hass: HomeAssistant) -> None:
    """A plain http:// URL is accepted and used without its trailing slash."""
    result = await _start(hass, "fusion")
    with (
        _patch_fusion("cid_1") as controller_id,
        _patch_web_login(),
        patch.object(OmadaConfigFlow, "_get_fusion_session"),
        _patch("_get_sites", return_value=SITES[:1]),
        _patch("_get_clients", return_value=[]),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"api_url": "http://gateway.example/", "username": "u", "password": "p"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert controller_id.await_args.args[1] == "http://gateway.example"
    assert result["data"]["api_url"] == "http://gateway.example"
    assert result["data"]["selected_sites"] == ["site_a"]


@pytest.mark.parametrize(
    ("error", "key"), [(TimeoutError(), "timeout"), (RuntimeError("x"), "unknown")]
)
async def test_fusion_errors_keep_the_form(
    hass: HomeAssistant, error: BaseException, key: str
) -> None:
    """A failed gateway check shows the error key on the Fusion form."""
    result = await _start(hass, "fusion")
    with _patch_fusion(error), patch.object(OmadaConfigFlow, "_get_fusion_session"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"api_url": "https://gateway.example", "username": "u", "password": "p"},
        )

    assert result["step_id"] == "fusion"
    assert result["errors"] == {"base": key}
