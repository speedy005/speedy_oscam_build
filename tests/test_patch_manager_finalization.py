"""Offline tests for staged patch finalization."""

import os

import pytest

from app.services.patch_manager.marker import (
    AppliedPatch,
    MARKER_NAME,
    read_patch_marker,
)

from app.services.patch_manager.finalization import (
    PatchFinalizationError,
    finalize_staged_patches,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
    stage_patch_workspace,
)


CONFIG = (
    b"#ifndef OSCAM_CONFIG_H_\n"
    b"#define OSCAM_CONFIG_H_\n"
    b"#endif //OSCAM_CONFIG_H_\n"
)

OSCAM = (
    b"#ifdef WEBIF\n"
    b'\tfprintf(fp, "WebifPort:      %d\\n", cfg.http_port);\n'
    b"#endif\n"
)


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()

    (root / "config.h").write_bytes(CONFIG)
    (root / "oscam.c").write_bytes(OSCAM)

    return root


@pytest.fixture
def patches():
    return (
        AppliedPatch("oscam-emu.patch", "a" * 64),
        AppliedPatch("custom.patch", "b" * 64),
    )


def test_marker_only(workspace, patches):
    result = finalize_staged_patches(
        workspace, patches
    )

    assert result.marker.patches == patches
    assert not result.webif_enabled
    assert not result.webif_changed

    assert read_patch_marker(workspace) == result.marker


def test_disabled_webif_preserves_sources(
    workspace, patches
):
    finalize_staged_patches(workspace, patches)

    assert (workspace / "config.h").read_bytes() == CONFIG
    assert (workspace / "oscam.c").read_bytes() == OSCAM


def test_enabled_webif(workspace, patches):
    result = finalize_staged_patches(
        workspace, patches, webif=True
    )

    assert result.webif_enabled
    assert result.webif_changed

    assert b"#define NITROPATCHED" in (
        workspace / "config.h"
    ).read_bytes()

    assert b"#ifdef NITROPATCHED" in (
        workspace / "oscam.c"
    ).read_bytes()


def test_all_patch_names(workspace, patches):
    finalize_staged_patches(
        workspace, patches, webif=True
    )

    data = (workspace / "config.h").read_bytes()

    assert rb"oscam-emu.patch\n\t\tcustom.patch" in data


def test_marker_checksums(workspace, patches):
    finalize_staged_patches(workspace, patches)

    marker = read_patch_marker(workspace)

    assert marker.patches[0].sha256 == "a" * 64
    assert marker.patches[1].sha256 == "b" * 64


def test_existing_marker_rejected(workspace, patches):
    finalize_staged_patches(workspace, patches)

    before = (workspace / MARKER_NAME).read_bytes()

    with pytest.raises(PatchFinalizationError):
        finalize_staged_patches(
            workspace, patches, webif=True
        )

    assert (workspace / MARKER_NAME).read_bytes() == before
    assert (workspace / "config.h").read_bytes() == CONFIG


@pytest.mark.parametrize("filename", [
    "config.h", "oscam.c",
])
def test_missing_source(workspace, patches, filename):
    (workspace / filename).unlink()

    with pytest.raises(PatchFinalizationError):
        finalize_staged_patches(
            workspace, patches, webif=True
        )

    assert not (workspace / MARKER_NAME).exists()


def test_missing_anchor(workspace, patches):
    (workspace / "oscam.c").write_bytes(
        b"int main(void);\n"
    )

    with pytest.raises(PatchTransactionError):
        finalize_staged_patches(
            workspace, patches, webif=True
        )

    assert (workspace / "config.h").read_bytes() == CONFIG
    assert not (workspace / MARKER_NAME).exists()


def test_empty_patch_list(workspace):
    with pytest.raises(PatchTransactionError):
        finalize_staged_patches(
            workspace, (), webif=True
        )

    assert (workspace / "config.h").read_bytes() == CONFIG


@pytest.mark.parametrize("value", [
    None, 1, "true",
])
def test_invalid_webif_option(workspace, patches, value):
    with pytest.raises(PatchFinalizationError):
        finalize_staged_patches(
            workspace, patches, webif=value
        )


def test_source_permissions_preserved(workspace, patches):
    target = workspace / "oscam.c"
    target.chmod(0o640)

    finalize_staged_patches(
        workspace, patches, webif=True
    )

    assert target.stat().st_mode & 0o777 == 0o640


def test_symlink_rejected(workspace, patches):
    outside = workspace.parent / "outside.h"
    outside.write_bytes(CONFIG)

    target = workspace / "config.h"
    target.unlink()
    target.symlink_to(outside)

    with pytest.raises(PatchTransactionError):
        finalize_staged_patches(
            workspace, patches, webif=True
        )

    assert outside.read_bytes() == CONFIG


def test_hardlink_rejected(workspace, patches):
    outside = workspace.parent / "outside.h"

    os.link(workspace / "config.h", outside)

    with pytest.raises(PatchTransactionError):
        finalize_staged_patches(
            workspace, patches, webif=True
        )

    assert outside.read_bytes() == CONFIG


def test_staged_success_preserves_original(
    workspace, patches
):
    with stage_patch_workspace(workspace) as staged:
        finalize_staged_patches(
            staged, patches, webif=True
        )

        assert (staged / MARKER_NAME).exists()
        assert b"NITROPATCHED" in (
            staged / "config.h"
        ).read_bytes()

    assert not staged.exists()
    assert not (workspace / MARKER_NAME).exists()
    assert (workspace / "config.h").read_bytes() == CONFIG
    assert (workspace / "oscam.c").read_bytes() == OSCAM


def test_staged_failure_preserves_original(
    workspace, patches
):
    with pytest.raises(PatchTransactionError):
        with stage_patch_workspace(workspace) as staged:
            (staged / "oscam.c").write_bytes(b"invalid")

            finalize_staged_patches(
                staged, patches, webif=True
            )

    assert not staged.exists()
    assert not (workspace / MARKER_NAME).exists()
    assert (workspace / "config.h").read_bytes() == CONFIG
    assert (workspace / "oscam.c").read_bytes() == OSCAM


def test_partial_write_failure_discards_stage(
    workspace, patches, monkeypatch
):
    from app.services.patch_manager import finalization

    original_write = finalization._write_source

    def failing_write(path, original, replacement):
        if path.name == "oscam.c":
            raise PatchFinalizationError(
                "Simulated write failure."
            )

        original_write(path, original, replacement)

    monkeypatch.setattr(
        finalization,
        "_write_source",
        failing_write,
    )

    with pytest.raises(PatchFinalizationError):
        with stage_patch_workspace(workspace) as staged:
            finalize_staged_patches(
                staged, patches, webif=True
            )

    assert not staged.exists()
    assert (workspace / "config.h").read_bytes() == CONFIG
    assert (workspace / "oscam.c").read_bytes() == OSCAM
    assert not (workspace / MARKER_NAME).exists()
