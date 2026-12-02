"""Offline tests for patch download address policy."""

import pytest

from app.services.patch_manager.download_security import (
    DownloadSecurityError,
    validate_public_address,
    prepare_download_target,
)


@pytest.mark.parametrize("address", [
    "8.8.8.8",
    "1.1.1.1",
    "93.184.216.34",
    "2606:4700:4700::1111",
    "2001:4860:4860::8888",
])
def test_public_address(address):
    assert validate_public_address(address) == address


@pytest.mark.parametrize("address", [
    "127.0.0.1",
    "10.0.0.1",
    "172.16.0.1",
    "192.168.1.1",
    "169.254.169.254",
    "100.64.0.1",
    "0.0.0.0",
    "255.255.255.255",
    "224.0.0.1",
    "192.0.2.1",
    "198.51.100.1",
    "203.0.113.1",
    "::",
    "::1",
    "fe80::1",
    "fc00::1",
    "ff02::1",
    "::ffff:127.0.0.1",
    "::ffff:192.168.1.1",
    "fe80::1%eth0",
    "invalid",
])
def test_rejects_nonpublic_address(address):
    with pytest.raises(DownloadSecurityError):
        validate_public_address(address)


def public_resolver(hostname, port):
    return ["93.184.216.34"]


def forbidden_resolver(*args):
    pytest.fail("Resolver must not be called.")


def test_prepare_public_target():
    calls = []

    def resolver(hostname, port):
        calls.append((hostname, port))
        return ["93.184.216.34"]

    target = prepare_download_target(
        "https://example.org/test.patch",
        resolver=resolver,
    )

    assert target.hostname == "example.org"
    assert target.port == 443
    assert target.addresses == ("93.184.216.34",)
    assert calls == [("example.org", 443)]


def test_public_ip_literal():
    target = prepare_download_target(
        "https://8.8.8.8/test.patch",
        resolver=forbidden_resolver,
    )

    assert target.addresses == ("8.8.8.8",)


def test_public_ipv6_literal():
    target = prepare_download_target(
        "https://[2606:4700:4700::1111]/test.patch",
        resolver=forbidden_resolver,
    )

    assert target.addresses == (
        "2606:4700:4700::1111",
    )


@pytest.mark.parametrize("url", [
    "http://example.org/test.patch",
    "file:///tmp/test.patch",
    "ftp://example.org/test.patch",
    "https://localhost/test.patch",
    "https://test.localhost/test.patch",
    "https://server.local/test.patch",
    "https://server.internal/test.patch",
    "https://127.0.0.1/test.patch",
    "https://192.168.1.1/test.patch",
    "https://[::1]/test.patch",
    "https://user:pass@example.org/test.patch",
    "https://example.org:22/test.patch",
    "https://example.org:0/test.patch",
    "https://example.org:99999/test.patch",
    "https://example.org/test.patch#fragment",
    "https://example.org/a b.patch",
    "https://example.org\\test.patch",
    "https://server/test.patch",
    "https://",
    "https://example.org/\x00",
])
def test_rejects_unsafe_url(url):
    with pytest.raises(DownloadSecurityError):
        prepare_download_target(
            url,
            resolver=forbidden_resolver,
        )


@pytest.mark.parametrize("addresses", [
    [],
    ["127.0.0.1"],
    ["192.168.1.1"],
    ["93.184.216.34", "127.0.0.1"],
    ["93.184.216.34", "::1"],
    ["invalid"],
    ["93.184.216.34"] * 65,
])
def test_rejects_unsafe_dns_answers(addresses):
    with pytest.raises(DownloadSecurityError):
        prepare_download_target(
            "https://example.org/test.patch",
            resolver=lambda *args: addresses,
        )


def test_dns_resolution_failure():
    def resolver(*args):
        raise OSError("Simulated DNS failure")

    with pytest.raises(DownloadSecurityError):
        prepare_download_target(
            "https://example.org/test.patch",
            resolver=resolver,
        )


def test_duplicate_dns_addresses():
    target = prepare_download_target(
        "https://example.org/test.patch",
        resolver=lambda *args: [
            "93.184.216.34",
            "93.184.216.34",
        ],
    )

    assert target.addresses == ("93.184.216.34",)


def test_explicit_http_compatibility():
    target = prepare_download_target(
        "http://example.org/test.patch",
        resolver=public_resolver,
        allow_http=True,
    )

    assert target.port == 80


def test_ipv4_mapped_public_address():
    assert validate_public_address(
        "::ffff:8.8.8.8"
    ) == "8.8.8.8"
