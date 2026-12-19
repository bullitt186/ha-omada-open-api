"""Blocked clients on controllers that only have the v1 clients endpoint (#247).

The v1 clients endpoint lists online clients only and has no ``scope``, so a
blocked client drops out of the client list. On those controllers the client
coordinator also reads the site's known clients
(``GET /openapi/v1/{omadacId}/sites/{siteId}/insight/clients``, "Get known
clients list" in the Omada Open API), whose ``KnownClientVO`` rows carry a
``block`` field for online and offline clients.

Expected values come from the Open API specification of that operation: query
parameters ``page`` (from 1) and ``pageSize`` (1-1000), the result grid
``data``/``totalRows``, and the ``KnownClientVO`` fields ``mac``, ``name``,
``block``, ``lastSeen``, ``wireless`` and ``guest``. The specification has no
block filter, so blocked rows are picked by their ``block`` field.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.omada_open_api.api import OmadaApiClient, OmadaApiError
from custom_components.omada_open_api.coordinator import OmadaClientCoordinator
from custom_components.omada_open_api.switch import OmadaClientBlockSwitch

from .conftest import TEST_SITE_ID, TEST_SITE_NAME

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

KNOWN_CLIENTS_URL = (
    "https://controller.local/openapi/v1/controller-id/sites/site-id/insight/clients"
)

BLOCKED_MAC = "AA-BB-CC-00-00-01"
ONLINE_MAC = "AA-BB-CC-00-00-02"
UNBLOCKED_OFFLINE_MAC = "AA-BB-CC-00-00-03"
UNTRACKED_MAC = "AA-BB-CC-00-00-09"


def _known(mac: str, name: str, *, block: bool) -> dict[str, Any]:
    """Return a KnownClientVO row as the Open API specification describes it."""
    return {
        "mac": mac,
        "name": name,
        "block": block,
        "lastSeen": 1_793_828_100_000,
        "wireless": True,
        "guest": False,
    }


ONLINE_CLIENT = {"mac": ONLINE_MAC, "name": "Online laptop", "active": True}


# --- API -------------------------------------------------------------------


def _api_client(side_effect: list[Any]) -> OmadaApiClient:
    client = OmadaApiClient.__new__(OmadaApiClient)
    client._api_url = "https://controller.local"
    client._omada_id = "controller-id"
    client._use_v1_clients = False
    client._authenticated_request = AsyncMock(side_effect=side_effect)
    return client


async def test_get_known_clients_reads_the_known_clients_list() -> None:
    """Known clients come from insight/clients with documented parameters only."""
    row = _known(BLOCKED_MAC, "Blocked tablet", block=True)
    client = _api_client([{"errorCode": 0, "result": {"totalRows": 1, "data": [row]}}])

    assert await client.get_known_clients("site-id") == [row]

    call = client._authenticated_request.await_args_list[0]
    assert call.args == ("get", KNOWN_CLIENTS_URL)
    assert call.kwargs["params"] == {"page": 1, "pageSize": 1000}


async def test_get_known_clients_reads_every_page() -> None:
    """All pages are requested until totalRows rows have been read."""
    first = _known(BLOCKED_MAC, "Blocked tablet", block=True)
    second = _known(UNBLOCKED_OFFLINE_MAC, "Old phone", block=False)
    client = _api_client(
        [
            {"errorCode": 0, "result": {"totalRows": 2, "data": [first]}},
            {"errorCode": 0, "result": {"totalRows": 2, "data": [second]}},
        ]
    )

    assert await client.get_known_clients("site-id", page_size=1) == [first, second]
    pages = [
        c.kwargs["params"]["page"]
        for c in client._authenticated_request.await_args_list
    ]
    assert pages == [1, 2]


async def test_uses_v1_clients_follows_the_v1_fallback() -> None:
    """uses_v1_clients turns true once the v2 clients endpoint is unsupported."""
    client = _api_client(
        [
            OmadaApiError("not found", http_status=404),
            {"errorCode": 0, "result": {"totalRows": 0, "data": []}},
        ]
    )
    assert client.uses_v1_clients is False

    await client.get_clients("site-id")

    assert client.uses_v1_clients is True


# --- Coordinator -------------------------------------------------------------


def _api(*, v1: bool, known: list[dict[str, Any]] | Exception) -> MagicMock:
    api = MagicMock()
    api.uses_v1_clients = v1
    api.get_all_clients = AsyncMock(return_value=[ONLINE_CLIENT])
    if isinstance(known, Exception):
        api.get_known_clients = AsyncMock(side_effect=known)
    else:
        api.get_known_clients = AsyncMock(return_value=known)
    return api


def _coordinator(hass: HomeAssistant, api: MagicMock) -> OmadaClientCoordinator:
    return OmadaClientCoordinator(
        hass=hass,
        api_client=api,
        site_id=TEST_SITE_ID,
        site_name=TEST_SITE_NAME,
        selected_client_macs=[BLOCKED_MAC, ONLINE_MAC, UNBLOCKED_OFFLINE_MAC],
    )


async def test_v1_blocked_client_stays_in_the_data(hass: HomeAssistant) -> None:
    """A tracked blocked client the v1 list hides is kept, blocked and inactive."""
    api = _api(
        v1=True,
        known=[
            _known(BLOCKED_MAC, "Blocked tablet", block=True),
            _known(UNBLOCKED_OFFLINE_MAC, "Old phone", block=False),
        ],
    )
    coordinator = _coordinator(hass, api)

    data = await coordinator._async_update_data()

    assert set(data) == {ONLINE_MAC, BLOCKED_MAC}
    assert data[BLOCKED_MAC]["blocked"] is True
    assert data[BLOCKED_MAC]["active"] is False
    assert data[BLOCKED_MAC]["name"] == "Blocked tablet"
    assert data[ONLINE_MAC]["blocked"] is False
    api.get_known_clients.assert_awaited_once_with(TEST_SITE_ID)


async def test_v1_blocked_macs_lists_every_blocked_known_client(
    hass: HomeAssistant,
) -> None:
    """blocked_macs holds the normalized MACs of all blocked known clients."""
    api = _api(
        v1=True,
        known=[
            _known("aa:bb:cc:00:00:01", "Blocked tablet", block=True),
            _known(UNTRACKED_MAC, "Neighbour", block=True),
            _known(UNBLOCKED_OFFLINE_MAC, "Old phone", block=False),
        ],
    )
    coordinator = _coordinator(hass, api)

    data = await coordinator._async_update_data()

    assert coordinator.blocked_macs == {"AABBCC000001", "AABBCC000009"}
    # A MAC written with colons and lower case still matches the tracked client,
    # under the tracked spelling; an untracked blocked client is not added.
    assert set(data) == {ONLINE_MAC, BLOCKED_MAC}
    assert data[BLOCKED_MAC]["mac"] == BLOCKED_MAC


async def test_v1_known_client_row_without_mac_is_skipped(
    hass: HomeAssistant,
) -> None:
    """A row without a MAC cannot be matched to a client and is left out."""
    row = _known(BLOCKED_MAC, "No MAC", block=True)
    del row["mac"]
    api = _api(v1=True, known=[row, _known(BLOCKED_MAC, "Blocked tablet", block=True)])
    coordinator = _coordinator(hass, api)

    data = await coordinator._async_update_data()

    assert coordinator.blocked_macs == {"AABBCC000001"}
    assert data[BLOCKED_MAC]["name"] == "Blocked tablet"


async def test_v1_online_client_listed_as_blocked_is_marked_blocked(
    hass: HomeAssistant,
) -> None:
    """A tracked client in both lists takes its block state from the known list."""
    api = _api(v1=True, known=[_known(ONLINE_MAC, "Online laptop", block=True)])
    coordinator = _coordinator(hass, api)

    data = await coordinator._async_update_data()

    assert data[ONLINE_MAC]["blocked"] is True
    assert data[ONLINE_MAC]["active"] is True


async def test_v1_known_clients_failure_keeps_the_client_list(
    hass: HomeAssistant,
) -> None:
    """A failing known-clients request is not fatal and leaves blocked_macs unset."""
    api = _api(v1=True, known=OmadaApiError("boom"))
    coordinator = _coordinator(hass, api)
    coordinator.blocked_macs = {"AABBCC000001"}

    data = await coordinator._async_update_data()

    assert set(data) == {ONLINE_MAC}
    assert coordinator.blocked_macs is None


async def test_v1_known_clients_timeout_keeps_the_client_list(
    hass: HomeAssistant,
) -> None:
    """A timed-out known-clients request is not fatal either."""
    api = _api(v1=True, known=TimeoutError())
    coordinator = _coordinator(hass, api)

    data = await coordinator._async_update_data()

    assert set(data) == {ONLINE_MAC}
    assert coordinator.blocked_macs is None


async def test_v2_controller_makes_no_extra_request(hass: HomeAssistant) -> None:
    """Controllers with the v2 clients endpoint list blocked clients themselves."""
    api = _api(v1=False, known=[_known(BLOCKED_MAC, "Blocked tablet", block=True)])
    coordinator = _coordinator(hass, api)

    data = await coordinator._async_update_data()

    api.get_known_clients.assert_not_awaited()
    assert set(data) == {ONLINE_MAC}
    assert coordinator.blocked_macs is None


# --- Switch -------------------------------------------------------------------


def _switch(
    hass: HomeAssistant, mac: str
) -> tuple[OmadaClientCoordinator, OmadaClientBlockSwitch]:
    coordinator = _coordinator(hass, _api(v1=True, known=[]))
    coordinator.data = {mac: {"mac": mac, "name": "Tablet", "blocked": True}}
    switch = OmadaClientBlockSwitch(coordinator=coordinator, client_mac=mac)
    with patch.object(switch, "async_write_ha_state"):
        switch._handle_coordinator_update()  # the switch has seen the block
    return coordinator, switch


async def test_switch_follows_an_unblock_made_outside_home_assistant(
    hass: HomeAssistant,
) -> None:
    """A hidden client missing from the blocked list is no longer shown blocked."""
    coordinator, switch = _switch(hass, UNBLOCKED_OFFLINE_MAC)

    coordinator.data = {}
    coordinator.blocked_macs = set()
    with patch.object(switch, "async_write_ha_state"):
        switch._handle_coordinator_update()

    assert switch.is_on is None
    assert switch.available is False


async def test_switch_keeps_a_hidden_block_the_blocked_list_confirms(
    hass: HomeAssistant,
) -> None:
    """A hidden client still on the blocked list stays available and off."""
    coordinator, switch = _switch(hass, BLOCKED_MAC)

    coordinator.data = {}
    coordinator.blocked_macs = {"AABBCC000001"}
    with patch.object(switch, "async_write_ha_state"):
        switch._handle_coordinator_update()

    assert switch.is_on is False
    assert switch.available is True


async def test_switch_keeps_the_remembered_block_without_a_blocked_list(
    hass: HomeAssistant,
) -> None:
    """When the blocked list could not be read, the remembered block stands."""
    coordinator, switch = _switch(hass, BLOCKED_MAC)

    coordinator.data = {}
    coordinator.blocked_macs = None
    with patch.object(switch, "async_write_ha_state"):
        switch._handle_coordinator_update()

    assert switch.is_on is False
    assert switch.available is True


@pytest.mark.parametrize("blocked_macs", [None, set()])
async def test_switch_of_a_listed_client_ignores_the_blocked_list(
    hass: HomeAssistant, blocked_macs: set[str] | None
) -> None:
    """A client the controller lists carries its own block state."""
    coordinator, switch = _switch(hass, ONLINE_MAC)

    coordinator.data = {ONLINE_MAC: {"mac": ONLINE_MAC, "blocked": True}}
    coordinator.blocked_macs = blocked_macs
    with patch.object(switch, "async_write_ha_state"):
        switch._handle_coordinator_update()

    assert switch.is_on is False
