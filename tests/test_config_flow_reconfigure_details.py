"""Tests for the details of the reconfigure flow.

The reconfigure form starts from the saved entry, so the user only changes
what differs; a successful run replaces the connection data and the site
selection while keeping the entry. Expected values come from the README's
configuration table (controller types, regions, TLS verification for local
controllers only), the `strings.json` error keys and the Omada cloud
northbound endpoints per region.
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
TOKENS = ("new_access", "new_refresh")


@pytest.fixture
def mock_setup_entry() -> Any:
    """Keep the reconfigured entry from setting up for real."""
    with patch(
        "custom_components.omada_open_api.async_setup_entry", return_value=True
    ) as mock:
        yield mock


def _entry(hass: HomeAssistant, **data: Any) -> MockConfigEntry:
    base = {
        "controller_type": "cloud",
        "region": "eu",
        "api_url": EU_CLOUD_URL,
        "omada_id": "old_omada",
        "client_id": "old_client",
        "client_secret": "old_secret",
        "access_token": "old_access",
        "refresh_token": "old_refresh",
        "token_expires_at": "2000-01-01T00:00:00+00:00",
        "selected_sites": ["site_a", "site_gone"],
    }
    base.update(data)
    entry = MockConfigEntry(domain=DOMAIN, data=base, entry_id="reconf")
    entry.add_to_hass(hass)
    return entry


def _patch_auth(side_effect: Any = None) -> Any:
    async def _grant(flow: OmadaConfigFlow, *_args: Any) -> None:
        expires = dt.datetime.now(dt.UTC) + dt.timedelta(hours=2)
        await flow._async_store_tokens(*TOKENS, expires.isoformat())

    return patch.object(
        OmadaConfigFlow,
        "_authenticate",
        autospec=True,
        side_effect=side_effect if side_effect is not None else _grant,
    )


def _patch_sites(sites: Any) -> Any:
    kwargs = (
        {"side_effect": sites}
        if isinstance(sites, BaseException)
        else {"return_value": sites}
    )
    return patch.object(OmadaConfigFlow, "_get_sites", AsyncMock(**kwargs))


def _defaults(result: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for marker in result["data_schema"].schema:
        default = marker.default
        out[str(marker)] = default() if callable(default) else default
    return out


async def test_cloud_form_starts_from_saved_entry(hass: HomeAssistant) -> None:
    """A cloud entry offers its region and IDs; there is no TLS toggle."""
    entry = _entry(hass)

    result = await entry.start_reconfigure_flow(hass)

    assert result["step_id"] == "reconfigure"
    defaults = _defaults(result)
    assert defaults["controller_type"] == "cloud"
    assert defaults["region"] == "eu"
    assert defaults["api_url"] == ""
    assert defaults["omada_id"] == "old_omada"
    assert defaults["client_id"] == "old_client"
    assert "verify_ssl" not in defaults


async def test_local_form_offers_url_and_tls_toggle(hass: HomeAssistant) -> None:
    """A local entry offers its URL and its TLS verification setting."""
    entry = _entry(
        hass,
        controller_type="local",
        api_url="https://omada.example:8043",
        verify_ssl=True,
    )
    del_region = dict(entry.data)
    del_region.pop("region")
    hass.config_entries.async_update_entry(entry, data=del_region)

    result = await entry.start_reconfigure_flow(hass)

    defaults = _defaults(result)
    assert defaults["controller_type"] == "local"
    assert defaults["api_url"] == "https://omada.example:8043"
    assert defaults["region"] == "us"
    assert defaults["verify_ssl"] is True


async def test_cloud_reconfigure_replaces_connection_data(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """A cloud run stores the region URL, new IDs, new tokens and sites."""
    entry = _entry(hass, region="us")

    with _patch_auth(), _patch_sites(SITES):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "controller_type": "cloud",
                "region": "eu",
                "omada_id": "new_omada",
                "client_id": "new_client",
                "client_secret": "new_secret",
            },
        )
        assert result["step_id"] == "reconfigure_sites"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selected_sites": ["site_b"]}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    data = dict(entry.data)
    expires = dt.datetime.fromisoformat(data.pop("token_expires_at"))
    assert expires > dt.datetime.now(dt.UTC) + dt.timedelta(minutes=110)
    assert data == {
        "controller_type": "cloud",
        "region": "eu",
        "api_url": EU_CLOUD_URL,
        "omada_id": "new_omada",
        "client_id": "new_client",
        "client_secret": "new_secret",
        "access_token": "new_access",
        "refresh_token": "new_refresh",
        "selected_sites": ["site_b"],
        "verify_ssl": True,
    }


async def test_local_reconfigure_strips_trailing_slash_and_keeps_tls_choice(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """A local URL is stored without its trailing slash, TLS off as chosen."""
    entry = _entry(hass, controller_type="local", api_url="https://old.example")

    with _patch_auth() as auth, _patch_sites(SITES):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "controller_type": "local",
                "api_url": "https://new.example:8043/",
                "omada_id": "new_omada",
                "client_id": "new_client",
                "client_secret": "new_secret",
                "verify_ssl": False,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selected_sites": ["site_a"]}
        )

    assert result["reason"] == "reconfigure_successful"
    assert entry.data["api_url"] == "https://new.example:8043"
    assert entry.data["controller_type"] == "local"
    assert entry.data["verify_ssl"] is False
    args = auth.call_args.args
    assert args[1:] == (
        "https://new.example:8043",
        "new_omada",
        "new_client",
        "new_secret",
    )


@pytest.mark.parametrize("url", ["", "omada.example:8043", "ftp://omada.example"])
async def test_local_reconfigure_rejects_url_without_http_scheme(
    hass: HomeAssistant, url: str
) -> None:
    """Only http:// and https:// URLs are accepted for a local controller."""
    entry = _entry(hass, controller_type="local", api_url="https://old.example")

    with _patch_auth() as auth:
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "controller_type": "local",
                "api_url": url,
                "omada_id": "o",
                "client_id": "c",
                "client_secret": "s",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "invalid_url"}
    auth.assert_not_called()


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (TimeoutError(), "timeout"),
        (OmadaApiError("rejected", http_status=401), "invalid_auth"),
        (OmadaApiError("server", http_status=500), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_reconfigure_credential_errors_show_form_again(
    hass: HomeAssistant, error: BaseException, key: str
) -> None:
    """A failed credential check shows the form again with the error key."""
    entry = _entry(hass)

    with _patch_auth(side_effect=error):
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "controller_type": "cloud",
                "region": "eu",
                "omada_id": "o",
                "client_id": "c",
                "client_secret": "s",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": key}
    assert entry.data["omada_id"] == "old_omada"


async def _reach_site_step(hass: HomeAssistant, entry: MockConfigEntry) -> Any:
    result = await entry.start_reconfigure_flow(hass)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "controller_type": "cloud",
            "region": "eu",
            "omada_id": "o",
            "client_id": "c",
            "client_secret": "s",
        },
    )


