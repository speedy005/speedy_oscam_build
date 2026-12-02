"""Offline tests for shared HTTP redirect policy."""

import socket
from unittest.mock import Mock

import pytest

from app.services.download_engine.network import (
    DownloadSecurityError,
)
from app.services.download_engine.redirects import (
    open_verified_response,
)
from app.services.download_engine.response import (
    DownloadResponse,
    DownloadTransportError,
)
from app.services.download_engine.providers import (
    ProviderPolicy,
    ProviderPolicyError,
)


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real network access forbidden.")

    for name in (
        "socket",
        "getaddrinfo",
        "create_connection",
    ):
        monkeypatch.setattr(socket, name, forbidden)


def resolver(*args):
    return ["93.184.216.34"]


def response(status=200, location=None):
    headers = {}

    if location is not None:
        headers["Location"] = location

    return DownloadResponse(
        status=status,
        headers=headers,
        chunks=[b"synthetic data"],
        close=Mock(),
    )


def test_http_disabled_by_default():
    transport = Mock()

    with pytest.raises(DownloadSecurityError):
        with open_verified_response(
            "http://example.org/test.patch",
            resolver=resolver,
            transport=transport,
        ):
            pass

    transport.assert_not_called()


def test_explicit_http_allowed():
    reply = response()
    transport = Mock(return_value=reply)

    with open_verified_response(
        "http://example.org/test.patch",
        resolver=resolver,
        transport=transport,
        allow_http=True,
    ) as result:
        assert result.redirect_count == 0
        assert list(result.response.chunks) == [
            b"synthetic data"
        ]

    transport.assert_called_once()
    reply.close.assert_called_once()


def test_http_to_https_allowed():
    first = response(
        302, "https://example.org/test.patch"
    )
    second = response()

    transport = Mock(
        side_effect=[first, second]
    )

    with open_verified_response(
        "http://example.org/test.patch",
        resolver=resolver,
        transport=transport,
        allow_http=True,
    ) as result:
        assert result.redirect_count == 1
        assert result.final_url == (
            "https://example.org/test.patch"
        )

    assert transport.call_count == 2
    first.close.assert_called_once()
    second.close.assert_called_once()


@pytest.mark.parametrize(
    "location",
    [
        "http://other.example.org/test.patch",
        "file:///tmp/test.patch",
    ],
)
def test_https_downgrade_blocked(location):
    first = response(302, location)
    transport = Mock(return_value=first)
    dns = Mock(side_effect=resolver)

    with pytest.raises(DownloadSecurityError):
        with open_verified_response(
            "https://example.org/test.patch",
            resolver=dns,
            transport=transport,
            allow_http=True,
        ):
            pass

    transport.assert_called_once()
    dns.assert_called_once()
    first.close.assert_called_once()


def test_invalid_http_policy_rejected():
    transport = Mock()
    dns = Mock(side_effect=resolver)

    with pytest.raises(DownloadTransportError):
        with open_verified_response(
            "https://example.org/test.patch",
            resolver=dns,
            transport=transport,
            allow_http="true",
        ):
            pass

    transport.assert_not_called()
    dns.assert_not_called()


def test_provider_policy_still_requires_https():
    policy = ProviderPolicy(
        provider="speedy005",
        initial_hosts=("example.org",),
        redirect_hosts=("example.org",),
    )

    transport = Mock()
    dns = Mock(side_effect=resolver)

    with pytest.raises(ProviderPolicyError):
        with open_verified_response(
            "http://example.org/test.patch",
            resolver=dns,
            transport=transport,
            provider_policy=policy,
            allow_http=True,
        ):
            pass

    transport.assert_not_called()
    dns.assert_not_called()
