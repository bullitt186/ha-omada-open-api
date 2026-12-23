"""Start a throwaway Home Assistant with the integration and the mock controller.

``python -m tests.run_home_assistant`` creates a temporary config directory with
the integration of this working tree and a ready config entry, waits until Home
Assistant runs and lists the integration's devices and entities. It keeps
running until interrupted (``--once``: exits, with status 1 if the setup failed
or the log shows problems), then deletes the directory.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path
import re
import signal
import sys
import tempfile
from typing import Any

import aiohttp
from aiohttp import web

from custom_components.omada_open_api.const import (
    CONF_ACCESS_TOKEN,
    CONF_API_URL,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_CONTROLLER_TYPE,
    CONF_DEVICE_SCAN_INTERVAL,
    CONF_ENABLE_GATEWAY_ACL_SWITCHES,
    CONF_OMADA_ID,
    CONF_REFRESH_TOKEN,
    CONF_SELECTED_CLIENTS,
    CONF_SELECTED_SITES,
    CONF_TOKEN_EXPIRES_AT,
    CONTROLLER_TYPE_LOCAL,
    DOMAIN,
    MIN_SCAN_INTERVAL,
)

from .conftest import (
    SAMPLE_CLIENT_WIRED,
    SAMPLE_CLIENT_WIRELESS,
    TEST_ACCESS_TOKEN,
    TEST_CLIENT_ID,
    TEST_CLIENT_SECRET,
    TEST_OMADA_ID,
    TEST_REFRESH_TOKEN,
    TEST_SITE_ID,
    _future_token_expiry,
)
from .mock_controller import MockController

_INTEGRATION = Path(__file__).resolve().parent.parent / "custom_components" / DOMAIN
# The first start installs the packages of Home Assistant's core integrations.
_START_TIMEOUT = 900
_ENTRY_ID = "mock_controller"


def write_config(config: Path, api_url: str, port: int) -> None:
    """Fill the config directory: settings, integration and config entry."""
    (config / "custom_components").mkdir()
    (config / "custom_components" / DOMAIN).symlink_to(_INTEGRATION)
    (config / "configuration.yaml").write_text(
        f"http:\n  server_host: 127.0.0.1\n  server_port: {port}\n"
        "config:\nlogger:\n  default: warning\n"
        f"  logs:\n    custom_components.{DOMAIN}: info\n"
    )
    entry = {
        "entry_id": _ENTRY_ID,
        "version": 1,
        "domain": DOMAIN,
        "title": "Mock controller",
        "source": "user",
        "unique_id": TEST_OMADA_ID,
        "data": {
            CONF_CONTROLLER_TYPE: CONTROLLER_TYPE_LOCAL,
            CONF_API_URL: api_url,
            CONF_OMADA_ID: TEST_OMADA_ID,
            CONF_CLIENT_ID: TEST_CLIENT_ID,
            CONF_CLIENT_SECRET: TEST_CLIENT_SECRET,
            CONF_ACCESS_TOKEN: TEST_ACCESS_TOKEN,
            CONF_REFRESH_TOKEN: TEST_REFRESH_TOKEN,
            CONF_TOKEN_EXPIRES_AT: _future_token_expiry(),
            CONF_SELECTED_SITES: [TEST_SITE_ID],
        },
        "options": {
            CONF_SELECTED_CLIENTS: [
                SAMPLE_CLIENT_WIRELESS["mac"],
                SAMPLE_CLIENT_WIRED["mac"],
            ],
            CONF_ENABLE_GATEWAY_ACL_SWITCHES: True,
            CONF_DEVICE_SCAN_INTERVAL: MIN_SCAN_INTERVAL,
        },
    }
    # Storage version 1.1: Home Assistant fills in the fields added later.
    (config / ".storage").mkdir()
    (config / ".storage" / "core.config_entries").write_text(
        json.dumps(
            {
                "version": 1,
                "minor_version": 1,
                "key": "core.config_entries",
                "data": {"entries": [entry]},
            }
        )
    )


async def wait_for(
    session: aiohttp.ClientSession,
    path: str,
    process: asyncio.subprocess.Process,
    state: str | None = None,
) -> None:
    """Wait until Home Assistant serves a path, and reports the given state."""
    while process.returncode is None:
        try:
            async with session.get(path) as response:
                if response.status == 200 and (
                    state is None or (await response.json())["state"] == state
                ):
                    return
        except aiohttp.ClientConnectionError:
            pass
        await asyncio.sleep(1)
    raise RuntimeError("Home Assistant exited")


async def create_token(session: aiohttp.ClientSession, url: str) -> str:
    """Create the first user through the onboarding API and return a token."""
    user = {"name": "Mock", "username": "mock", "password": "mock"}
    async with session.post(
        "/api/onboarding/users",
        json={**user, "client_id": url, "language": "en"},
        raise_for_status=True,
    ) as response:
        code = (await response.json())["auth_code"]
    async with session.post(
        "/auth/token",
        data={"grant_type": "authorization_code", "code": code, "client_id": url},
        raise_for_status=True,
    ) as response:
        return (await response.json())["access_token"]


async def query(
    session: aiohttp.ClientSession, token: str, *commands: dict[str, Any]
) -> list[Any]:
    """Return the results of WebSocket API commands."""
    results = []
    async with session.ws_connect("/api/websocket", max_msg_size=0) as socket:
        await socket.receive_json()
        await socket.send_json({"type": "auth", "access_token": token})
        await socket.receive_json()
        for number, command in enumerate(commands, 1):
            await socket.send_json({"id": number, **command})
            results.append((await socket.receive_json())["result"])
    return results


def describe(
    devices: list[dict[str, Any]],
    entities: list[dict[str, Any]],
    states: list[dict[str, Any]],
) -> list[str]:
    """List the integration's devices with their entities and states."""
    state_of = {state["entity_id"]: state["state"] for state in states}
    names: dict[str | None, str] = {
        device["id"]: f"{device['name']} ({device['model']})"
        for device in devices
        if _ENTRY_ID in device["config_entries"]
    }
    names[None] = "NO DEVICE"
    lines = []
    for device_id, name in names.items():
        rows = sorted(
            f"  {entity['entity_id']} = "
            + (
                f"disabled by {entity['disabled_by']}"
                if entity["disabled_by"]
                else state_of.get(entity["entity_id"], "no state")
            )
            for entity in entities
            if entity["platform"] == DOMAIN and entity["device_id"] == device_id
        )
        if device_id or rows:
            lines += [f"{name}: {len(rows)} entities", *rows]
    return lines


