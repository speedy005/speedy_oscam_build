"""Offline tests for IP-pinned download transport."""

import ssl
import socket
from unittest.mock import Mock

import pytest

from app.services.patch_manager import (
    https_transport as module,
)

from app.services.patch_manager.download_security import (
    DownloadTarget,
    DownloadSecurityError,
)

from app.services.patch_manager.download_transport import (
    PatchDownloadError,
)


@pytest.fixture(autouse=True)
def prevent_real_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real network access forbidden.")

    monkeypatch.setattr(
        socket, "socket", forbidden
    )

    monkeypatch.setattr(
        socket, "getaddrinfo", forbidden
    )

    monkeypatch.setattr(
        socket, "create_connection", forbidden
    )


def target(
    url="https://example.org/test.patch",
    addresses=("93.184.216.34",),
    port=443,
):
    return DownloadTarget(
        url=url,
        hostname="example.org",
        port=port,
        addresses=addresses,
    )


def test_direct_ipv4_connection(monkeypatch):
    sock = Mock()
    factory = Mock(return_value=sock)

    monkeypatch.setattr(
        module.socket, "socket", factory
    )

    result = module._connect_address(
        "93.184.216.34", 443, 15
    )

    factory.assert_called_once_with(
        socket.AF_INET, socket.SOCK_STREAM
    )

    sock.connect.assert_called_once_with(
        ("93.184.216.34", 443)
    )

    sock.settimeout.assert_called_once_with(15)

    assert result is sock


def test_direct_ipv6_connection(monkeypatch):
    sock = Mock()
    factory = Mock(return_value=sock)

    monkeypatch.setattr(
        module.socket, "socket", factory
    )

    module._connect_address(
        "2606:4700:4700::1111", 443, 15
    )

    factory.assert_called_once_with(
        socket.AF_INET6, socket.SOCK_STREAM
    )


def test_socket_closed_on_failure(monkeypatch):
    sock = Mock()

    sock.connect.side_effect = OSError(
        "Simulated connection failure"
    )

    monkeypatch.setattr(
        module.socket,
        "socket",
        Mock(return_value=sock),
    )

    with pytest.raises(OSError):
        module._connect_address(
            "93.184.216.34", 443, 15
        )

    sock.close.assert_called_once()


@pytest.mark.parametrize("address", [
    "127.0.0.1",
    "192.168.1.1",
    "::1",
])
def test_private_address_rejected(address):
    with pytest.raises(DownloadSecurityError):
        module._connect_address(
            address, 443, 15
        )


def test_tls_uses_original_hostname(monkeypatch):
    raw = Mock()
    wrapped = Mock()
    context = Mock()

    context.wrap_socket.return_value = wrapped

    monkeypatch.setattr(
        module.ssl,
        "create_default_context",
        lambda: context,
    )

    connect = Mock(return_value=raw)

    monkeypatch.setattr(
        module, "_connect_address", connect
    )

    connection = module.PinnedHTTPSConnection(
        "example.org", "93.184.216.34"
    )

    connection.connect()

    connect.assert_called_once_with(
        "93.184.216.34", 443, 15.0
    )

    context.wrap_socket.assert_called_once_with(
        raw,
        server_hostname="example.org",
    )

    assert connection.sock is wrapped


def test_default_tls_security():
    connection = module.PinnedHTTPSConnection(
        "example.org", "93.184.216.34"
    )

    assert connection._context.check_hostname
    assert connection._context.verify_mode == (
        ssl.CERT_REQUIRED
    )

    assert connection._context.minimum_version >= (
        ssl.TLSVersion.TLSv1_2
    )


def test_tls_failure_closes_socket(monkeypatch):
    raw = Mock()
    context = Mock()

    context.wrap_socket.side_effect = ssl.SSLError(
        "Simulated TLS failure"
    )

    monkeypatch.setattr(
        module.ssl,
        "create_default_context",
        lambda: context,
    )

    monkeypatch.setattr(
        module,
        "_connect_address",
        Mock(return_value=raw),
    )

    connection = module.PinnedHTTPSConnection(
        "example.org", "93.184.216.34"
    )

    with pytest.raises(ssl.SSLError):
        connection.connect()

    raw.close.assert_called_once()


def fake_connection(headers=None):
    connection = Mock()
    response = Mock()

    response.status = 200
    response.getheaders.return_value = (
        headers if headers is not None
        else [("Content-Length", "3")]
    )

    response.read.side_effect = [
        b"abc", b"",
    ]

    connection.getresponse.return_value = response

    return connection, response