async def test_site_step_preselects_only_sites_that_still_exist(
    hass: HomeAssistant,
) -> None:
    """Saved sites that the controller no longer has are not preselected."""
    entry = _entry(hass)

    with _patch_auth(), _patch_sites(SITES):
        result = await _reach_site_step(hass, entry)

    assert result["step_id"] == "reconfigure_sites"
    assert _defaults(result) == {"selected_sites": ["site_a"]}
    assert result["description_placeholders"] == {"site_count": "2"}
    validator = result["data_schema"].schema[next(iter(result["data_schema"].schema))]
    assert validator.options == {"site_a": "Home", "site_b": "Office"}


async def test_site_step_requires_a_site(hass: HomeAssistant) -> None:
    """Submitting no site shows the no_sites error and changes nothing."""
    entry = _entry(hass)

    with _patch_auth(), _patch_sites(SITES):
        result = await _reach_site_step(hass, entry)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"selected_sites": []}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_sites"}
    assert entry.data["omada_id"] == "old_omada"


@pytest.mark.parametrize(
    ("sites", "reason"),
    [(RuntimeError("down"), "cannot_connect"), ([], "no_sites")],
)
async def test_site_step_aborts_without_sites(
    hass: HomeAssistant, sites: Any, reason: str
) -> None:
    """Without a site list the reconfiguration aborts with the reason."""
    entry = _entry(hass)

    with _patch_auth(), _patch_sites(sites):
        result = await _reach_site_step(hass, entry)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
