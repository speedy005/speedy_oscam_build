import socket
from unittest.mock import Mock

import pytest

from app.services.download_engine.network import (
    DownloadSecurityError,
)

from app.services.download_engine.response import (
    DownloadResponse,
    DownloadTransportError,
)

from app.services.download_engine.redirects import (
    open_verified_response,
)


URL = "https://downloads.example.org/archive.tar.xz"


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


def response(status=200, headers=None):
    return DownloadResponse(
        status=status,
        headers=headers or {},
        chunks=[b"abc"],
        close=Mock(),
    )


def test_direct_response():
    reply = response()

    with open_verified_response(
        URL,
        resolver=resolver,
        transport=lambda target: reply,
    ) as result:
        assert result.final_url == URL
        assert result.redirect_count == 0
        assert list(result.response.chunks) == [b"abc"]

    reply.close.assert_called_once()


@pytest.mark.parametrize("status", [
    301, 302, 303, 307, 308,
])
def test_redirect_status(status):
    first = response(
        status,
        {"Location": "/new.tar.xz"},
    )

    second = response()

    transport = Mock(
        side_effect=[first, second]
    )

    with open_verified_response(
        URL,
        resolver=resolver,
        transport=transport,
    ) as result:
        assert result.redirect_count == 1
        assert result.final_url.endswith("/new.tar.xz")

    first.close.assert_called_once()
    second.close.assert_called_once()


def test_cross_host_redirect():
    calls = []

    def resolve(host, port):
        calls.append(host)
        return ["93.184.216.34"]

    first = response(
        302,
        {
            "location":
                "https://cdn.example.org/archive.tar.xz"
        },
    )

    transport = Mock(
        side_effect=[first, response()]
    )

    with open_verified_response(
        URL,
        resolver=resolve,
        transport=transport,
    ) as result:
        assert result.redirect_count == 1

    assert calls == [
        "downloads.example.org",
        "cdn.example.org",
    ]


@pytest.mark.parametrize("location", [
    "http://example.org/archive.tar.xz",
    "https://localhost/archive.tar.xz",
    "https://127.0.0.1/archive.tar.xz",
    "https://192.168.1.1/archive.tar.xz",
    "https://169.254.169.254/archive.tar.xz",
    "https://[::1]/archive.tar.xz",
    "https://[2002:7f00:1::]/archive.tar.xz",
    "https://[64:ff9b::7f00:1]/archive.tar.xz",
    "https://example.org:8080/archive.tar.xz",
    "file:///tmp/archive.tar.xz",
])
def test_unsafe_redirect(location):
    first = response(
        302, {"location": location}
    )

    transport = Mock(return_value=first)

    with pytest.raises(DownloadSecurityError):
        with open_verified_response(
            URL,
            resolver=resolver,
            transport=transport,
        ):
            pytest.fail("Unsafe redirect accepted.")

    transport.assert_called_once()
    first.close.assert_called_once()


@pytest.mark.parametrize("location", [
    "",
    " ",
    "/a b.tar.xz",
    "/a\nb.tar.xz",
    "/a\\b.tar.xz",
    "/" + "a" * 8192,
])
def test_invalid_location(location):
    reply = response(
        302, {"location": location}
    )

    with pytest.raises(DownloadTransportError):
        with open_verified_response(
            URL,
            resolver=resolver,
            transport=lambda target: reply,
        ):
            pass

    reply.close.assert_called_once()


def test_redirect_loop():
    reply = response(
        302, {"location": URL}
    )

    transport = Mock(return_value=reply)

    with pytest.raises(
        DownloadTransportError,
        match="Redirect loop",
    ):
        with open_verified_response(
            URL,
            resolver=resolver,
            transport=transport,
        ):
            pass

    transport.assert_called_once()


def test_redirect_limit():
    reply = response(
        302, {"location": "/new.tar.xz"}
    )

    with pytest.raises(
        DownloadTransportError,
        match="Too many redirects",
    ):
        with open_verified_response(
            URL,
            resolver=resolver,
            transport=lambda target: reply,
            max_redirects=0,
        ):
            pass


@pytest.mark.parametrize("status", [
    201, 204, 206, 400, 401, 403, 404, 500, 503,
])
def test_unexpected_status(status):
    reply = response(status)

    with pytest.raises(DownloadTransportError):
        with open_verified_response(
            URL,
            resolver=resolver,
            transport=lambda target: reply,
        ):
            pass

    reply.close.assert_called_once()


@pytest.mark.parametrize("encoding", [
    "gzip", "br", "deflate",
])
def test_unsupported_encoding(encoding):
    reply = response(
        headers={"Content-Encoding": encoding}
    )

    with pytest.raises(DownloadTransportError):
        with open_verified_response(
            URL,
            resolver=resolver,
            transport=lambda target: reply,
        ):
            pass


def test_duplicate_headers():
    reply = response(headers={
        "Content-Length": "3",
        "content-length": "4",
    })

    with pytest.raises(DownloadTransportError):
        with open_verified_response(
            URL,
            resolver=resolver,
            transport=lambda target: reply,
        ):
            pass


def test_close_on_consumer_failure():
    reply = response()

    with pytest.raises(RuntimeError):
        with open_verified_response(
            URL,
            resolver=resolver,
            transport=lambda target: reply,
        ):
            raise RuntimeError("Simulated failure")

    reply.close.assert_called_once()


def test_private_dns_on_redirect():
    first = response(
        302,
        {
            "location":
                "https://cdn.example.org/archive.tar.xz"
        },
    )

    def resolve(host, port):
        if host == "cdn.example.org":
            return ["192.168.1.1"]

        return ["93.184.216.34"]

    transport = Mock(return_value=first)

    with pytest.raises(DownloadSecurityError):
        with open_verified_response(
            URL,
            resolver=resolve,
            transport=transport,
        ):
            pass

    transport.assert_called_once()


@pytest.mark.parametrize("limit", [
    -1, 6, True, 1.5, None,
])
def test_invalid_redirect_limit(limit):
    with pytest.raises(DownloadTransportError):
        with open_verified_response(
            URL,
            resolver=resolver,
            transport=Mock(),
            max_redirects=limit,
        ):
            pass
