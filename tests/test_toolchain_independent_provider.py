"""Offline independent provider authorization tests."""

import os
import socket
import subprocess

import pytest

from app.services.download_engine.providers import (
    ProviderPolicyError,
    select_provider_policy,
)

from app.services.toolchain_manager.provider_config import (
    PROVIDER_POLICIES,
)


@pytest.fixture(autouse=True)
def block_external_operations(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("External operation forbidden.")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(os, "system", blocked)


def test_bootlin_provider_available():
    policy = select_provider_policy(
        "bootlin", PROVIDER_POLICIES
    )

    assert policy.initial_hosts == (
        "toolchains.bootlin.com",
    )
    assert policy.redirect_hosts == ()


def test_bootlin_https_authorized():
    policy = select_provider_policy(
        "bootlin", PROVIDER_POLICIES
    )

    assert policy.authorize(
        "https://toolchains.bootlin.com/test.tar.xz"
    ) == "toolchains.bootlin.com"


@pytest.mark.parametrize("url", [
    "http://toolchains.bootlin.com/test.tar.xz",
    "https://github.com/test.tar.xz",
    "https://release-assets.githubusercontent.com/test.tar.xz",
    "https://simplebuild.dedyn.io/test.tar.xz",
    "https://toolchains.bootlin.com.example.org/test.tar.xz",
    "https://127.0.0.1/test.tar.xz",
    "https://toolchains.bootlin.com:8080/test.tar.xz",
    "https://user@toolchains.bootlin.com/test.tar.xz",
])
def test_unauthorized_source_rejected(url):
    policy = select_provider_policy(
        "bootlin", PROVIDER_POLICIES
    )

    with pytest.raises(ProviderPolicyError):
        policy.authorize(url)


def test_external_redirect_rejected():
    policy = select_provider_policy(
        "bootlin", PROVIDER_POLICIES
    )

    with pytest.raises(ProviderPolicyError):
        policy.authorize(
            "https://github.com/test.tar.xz",
            redirect=True,
        )


def test_same_host_redirect_allowed():
    policy = select_provider_policy(
        "bootlin", PROVIDER_POLICIES
    )

    assert policy.authorize(
        "https://toolchains.bootlin.com/test.tar.xz",
        redirect=True,
    ) == "toolchains.bootlin.com"


def test_existing_provider_preserved():
    policy = select_provider_policy(
        "speedy005", PROVIDER_POLICIES
    )

    assert policy.initial_hosts == ("github.com",)

    assert policy.redirect_hosts == (
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
    )


def test_provider_ids_unique():
    ids = [
        policy.provider
        for policy in PROVIDER_POLICIES
    ]

    assert len(ids) == len(set(ids))


def test_unknown_provider_rejected():
    with pytest.raises(ProviderPolicyError):
        select_provider_policy(
            "unknown", PROVIDER_POLICIES
        )