def test_download_response(monkeypatch):
    connection, response = fake_connection()

    factory = Mock(return_value=connection)

    monkeypatch.setattr(
        module, "PinnedHTTPSConnection", factory
    )

    result = module.open_download_response(
        target()
    )

    factory.assert_called_once_with(
        "example.org",
        "93.184.216.34",
        port=443,
        timeout=15.0,
    )

    assert result.status == 200
    assert result.headers["content-length"] == "3"
    assert list(result.chunks) == [b"abc"]

    result.close()

    response.close.assert_called_once()
    connection.close.assert_called_once()


def test_request_path_and_query(monkeypatch):
    connection, response = fake_connection()

    monkeypatch.setattr(
        module,
        "PinnedHTTPSConnection",
        Mock(return_value=connection),
    )

    result = module.open_download_response(
        target(
            "https://example.org/test.patch?v=2"
        )
    )

    args, kwargs = connection.request.call_args

    assert args == (
        "GET", "/test.patch?v=2"
    )

    assert kwargs["headers"][
        "Accept-Encoding"
    ] == "identity"

    result.close()


def test_address_fallback(monkeypatch):
    first = Mock()

    first.request.side_effect = OSError(
        "Simulated address failure"
    )

    second, response = fake_connection()

    factory = Mock(
        side_effect=[first, second]
    )

    monkeypatch.setattr(
        module, "PinnedHTTPSConnection", factory
    )

    result = module.open_download_response(
        target(addresses=(
            "93.184.216.34",
            "8.8.8.8",
        ))
    )

    assert factory.call_count == 2
    first.close.assert_called_once()

    result.close()
    second.close.assert_called_once()


def test_certificate_failure_no_fallback(monkeypatch):
    connection = Mock()

    connection.request.side_effect = (
        ssl.SSLCertVerificationError(
            "Simulated invalid certificate"
        )
    )

    factory = Mock(return_value=connection)

    monkeypatch.setattr(
        module, "PinnedHTTPSConnection", factory
    )

    with pytest.raises(
        PatchDownloadError,
        match="certificate",
    ):
        module.open_download_response(
            target(addresses=(
                "93.184.216.34",
                "8.8.8.8",
            ))
        )

    assert factory.call_count == 1
    connection.close.assert_called_once()


@pytest.mark.parametrize("headers", [
    [
        ("Content-Length", "3"),
        ("content-length", "4"),
    ],
    [
        ("Transfer-Encoding", "chunked"),
        ("Content-Length", "3"),
    ],
    [
        ("Transfer-Encoding", "gzip"),
    ],
])
def test_invalid_response_headers(
    monkeypatch, headers
):
    connection, response = fake_connection(
        headers
    )

    monkeypatch.setattr(
        module,
        "PinnedHTTPSConnection",
        Mock(return_value=connection),
    )

    with pytest.raises(PatchDownloadError):
        module.open_download_response(target())

    response.close.assert_called_once()
    connection.close.assert_called_once()


@pytest.mark.parametrize("timeout", [
    0, -1, 121, True, float("inf"), float("nan"),
])
def test_invalid_timeout(timeout):
    with pytest.raises(PatchDownloadError):
        module.open_download_response(
            target(), timeout=timeout
        )


def test_http_disabled_by_default():
    with pytest.raises(PatchDownloadError):
        module.open_download_response(
            target(
                "http://example.org/test.patch",
                port=80,
            )
        )


def test_explicit_http_compatibility(monkeypatch):
    connection, response = fake_connection()

    monkeypatch.setattr(
        module,
        "PinnedHTTPConnection",
        Mock(return_value=connection),
    )

    result = module.open_download_response(
        target(
            "http://example.org/test.patch",
            port=80,
        ),
        allow_http=True,
    )

    assert result.status == 200
    result.close()


def test_empty_addresses():
    with pytest.raises(PatchDownloadError):
        module.open_download_response(
            target(addresses=())
        )


def test_mixed_addresses_rejected():
    with pytest.raises(DownloadSecurityError):
        module.open_download_response(
            target(addresses=(
                "93.184.216.34",
                "127.0.0.1",
            ))
        )


def test_invalid_target_hostname():
    with pytest.raises(PatchDownloadError):
        module.open_download_response(
            target(
                "https://other.example.org/test.patch"
            )
        )


def test_invalid_target_port():
    with pytest.raises(PatchDownloadError):
        module.open_download_response(
            target(port=22)
        )