def problems(log: str) -> list[str]:
    """Return errors, and warnings that concern the integration, from the log."""
    return [
        line
        for line in log.splitlines()
        # Always there: the notice that a custom integration is untested, and an
        # error on hosts without the libturbojpeg system library.
        if "[homeassistant.loader]" not in line
        and "Error loading libturbojpeg" not in line
        and (
            re.search(r" (ERROR|CRITICAL) \(", line)
            or (" WARNING (" in line and "omada" in line)
        )
    ]


async def run(args: argparse.Namespace, config: Path) -> int:
    """Start mock and Home Assistant, print the listing, wait for the end."""
    mock = MockController()
    for failure in args.fail:
        mock.add_failure(failure)
    runner = web.AppRunner(mock.app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", args.mock_port).start()
    mock_url = f"http://127.0.0.1:{args.mock_port}"
    url = f"http://127.0.0.1:{args.port}"
    write_config(config, mock_url, args.port)
    log = config / "output.log"
    with log.open("w") as output:
        process = await asyncio.create_subprocess_exec(
            *(sys.executable, "-m", "homeassistant", "--config", str(config)),
            cwd=config,
            stdout=output,
            stderr=output,
        )
    try:
        async with aiohttp.ClientSession(url) as session:
            async with asyncio.timeout(_START_TIMEOUT):
                await wait_for(session, "/api/onboarding", process)
                token = await create_token(session, url)
                session.headers["Authorization"] = f"Bearer {token}"
                await wait_for(session, "/api/config", process, "RUNNING")
            entries, devices, entities, states, long_token = await query(
                session,
                token,
                {"type": "config_entries/get", "domain": DOMAIN},
                {"type": "config/device_registry/list"},
                {"type": "config/entity_registry/list"},
                {"type": "get_states"},
                {
                    "type": "auth/long_lived_access_token",
                    "client_name": "mock",
                    "lifespan": 1,
                },
            )
        (config / "token").write_text(long_token)
        found = problems(log.read_text())
        entry_state = entries[0]["state"]
        report = [
            *describe(devices, entities, states),
            f"Config entry: {entry_state}",
            f"Requests the mock does not know: {sorted(set(mock.unknown_requests))}",
            f"Problems in the log: {len(found)}",
            *found,
            f"Home Assistant: {url} (user mock, password mock)",
            f"Mock controller: {mock_url}",
            f"Config directory, with output.log and token: {config}",
        ]
        sys.stdout.write("\n".join(report) + "\n")
        sys.stdout.flush()
        if args.once:
            return int(entry_state != "loaded" or bool(found))
        return await process.wait()
    except RuntimeError, TimeoutError:
        sys.stderr.write(log.read_text())
        raise
    finally:
        if process.returncode is None:
            process.terminate()
            await process.wait()
        await runner.cleanup()


async def main() -> int:
    """Parse the arguments and run in a temporary config directory."""
    parser = argparse.ArgumentParser(description=run.__doc__)
    parser.add_argument("--port", type=int, default=8129, help="of Home Assistant")
    parser.add_argument("--mock-port", type=int, default=8043)
    parser.add_argument("--once", action="store_true", help="exit after the listing")
    parser.add_argument(
        "--fail",
        action="append",
        type=json.loads,
        default=[],
        metavar="JSON",
        help="failure active from the start, as for POST /mock/fail; repeatable",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    task = asyncio.current_task()
    assert task is not None
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    with tempfile.TemporaryDirectory(prefix="omada-mock-ha-") as directory:
        return await run(args, Path(directory))


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt, asyncio.CancelledError:
        sys.exit(0)
