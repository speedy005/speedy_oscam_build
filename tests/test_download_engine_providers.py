import socket

import pytest

from app.services.download_engine.providers import (
    ProviderPolicy,
    ProviderPolicyError,
    select_provider_policy,
)


POLICY = ProviderPolicy(
    provider="speedy005",
    initial_hosts=("github.com",),
    redirect_hosts=(
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
    ),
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


def test_initial_host():
    assert POLICY.authorize(
        "https://github.com/example/releases"
    ) == "github.com"


def test_explicit_https_port():
    assert POLICY.authorize(
        "https://github.com:443/archive"
    ) == "github.com"


def test_case_insensitive_url_host():
    assert POLICY.authorize(
        "https://GITHUB.COM/archive"
    ) == "github.com"


@pytest.mark.parametrize("host", [
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
    "github.com",
])
def test_authorized_redirect(host):
    assert POLICY.authorize(
        f"https://{host}/archive",
        redirect=True,
    ) == host


def test_redirect_host_not_initial_host():
    with pytest.raises(ProviderPolicyError):
        POLICY.authorize(
            "https://objects.githubusercontent.com/archive"
        )


@pytest.mark.parametrize("url", [
    "http://github.com/archive",
    "https://github.com:8080/archive",
    "https://github.com.evil.example/archive",
    "https://evil.github.com/archive",
    "https://github.com./archive",
    "https://github.com@evil.example/archive",
    "https://user@github.com/archive",
    "https://user:pass@github.com/archive",
    "https://127.0.0.1/archive",
    "https://[::1]/archive",
    "https://localhost/archive",
    "https://github.com/archive#fragment",
    "https://github.com/archive#",
    "https://github.com/a b",
    "https://github.com/a\nb",
    "https://github.com/a\\b",
    "https://github.com%2e/archive",
    "https://github.com:invalid/archive",
    "file:///tmp/archive",
    "",
    None,
    True,
])
def test_unsafe_url(url):
    with pytest.raises(ProviderPolicyError):
        POLICY.authorize(url)


@pytest.mark.parametrize("host", [
    "simplebuild.dedyn.io",
    "evil.example.org",
    "github.com.evil.example.org",
    "unknown.githubusercontent.com",
])
def test_unauthorized_redirect(host):
    with pytest.raises(ProviderPolicyError):
        POLICY.authorize(
            f"https://{host}/archive",
            redirect=True,
        )


@pytest.mark.parametrize("host", [
    "",
    "*",
    "*.github.com",
    "GITHUB.COM",
    "github.com.",
    ".github.com",
    "github..com",
    "github.com/path",
    "github.com:443",
    "https://github.com",
    "localhost",
    "127.0.0.1",
    "github_com.example",
    "-github.com",
    "github-.com",
    "a" * 64 + ".com",
])
def test_invalid_policy_hostname(host):
    with pytest.raises(ProviderPolicyError):
        ProviderPolicy(
            provider="test",
            initial_hosts=(host,),
        )


@pytest.mark.parametrize("provider", [
    "",
    None,
    True,
    "../provider",
    "provider name",
    "a" * 65,
])
def test_invalid_provider_id(provider):
    with pytest.raises(ProviderPolicyError):
        ProviderPolicy(
            provider=provider,
            initial_hosts=("github.com",),
        )


def test_empty_initial_hosts():
    with pytest.raises(ProviderPolicyError):
        ProviderPolicy(
            provider="test",
            initial_hosts=(),
        )


def test_duplicate_hosts():
    with pytest.raises(ProviderPolicyError):
        ProviderPolicy(
            provider="test",
            initial_hosts=(
                "github.com",
                "github.com",
            ),
        )


def test_mutable_host_list_rejected():
    with pytest.raises(ProviderPolicyError):
        ProviderPolicy(
            provider="test",
            initial_hosts=["github.com"],
        )


def test_select_provider():
    assert select_provider_policy(
        "speedy005", [POLICY]
    ) == POLICY


def test_unknown_provider():
    with pytest.raises(ProviderPolicyError):
        select_provider_policy(
            "unknown", [POLICY]
        )


def test_duplicate_provider():
    with pytest.raises(ProviderPolicyError):
        select_provider_policy(
            "speedy005", [POLICY, POLICY]
        )


def test_invalid_policy_entry():
    with pytest.raises(ProviderPolicyError):
        select_provider_policy(
            "speedy005", [None]
        )


def test_invalid_redirect_flag():
    with pytest.raises(ProviderPolicyError):
        POLICY.authorize(
            "https://github.com/archive",
            redirect=1,
        )
