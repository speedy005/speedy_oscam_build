"""Offline automatic prebuild branding integration."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services.build_info import (
    prebuild_branding as service,
)

from app.services.build_info.metadata import (
    BuildMetadata,
)

from app.services.build_info.preferences import (
    BrandingPreferences,
    BrandingTiming,
)

from app.services.build_info.settings import (
    BuildInfoError,
)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    preferences = BrandingPreferences(
        timing=BrandingTiming.BEFORE_BUILD,
    )

    preferences = replace(
        preferences,
        branding=replace(
            preferences.branding,
            enabled=True,
            c_build="by speedy005",
        ),
    )

    workspace = tmp_path / "workspace"
    backups = tmp_path / "backups"

    workspace.mkdir()
    backups.mkdir()

    transaction = Mock(
        return_value=SimpleNamespace(
            published=False,
            changed_files=("oscam.c",),
            backup_id="synthetic-backup",
        )
    )

    monkeypatch.setattr(
        service,
        "apply_branding_transaction",
        transaction,
    )

    arguments = {
        "workspace": workspace,
        "backup_dir": backups,
        "source_id": "test-source",
        "revision": "test-revision",
        "preferences": preferences,
        "toolchain_id": "test-arm",
        "command": [
            "make",
            "all",
            "EXTRA_CC_OPTS=-O2",
        ],
        "config_text": "",
    }

    return SimpleNamespace(
        arguments=arguments,
        preferences=preferences,
        transaction=transaction,
    )


def run(environment, **options):
    return service.prepare_prebuild_branding(
        **{
            **environment.arguments,
            **options,
        }
    )


def test_automatic_metadata(environment):
    result = run(environment)

    assert result["status"] == "preview"
    assert result["metadata"][
        "compiler_option"
    ] == "-O2"

    assert result["metadata"][
        "build_text"
    ] == "by speedy005"


def test_transaction_called(environment):
    run(environment)

    environment.transaction.assert_called_once()


def test_preview_default(environment):
    result = run(environment)

    assert result["published"] is False

    assert environment.transaction.call_args.kwargs[
        "publish"
    ] is False


def test_publication(environment):
    environment.transaction.return_value.published = True

    result = run(
        environment,
        publish=True,
    )

    assert result["status"] == "applied"
    assert result["published"] is True


def test_unchanged(environment):
    result = run(
        environment,
        publish=True,
    )

    assert result["status"] == "unchanged"


def test_disabled(environment):
    preferences = replace(
        environment.preferences,
        branding=replace(
            environment.preferences.branding,
            enabled=False,
        ),
    )

    result = run(
        environment,
        preferences=preferences,
    )

    assert result["reason"] == "disabled"

    environment.transaction.assert_not_called()


@pytest.mark.parametrize(
    "timing",
    [
        BrandingTiming.CHECKOUT,
        BrandingTiming.AFTER_REPO_PATCH,
        BrandingTiming.MANUAL,
    ],
)
def test_other_timing(environment, timing):
    preferences = replace(
        environment.preferences,
        timing=timing,
    )

    result = run(
        environment,
        preferences=preferences,
    )

    assert result["reason"] == "different_timing"

    environment.transaction.assert_not_called()


def test_no_enabled_files(environment):
    preferences = replace(
        environment.preferences,
        enable_c=False,
        enable_html=False,
    )

    result = run(
        environment,
        preferences=preferences,
    )

    assert result["reason"] == "no_enabled_files"

    environment.transaction.assert_not_called()


def test_html_only(environment):
    preferences = replace(
        environment.preferences,
        enable_c=False,
        enable_html=True,
    )

    result = run(
        environment,
        preferences=preferences,
        sysroot="/nonexistent-test-sysroot",
    )

    assert result["libraries"] is None

    arguments = (
        environment.transaction.call_args.kwargs
    )

    assert arguments["enable_c"] is False
    assert arguments["enable_html"] is True


def test_custom_color(environment):
    preferences = replace(
        environment.preferences,
        color="#ff0000",
    )

    run(
        environment,
        preferences=preferences,
    )

    assert environment.transaction.call_args.kwargs[
        "color"
    ] == "#ff0000"


def test_manual_metadata(environment):
    preferences = replace(
        environment.preferences,
        automatic_metadata=False,
    )

    metadata = BuildMetadata(
        build_text="Custom build",
        compiler_option="-Os",
    )

    result = run(
        environment,
        preferences=preferences,
        manual_metadata=metadata,
    )

    assert result["metadata"][
        "build_text"
    ] == "Custom build"


def test_missing_manual_metadata(environment):
    preferences = replace(
        environment.preferences,
        automatic_metadata=False,
    )

    with pytest.raises(BuildInfoError):
        run(
            environment,
            preferences=preferences,
        )

    environment.transaction.assert_not_called()


def test_library_metadata(environment, tmp_path):
    root = tmp_path / "sysroot"
    directory = root / "usr/lib/pkgconfig"

    directory.mkdir(parents=True)

    (directory / "openssl.pc").write_text(
        "Name: OpenSSL\n"
        "Description: Offline test\n"
        "Version: 3.6.5\n",
        encoding="utf-8",
    )

    result = run(
        environment,
        sysroot=root,
    )

    assert (
        "OpenSSL: 3.6.5 (Sysroot-Metadaten)"
        in result["metadata"]["libraries"]
    )


def test_source_identity_forwarded(environment):
    run(environment)

    arguments = (
        environment.transaction.call_args.kwargs
    )

    assert arguments["source_id"] == "test-source"
    assert arguments["revision"] == "test-revision"


def test_transaction_failure(environment):
    environment.transaction.side_effect = (
        BuildInfoError("Synthetic failure")
    )

    with pytest.raises(BuildInfoError):
        run(environment)


def test_invalid_publication(environment):
    with pytest.raises(BuildInfoError):
        run(environment, publish="yes")

    environment.transaction.assert_not_called()


def test_backup_identifier(environment):
    result = run(environment)

    assert result["backup_id"] == "synthetic-backup"


def test_missing_sysroot_not_guessed(environment):
    result = run(environment)

    assert result["libraries"] is None
    assert result["metadata"]["libraries"] == ()
