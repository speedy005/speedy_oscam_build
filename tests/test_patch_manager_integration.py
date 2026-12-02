"""Offline integration tests for patch finalization."""

import hashlib
import json
import subprocess

import pytest

from app.services.patch_manager import application

from app.services.patch_manager.application import (
    PatchProcessResult,
    apply_patch_sequence,
)

from app.services.patch_manager.marker import (
    AppliedPatch,
    MARKER_NAME,
    mark_patched,
    read_patch_marker,
)

from app.services.patch_manager.service import (
    discover_patches,
    prepare_patch,
    PatchManagerError,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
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


@pytest.fixture(autouse=True)
def prevent_real_operations(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real operation forbidden.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)

    monkeypatch.setattr(
        application, "exchange_workspaces", forbidden
    )


@pytest.fixture
def environment(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    (workspace / "config.h").write_bytes(CONFIG)
    (workspace / "oscam.c").write_bytes(OSCAM)
    (workspace / "module.c").write_bytes(b"original\n")

    directory = tmp_path / "patches"
    directory.mkdir()

    (directory / "oscam-emu.patch").write_bytes(
        b"--- a/module.c\n"
        b"+++ b/module.c\n"
        b"@@ -1 +1 @@\n"
        b"-original\n"
        b"+patched\n"
    )

    return workspace, discover_patches(directory)


def runner(plan, dry_run, timeout):
    if not dry_run:
        (plan.workspace / "module.c").write_bytes(
            b"patched\n"
        )

    return PatchProcessResult(0)


def test_automatic_finalization(environment):
    workspace, patches = environment

    report = apply_patch_sequence(
        workspace, patches, runner=runner
    )

    assert report.successful
    assert report.finalized
    assert not report.webif_enabled
    assert not report.webif_changed
    assert report.finalization_error is None
    assert not report.published


def test_simulation_preserves_original(environment):
    workspace, patches = environment

    report = apply_patch_sequence(
        workspace, patches,
        runner=runner, webif=True
    )

    assert report.successful
    assert report.finalized
    assert report.webif_changed

    assert not (workspace / MARKER_NAME).exists()
    assert (workspace / "config.h").read_bytes() == CONFIG
    assert (workspace / "oscam.c").read_bytes() == OSCAM
    assert (workspace / "module.c").read_bytes() == b"original\n"


@pytest.mark.parametrize("webif", [False, True])
def test_finalization_before_publication(
    environment, monkeypatch, webif
):
    workspace, patches = environment
    calls = []

    def simulated_exchange(original, staged):
        marker = read_patch_marker(staged)

        assert marker is not None
        assert marker.patches[0].name == "oscam-emu.patch"

        expected = hashlib.sha256(
            patches[0].path.read_bytes()
        ).hexdigest()

        assert marker.patches[0].sha256 == expected

        assert (
            b"NITROPATCHED" in (staged / "config.h").read_bytes()
        ) == webif

        assert (
            b"NITROPATCHED" in (staged / "oscam.c").read_bytes()
        ) == webif

        assert not (original / MARKER_NAME).exists()
        calls.append(staged)

    monkeypatch.setattr(
        application,
        "exchange_workspaces",
        simulated_exchange,
    )

    report = apply_patch_sequence(
        workspace, patches,
        runner=runner,
        publish=True,
        webif=webif,
    )

    assert report.successful
    assert report.finalized
    assert report.published
    assert report.webif_changed == webif
    assert len(calls) == 1


def test_existing_marker_prevents_execution(environment):
    workspace, patches = environment

    mark_patched(
        workspace,
        (AppliedPatch("old.patch", "a" * 64),),
    )

    def forbidden(*args):
        pytest.fail("Already patched workspace executed.")

    with pytest.raises(
        PatchTransactionError,
        match="already patched",
    ):
        apply_patch_sequence(
            workspace, patches, runner=forbidden
        )


def test_corrupt_marker_prevents_execution(environment):
    workspace, patches = environment

    (workspace / MARKER_NAME).write_bytes(b"invalid")

    def forbidden(*args):
        pytest.fail("Invalid marker was ignored.")

    with pytest.raises(PatchTransactionError):
        apply_patch_sequence(
            workspace, patches, runner=forbidden
        )


def test_webif_failure_prevents_publication(environment):
    workspace, patches = environment

    (workspace / "oscam.c").write_bytes(b"invalid")

    report = apply_patch_sequence(
        workspace, patches,
        runner=runner,
        publish=True,
        webif=True,
    )

    assert not report.successful
    assert report.rolled_back
    assert not report.published
    assert not report.finalized
    assert report.finalization_error
    assert report.publication_error is None
    assert not (workspace / MARKER_NAME).exists()


def test_patch_failure_prevents_finalization(
    environment, monkeypatch
):
    workspace, patches = environment

    def forbidden(*args, **kwargs):
        pytest.fail("Failed patch was finalized.")

    monkeypatch.setattr(
        application,
        "finalize_staged_patches",
        forbidden,
    )

    report = apply_patch_sequence(
        workspace, patches,
        runner=lambda *args: PatchProcessResult(1),
        publish=True,
    )

    assert not report.successful
    assert not report.finalized
    assert not report.published


def test_finalization_write_failure(
    environment, monkeypatch
):
    workspace, patches = environment

    def fail(*args, **kwargs):
        raise OSError("Simulated write failure")

    monkeypatch.setattr(
        application,
        "finalize_staged_patches",
        fail,
    )

    report = apply_patch_sequence(
        workspace, patches,
        runner=runner,
        publish=True,
    )

    assert report.rolled_back
    assert not report.finalized
    assert not report.published
    assert report.finalization_error == "Simulated write failure"


@pytest.mark.parametrize("value", [None, 1, "true"])
def test_invalid_webif_option(environment, value):
    workspace, patches = environment

    with pytest.raises(PatchManagerError):
        apply_patch_sequence(
            workspace, patches,
            runner=runner, webif=value
        )


@pytest.mark.parametrize("name", [
    ".speedy-patched.json",
    ".SPEEDY-PATCHED.JSON",
])
def test_protected_marker_target(environment, name):
    workspace, patches = environment

    patches[0].path.write_text(
        "--- /dev/null\n"
        f"+++ b/{name}\n"
        "@@ -0,0 +1 @@\n"
        "+fake marker\n",
        encoding="utf-8",
    )

    with pytest.raises(PatchManagerError):
        prepare_patch(patches[0], workspace)


def test_empty_selection_not_finalized(environment):
    workspace, patches = environment

    report = apply_patch_sequence(
        workspace, [],
        runner=runner,
        publish=True,
        webif=True,
    )

    assert report.successful
    assert not report.finalized
    assert not report.published
    assert not (workspace / MARKER_NAME).exists()


def test_extended_json_report(environment):
    workspace, patches = environment

    report = apply_patch_sequence(
        workspace, patches,
        runner=runner,
        webif=True,
    )

    data = report.to_dict()

    assert json.loads(json.dumps(data)) == data
    assert data["finalized"] is True
    assert data["webif_enabled"] is True
    assert data["webif_changed"] is True
    assert data["finalization_error"] is None
