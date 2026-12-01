"""Tests for classifying connection errors into form error keys.

The phrases are the messages operating systems put into the errors aiohttp
wraps: glibc's "Name or service not known", Windows' "getaddrinfo failed",
macOS' "nodename nor servname provided", "Connection refused" /
"Connect call failed" from a closed port, and OpenSSL's "certificate verify
failed" / "self-signed certificate". Each phrase must be found in the error
itself, in its cause or in its context, in any letter case.
"""

from __future__ import annotations

import aiohttp
import pytest

from custom_components.omada_open_api.config_flow import _classify_connection_error

PHRASES = [
    ("Name or service not known", "cannot_resolve_host"),
    ("getaddrinfo failed", "cannot_resolve_host"),
    ("nodename nor servname provided, or not known", "cannot_resolve_host"),
    ("Connection refused", "connection_refused"),
    ("Connect call failed", "connection_refused"),
    (
        "certificate verify failed: unable to get local issuer",
        "certificate_verify_failed",
    ),
    ("self-signed certificate in certificate chain", "certificate_verify_failed"),
]


@pytest.mark.parametrize(("phrase", "key"), PHRASES)
def test_phrase_in_error_message(phrase: str, key: str) -> None:
    """The phrase in the error's own message decides the key."""
    assert _classify_connection_error(aiohttp.ClientError(phrase.upper())) == key


@pytest.mark.parametrize(("phrase", "key"), PHRASES)
def test_phrase_in_cause(phrase: str, key: str) -> None:
    """The phrase in the wrapped OS error decides the key."""
    err = aiohttp.ClientError("cannot connect")
    err.__cause__ = OSError(phrase)
    assert _classify_connection_error(err) == key


@pytest.mark.parametrize(("phrase", "key"), PHRASES)
def test_phrase_in_context(phrase: str, key: str) -> None:
    """Without a cause, the phrase in the implicit context decides the key."""
    err = aiohttp.ClientError("cannot connect")
    err.__context__ = OSError(phrase)
    assert _classify_connection_error(err) == key


def test_unknown_message_is_cannot_connect() -> None:
    """An error without a known phrase is a plain cannot_connect."""
    err = aiohttp.ClientError("server disconnected")
    err.__cause__ = OSError("broken pipe")
    assert _classify_connection_error(err) == "cannot_connect"


class _UnprintableClientError(aiohttp.ClientError):
    def __str__(self) -> str:
        raise ValueError("no text")

    def __repr__(self) -> str:
        return "Unprintable('Connection refused')"


class _UnprintableOSError(OSError):
    def __str__(self) -> str:
        raise ValueError("no text")

    def __repr__(self) -> str:
        return "UnprintableOS('Name or service not known')"


def test_unprintable_error_falls_back_to_repr() -> None:
    """An error whose text cannot be built is classified by its repr."""
    assert _classify_connection_error(_UnprintableClientError()) == "connection_refused"


def test_unprintable_cause_falls_back_to_repr() -> None:
    """A cause whose text cannot be built is classified by its repr."""
    err = aiohttp.ClientError("cannot connect")
    err.__cause__ = _UnprintableOSError()
    assert _classify_connection_error(err) == "cannot_resolve_host"
