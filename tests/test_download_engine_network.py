import socket

import pytest

from app.services.download_engine.network import (
    DownloadSecurityError,
    validate_public_address,
    prepare_download_target,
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


@pytest.mark.parametrize("address", [
    "8.8.8.8",
    "1.1.1.1",
    "93.184.216.34",
    "2606:4700:4700::1111",
    "2001:4860:4860::8888",
])
def test_public_addresses(address):
    assert validate_public_address(address) == address


@pytest.mark.parametrize("address", [
    "127.0.0.1",
    "10.0.0.1",
    "172.16.0.1",
    "192.168.1.1",
    "169.254.169.254",
    "100.64.0.1",
    "0.0.0.0",
    "224.0.0.1",
    "::",
    "::1",
    "fe80::1",
    "fc00::1",
    "::ffff:127.0.0.1",
    "::ffff:192.168.1.1",
    "2002:7f00:1::",
    "2002:c0a8:101::",
    "2002:0808:0808::",
    "2001:0:4136:e378::1",
    "64:ff9b::7f00:1",
    "64:ff9b::c0a8:101",
    "64:ff9b::808:808",
    "64:ff9b:1::1",
])
def test_blocked_addresses(address):
    with pytest.raises(DownloadSecurityError):
        validate_public_address(address)


def test_public_mapped_ipv4():
    assert validate_public_address(
        "::ffff:8.8.8.8"
    ) == "8.8.8.8"


@pytest.mark.parametrize("url", [
    "https://github.com/example/project/releases/download/v1/toolchain.tar.xz",
    "https://toolchains.bootlin.com/toolchain.tar.xz",
    "https://downloads.example.org/toolchain.tar.xz",
])
def test_independent_providers(url):
    target = prepare_download_target(
        url,
        resolver=lambda *args: ["93.184.216.34"],
    )

    assert target.url == url
    assert target.port == 443
    assert target.addresses == ("93.184.216.34",)


@pytest.mark.parametrize("url", [
    "http://example.org/archive.tar.xz",
    "https://localhost/archive.tar.xz",
    "https://server.local/archive.tar.xz",
    "https://server.internal/archive.tar.xz",
    "https://127.0.0.1/archive.tar.xz",
    "https://192.168.1.1/archive.tar.xz",
    "https://[::1]/archive.tar.xz",
    "https://[2002:7f00:1::]/archive.tar.xz",
    "https://[64:ff9b::7f00:1]/archive.tar.xz",
    "https://user:pass@example.org/archive.tar.xz",
    "https://example.org:8080/archive.tar.xz",
    "https://example.org/archive.tar.xz#fragment",
    "file:///tmp/archive.tar.xz",
])
def test_unsafe_urls(url):
    with pytest.raises(DownloadSecurityError):
        prepare_download_target(
            url,
            resolver=lambda *args: ["93.184.216.34"],
        )


@pytest.mark.parametrize("addresses", [
    [],
    ["127.0.0.1"],
    ["93.184.216.34", "192.168.1.1"],
    ["93.184.216.34", "2002:7f00:1::"],
    ["93.184.216.34", "64:ff9b::7f00:1"],
    ["93.184.216.34"] * 65,
])
def test_unsafe_dns_answers(addresses):
    with pytest.raises(DownloadSecurityError):
        prepare_download_target(
            "https://downloads.example.org/archive.tar.xz",
            resolver=lambda *args: addresses,
        )


def test_dns_pinning():
    calls = []

    def resolver(host, port):
        calls.append((host, port))
        return ["93.184.216.34", "8.8.8.8"]

    target = prepare_download_target(
        "https://downloads.example.org/archive.tar.xz",
        resolver=resolver,
    )

    assert calls == [
        ("downloads.example.org", 443)
    ]

    assert target.addresses == (
        "93.184.216.34",
        "8.8.8.8",
    )


def test_dns_failure():
    def resolver(*args):
        raise OSError("Simulated DNS failure")

    with pytest.raises(DownloadSecurityError):
        prepare_download_target(
            "https://downloads.example.org/archive.tar.xz",
            resolver=resolver,
        )
