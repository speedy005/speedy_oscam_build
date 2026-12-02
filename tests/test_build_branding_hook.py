"""Offline tests for the managed build branding hook."""

from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import json
import pytest

from app.services.patch_manager.transaction import (
    PatchTransactionError,
)

from app.services.build_engine import (
    branding_hook as service,
)
from app.services.build_info.preferences import (
    BrandingPreferences,
    BrandingTiming,
)


BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path, monkeypatch):
    preferences = BrandingPreferences(
        timing=BrandingTiming.BEFORE_BUILD,
    )

    session = {
        "status": "running",
        "source_id": "test-source",
        "source_commit": "efe064ec",
        "toolchain": "native",
    }

    monitor = SimpleNamespace(
        log_dir=tmp_path / "logs",
        get_session=Mock(return_value=session),
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    workspaces = SimpleNamespace(
        validate_workspace=Mock(
            return_value=workspace
        ),
        open_workspace=Mock(
            return_value=nullcontext(123)
        ),
    )

    coordinator = SimpleNamespace(
        monitor=monitor,
        workspaces=workspaces,
    )

    loader = Mock(return_value=preferences)

    prepare = Mock(return_value={
        "status": "applied",
        "published": True,
        "backup_id": "test-backup",
    })

    monkeypatch.setattr(
        service, "load_preferences", loader
    )

    monkeypatch.setattr(
        service,
        "prepare_prebuild_branding",
        prepare,
    )

    monkeypatch.setattr(
        service,
        "resolve_build_source",
        Mock(return_value=tmp_path / "source"),
    )

    monkeypatch.setattr(
        service,
        "read_oscam_version",
        Mock(return_value={
            "commit": "efe064ec"
        }),
    )

    monkeypatch.setattr(
        service,
        "read_workspace_header",
        Mock(return_value="#define WITH_SSL 1"),
    )

    return SimpleNamespace(
        coordinator=coordinator,
        session=session,
        preferences=preferences,
        loader=loader,
        prepare=prepare,
        workspace=workspace,
        report=monitor.log_dir
        / "build_info"
        / f"{BUILD_ID}.json",
    )


def run(environment, build_id=BUILD_ID):
    return service.apply_prebuild_branding(
        environment.coordinator,
        build_id,
        ["make", "all"],
    )


def test_automatic_application(environment):
    result = run(environment)

    assert result["status"] == "applied"

    environment.prepare.assert_called_once()


def test_publication_enabled(environment):
    run(environment)

    assert environment.prepare.call_args.kwargs[
        "publish"
    ] is True


def test_workspace_forwarded(environment):
    run(environment)

    assert environment.prepare.call_args.args[
        0
    ] == environment.workspace


def test_source_identity(environment):
    run(environment)

    options = environment.prepare.call_args.kwargs

    assert options["source_id"] == "test-source"
    assert options["revision"] == "efe064ec"


def test_configuration_forwarded(environment):
    run(environment)

    assert environment.prepare.call_args.kwargs[
        "config_text"
    ] == "#define WITH_SSL 1"


def test_command_forwarded(environment):
    run(environment)

    assert environment.prepare.call_args.kwargs[
        "command"
    ] == ["make", "all"]


def test_native_no_host_fallback(environment):
    run(environment)

    assert "sysroot" not in (
        environment.prepare.call_args.kwargs
    )


def test_report_persisted(environment):
    run(environment)

    report = json.loads(
        environment.report.read_text()
    )

    assert report["build_id"] == BUILD_ID
    assert report["status"] == "applied"
    assert report["backup_id"] == "test-backup"


@pytest.mark.parametrize(
    "timing",
    [
        BrandingTiming.CHECKOUT,
        BrandingTiming.AFTER_REPO_PATCH,
        BrandingTiming.MANUAL,
    ],
)
def test_other_timing(environment, timing):
    environment.loader.return_value = replace(
        environment.preferences,
        timing=timing,
    )

    assert run(environment)["status"] == "skipped"

    environment.prepare.assert_not_called()


def test_disabled(environment):
    environment.loader.return_value = replace(
        environment.preferences,
        branding=replace(
            environment.preferences.branding,
            enabled=False,
        ),
    )

    assert run(environment)["status"] == "skipped"

    environment.prepare.assert_not_called()


def test_no_selected_files(environment):
    environment.loader.return_value = replace(
        environment.preferences,
        enable_c=False,
        enable_html=False,
    )

    assert run(environment)["status"] == "skipped"

    environment.prepare.assert_not_called()


def test_invalid_build_id(environment):
    with pytest.raises(ValueError):
        run(environment, "../invalid")

    environment.prepare.assert_not_called()


def test_finished_build(environment):
    environment.session["status"] = "success"

    with pytest.raises(ValueError):
        run(environment)

    environment.prepare.assert_not_called()


def test_missing_revision(environment):
    environment.session["source_commit"] = None

    with pytest.raises(ValueError):
        run(environment)

    environment.prepare.assert_not_called()


def test_branding_uses_persisted_commit(
    environment, monkeypatch
):
    reader = Mock(
        side_effect=AssertionError(
            "Live source must not be read."
        )
    )

    monkeypatch.setattr(
        service, "read_oscam_version", reader
    )

    environment.session["source_commit"] = (
        "1234abcd"
    )

    run(environment)

    assert environment.prepare.call_args.kwargs[
        "revision"
    ] == "1234abcd"

    reader.assert_not_called()



def test_branding_failure_propagated(environment):
    environment.prepare.side_effect = ValueError(
        "Synthetic branding failure"
    )

    with pytest.raises(ValueError):
        run(environment)

    assert not environment.report.exists()


# Automatic patch metadata integration.

from app.services.patch_manager.marker import (
    AppliedPatch,
    PatchMarkerError,
    MARKER_NAME,
    mark_patched,
)

from app.services.build_info.automatic import (
    collect_build_metadata,
)


def create_test_marker(environment):
    return mark_patched(
        environment.workspace,
        (
            AppliedPatch(
                "emu.patch", "a" * 64
            ),
            AppliedPatch(
                "icam.patch", "b" * 64
            ),
            AppliedPatch(
                "speedy005.patch", "c" * 64
            ),
        ),
    )


def test_patch_marker_forwarded(environment):
    marker = create_test_marker(environment)

    run(environment)

    assert environment.prepare.call_args.kwargs[
        "patch_marker"
    ] == marker


def test_patch_order_preserved(environment):
    create_test_marker(environment)

    run(environment)

    marker = environment.prepare.call_args.kwargs[
        "patch_marker"
    ]

    assert tuple(
        patch.name for patch in marker.patches
    ) == (
        "emu.patch",
        "icam.patch",
        "speedy005.patch",
    )


def test_patch_checksums_persisted(environment):
    marker = create_test_marker(environment)

    run(environment)

    report = json.loads(
        environment.report.read_text()
    )

    assert report["patch_marker"] == (
        marker.to_dict()
    )


def test_missing_patch_marker(environment):
    run(environment)

    assert environment.prepare.call_args.kwargs[
        "patch_marker"
    ] is None

    report = json.loads(
        environment.report.read_text()
    )

    assert report["patch_marker"] is None


def test_invalid_patch_marker(environment):
    (
        environment.workspace / MARKER_NAME
    ).write_text(
        "invalid JSON",
        encoding="utf-8",
    )

    with pytest.raises(PatchMarkerError):
        run(environment)

    environment.prepare.assert_not_called()

    assert not environment.report.exists()


def test_symlink_patch_marker(
    environment, tmp_path
):
    target = tmp_path / "external-marker.json"

    target.write_text(
        "{}",
        encoding="utf-8",
    )

    (
        environment.workspace / MARKER_NAME
    ).symlink_to(target)

    with pytest.raises(
        PatchTransactionError,
        match="Staged workspace validation failed",
    ):
        run(environment)

    environment.prepare.assert_not_called()


def test_invalid_patch_checksum(environment):
    (
        environment.workspace / MARKER_NAME
    ).write_text(
        json.dumps({
            "version": 1,
            "patches": [
                {
                    "name": "emu.patch",
                    "sha256": "invalid",
                }
            ],
        }),
        encoding="utf-8",
    )

    with pytest.raises(PatchMarkerError):
        run(environment)

    environment.prepare.assert_not_called()


def test_disabled_branding_ignores_marker(
    environment
):
    (
        environment.workspace / MARKER_NAME
    ).write_text("invalid JSON")

    environment.loader.return_value = replace(
        environment.preferences,
        branding=replace(
            environment.preferences.branding,
            enabled=False,
        ),
    )

    assert run(environment)["status"] == "skipped"

    environment.prepare.assert_not_called()


def test_html_only_ignores_patch_marker(
    environment
):
    (
        environment.workspace / MARKER_NAME
    ).write_text("invalid JSON")

    environment.loader.return_value = replace(
        environment.preferences,
        enable_c=False,
        enable_html=True,
    )

    run(environment)

    assert environment.prepare.call_args.kwargs[
        "patch_marker"
    ] is None


def test_patch_names_in_build_metadata(
    environment
):
    create_test_marker(environment)

    run(environment)

    marker = environment.prepare.call_args.kwargs[
        "patch_marker"
    ]

    metadata = collect_build_metadata(
        toolchain_id="native",
        command=["make", "all"],
        config_text="",
        patch_marker=marker,
    )

    assert metadata.patches == (
        "emu.patch",
        "icam.patch",
        "speedy005.patch",
    )
