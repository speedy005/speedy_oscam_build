"""Ensure library inspection does not nest workspace locks."""

from contextlib import contextmanager

import pytest

from app.services.build_engine import config_studio


HEADER = (
    "#define WEBIF 1\n"
    "//#define MODULE_STREAMRELAY 1\n"
)

SCRIPT = (
    'addons="WEBIF"\n'
    'protocols="MODULE_STREAMRELAY"\n'
    'readers=""\n'
    'card_readers=""\n'
)

BUILD_ID = "a" * 32


@pytest.fixture
def events(monkeypatch):
    events = []

    @contextmanager
    def workspace(*args, **kwargs):
        events.append("workspace_locked")

        try:
            yield HEADER, SCRIPT
        finally:
            events.append("workspace_released")

    def inventory(*args, **kwargs):
        assert events[-1] == "workspace_released"

        events.append("library_inspection")

        return {
            "status": "unavailable",
            "records": [],
        }

    monkeypatch.setattr(
        config_studio,
        "configuration_access",
        workspace,
    )

    monkeypatch.setattr(
        config_studio,
        "resolve_studio_toolchain",
        lambda *_: (
            [],
            {"profile_resolved": False},
        ),
    )

    monkeypatch.setattr(
        config_studio,
        "inspect_studio_library_inventory",
        inventory,
    )

    return events


def test_inspection_releases_workspace_first(events):
    result = config_studio.inspect_configuration_studio(
        BUILD_ID
    )

    assert result["successful"] is True

    assert events == [
        "workspace_locked",
        "workspace_released",
        "library_inspection",
    ]


def test_preview_releases_workspace_first(events):
    import hashlib

    result = config_studio.preview_configuration_studio(
        BUILD_ID,
        {"MODULE_STREAMRELAY": True},
        expected_sha256=hashlib.sha256(
            HEADER.encode()
        ).hexdigest(),
        expected_rules_sha256=hashlib.sha256(
            SCRIPT.encode()
        ).hexdigest(),
    )

    assert result["successful"] is True

    assert events == [
        "workspace_locked",
        "workspace_released",
        "library_inspection",
    ]

    assert "libdvbcsa" in (
        result["candidate_libraries"]["external_libraries"]
    )


def test_failed_preview_skips_inventory(events):
    with pytest.raises(ValueError):
        config_studio.preview_configuration_studio(
            BUILD_ID,
            {},
            expected_sha256="f" * 64,
            expected_rules_sha256="f" * 64,
        )

    assert events == [
        "workspace_locked",
        "workspace_released",
    ]
