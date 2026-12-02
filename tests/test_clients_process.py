"""Tests for normalizing raw Omada client records.

Every field read here is part of the `Client Info` schema of the Omada Open
API (`GET /openapi/v1/{omadacId}/sites/{siteId}/clients`). The expected
mapping is the one entities and diagnostics rely on: each camelCase API field
lands under its snake_case key, unchanged.
"""

from __future__ import annotations

from typing import Any

from custom_components.omada_open_api.clients import process_client

# Omada API field -> processed key, from the Client Info schema.
FIELD_MAP: dict[str, str] = {
    "mac": "mac",
    "hostName": "host_name",
    "ip": "ip",
    "ipv6List": "ipv6_list",
    "vendor": "vendor",
    "deviceType": "device_type",
    "deviceCategory": "device_category",
    "osName": "os_name",
    "model": "model",
    "active": "active",
    "wireless": "wireless",
    "connectDevType": "connect_dev_type",
    "connectType": "connect_type",
    "ssid": "ssid",
    "signalLevel": "signal_level",
    "signalRank": "signal_rank",
    "rssi": "rssi",
    "snr": "snr",
    "wifiMode": "wifi_mode",
    "rxRate": "rx_rate",
    "txRate": "tx_rate",
    "healthScore": "health_score",
    "apName": "ap_name",
    "apMac": "ap_mac",
    "radioId": "radio_id",
    "channel": "channel",
    "switchName": "switch_name",
    "switchMac": "switch_mac",
    "port": "port",
    "portName": "port_name",
    "gatewayName": "gateway_name",
    "gatewayMac": "gateway_mac",
    "networkName": "network_name",
    "vid": "vid",
    "activity": "activity",
    "uploadActivity": "upload_activity",
    "trafficDown": "traffic_down",
    "trafficUp": "traffic_up",
    "downPacket": "down_packet",
    "upPacket": "up_packet",
    "uptime": "uptime",
    "lastSeen": "last_seen",
    "blocked": "blocked",
    "guest": "guest",
    "powerSave": "power_save",
    "authStatus": "auth_status",
}


def test_every_api_field_maps_to_its_key() -> None:
    """Each API field arrives unchanged under its own processed key."""
    raw: dict[str, Any] = {field: f"value-of-{field}" for field in FIELD_MAP}
    raw["name"] = "Laptop"

    processed = process_client(raw)

    expected = {key: f"value-of-{field}" for field, key in FIELD_MAP.items()}
    expected["name"] = "Laptop"
    assert processed == expected


def test_missing_fields_get_their_defaults() -> None:
    """A sparse record yields None, except for flags, lists and the name."""
    processed = process_client({})

    defaults: dict[str, Any] = dict.fromkeys(FIELD_MAP.values())
    defaults.update(
        {
            "name": "Unknown",
            "ipv6_list": [],
            "active": False,
            "wireless": False,
            "blocked": False,
            "guest": False,
            "power_save": False,
        }
    )
    assert processed == defaults


def test_name_falls_back_to_host_name() -> None:
    """Without a name the host name is shown; an empty name counts as missing."""
    assert process_client({"name": "", "hostName": "host"})["name"] == "host"
    assert process_client({"hostName": "host"})["name"] == "host"
