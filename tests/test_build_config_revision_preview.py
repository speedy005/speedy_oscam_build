"""Offline tests for revision-bound configuration previews."""

from contextlib import contextmanager
from pathlib import Path

import pytest

from app.services.build_engine import config_studio
from app.services.build_engine.config_editor import (
    ConfigEditorError,
)
from app.services.build_engine.config_toolchain import (
    inspect_recipe_context,
)
from app.api.routes.builds import ConfigurationPreviewRequest


BUILD_ID = "a" * 32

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

COMMAND = [
    "make",
    "all",
    "CROSS=arm-linux-gnueabihf-",
    "CROSS_DIR=/example/bin/",
]


@pytest.fixture
def studio(monkeypatch):
    context = inspect_recipe_context(
        "example-arm",
        COMMAND,
    )

    @contextmanager
    def access(*args, **kwargs):
        yield HEADER, SCRIPT

    monkeypatch.setattr(
        config_studio,
        "configuration_access",
        access,
    )

    monkeypatch.setattr(
        config_studio,
        "resolve_studio_toolchain",
        lambda *_: (context["configured_flags"], context),
    )

    monkeypatch.setattr(
        config_studio,
        "inspect_studio_library_inventory",
        lambda *_: {
            "status": "unavailable",
            "records": [],
        },
    )

    result = config_studio.inspect_configuration_studio(
        BUILD_ID
    )

    return context, result["revision"]


def preview(studio, **overrides):
    revision = studio[1]

    options = {
        "expected_sha256": revision["config_sha256"],
        "expected_rules_sha256": revision["rules_sha256"],
        "expected_recipe_sha256": revision["recipe_sha256"],
    }

    options.update(overrides)

    return config_studio.preview_configuration_studio(
        BUILD_ID,
        {"MODULE_STREAMRELAY": True},
        **options,
    )


def test_revision_verified(studio):
    result = preview(studio)

    assert result["revision_verified"] is True
    assert result["revision"] == studio[1]


def test_recipe_changed(studio):
    studio[0]["recipe_sha256"] = "f" * 64

    with pytest.raises(
        ConfigEditorError,
        match="Build recipe changed",
    ):
        preview(studio)


def test_configuration_changed(studio):
    with pytest.raises(ConfigEditorError):
        preview(studio, expected_sha256="f" * 64)


def test_rules_changed(studio):
    with pytest.raises(ConfigEditorError):
        preview(studio, expected_rules_sha256="f" * 64)


def test_unresolved_profile(studio):
    studio[0]["profile_resolved"] = False

    with pytest.raises(ConfigEditorError):
        preview(studio)


def test_legacy_preview_not_verified(studio):
    result = preview(
        studio,
        expected_recipe_sha256=None,
    )

    assert result["revision_verified"] is False


def test_preview_remains_read_only(studio):
    result = preview(studio)

    assert result["workspace_modified"] is False
    assert result["write_supported"] is False


def test_libdvbcsa_requirement(studio):
    result = preview(studio)

    assert "libdvbcsa" in (
        result["candidate_libraries"]["external_libraries"]
    )


def test_api_accepts_recipe_checksum(studio):
    revision = studio[1]

    request = ConfigurationPreviewRequest(
        changes={},
        expected_sha256=revision["config_sha256"],
        expected_rules_sha256=revision["rules_sha256"],
        expected_recipe_sha256=revision["recipe_sha256"],
    )

    assert request.expected_recipe_sha256 == (
        revision["recipe_sha256"]
    )


@pytest.mark.parametrize("value", [
    "",
    "a" * 63,
    "a" * 65,
    "g" * 64,
    "A" * 64,
    True,
    123,
])
def test_api_rejects_invalid_recipe_checksum(value):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ConfigurationPreviewRequest(
            changes={},
            expected_sha256="a" * 64,
            expected_rules_sha256="b" * 64,
            expected_recipe_sha256=value,
        )


def test_frontend_sends_recipe_checksum():
    js = Path(
        "app/frontend/js/configuration-studio.js"
    ).read_text(encoding="utf-8")

    assert (
        "expected_recipe_sha256: "
        "current.revision.recipe_sha256"
    ) in js


def test_frontend_requires_revision():
    js = Path(
        "app/frontend/js/configuration-studio.js"
    ).read_text(encoding="utf-8")

    assert "busy || !current || !current.revision" in js
