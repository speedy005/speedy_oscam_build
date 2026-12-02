"""Offline tests for transactional force-patching."""

import json
import subprocess

import pytest

from app.services.patch_manager import (
    application,
    backup_storage,
    repatch,
)

from app.services.patch_manager.application import (
    PatchProcessResult,
)

from app.services.patch_manager.backup import (
    PatchBackupError,
    verify_backup,
)

from app.services.patch_manager.backup_storage import (
    store_backup,
)

from app.services.patch_manager.marker import (
    AppliedPatch,
    MARKER_NAME,
    mark_patched,
    read_patch_marker,
)

from app.services.patch_manager.repatch import (
    repatch_workspace,
)

from app.services.patch_manager.service import (
    discover_patches,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
)


@pytest.fixture(autouse=True)
def offline_operations(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real operation forbidden.")

    def simulated_publish(staged, destination):
        if destination.exists():
            raise FileExistsError(destination)
        staged.rename(destination)

    def simulated_exchange(original, staged):
        # Test-only exchange, not an atomic implementation.
        temporary = original.with_name(
            original.name + "-test-exchange"
        )

        assert not temporary.exists()

        original.rename(temporary)
        staged.rename(original)
        temporary.rename(staged)

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)

    monkeypatch.setattr(
        backup_storage,
        "publish_checkout_exclusive",
        simulated_publish,
    )

    monkeypatch.setattr(
        application,
        "exchange_workspaces",
        simulated_exchange,
    )

    monkeypatch.setattr(
        repatch,
        "exchange_workspaces",
        forbidden,
    )


@pytest.fixture
def environment(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    backups = tmp_path / "backups"
    backups.mkdir()

    directory = tmp_path / "patches"
    directory.mkdir()

    (workspace / "oscam.c").write_bytes(b"original\n")

    stored = store_backup(
        workspace,
        backups,
        source_id="oscam",
        revision="a" * 40,
    )

    (workspace / "oscam.c").write_bytes(b"old patch\n")

    mark_patched(
        workspace,
        (AppliedPatch("old.patch", "b" * 64),),
    )

    (directory / "new.patch").write_bytes(
        b"--- a/oscam.c\n"
        b"+++ b/oscam.c\n"
        b"@@ -1 +1 @@\n"
        b"-original\n"
        b"+new patch\n"
    )

    return (
        workspace,
        backups,
        stored,
        discover_patches(directory),
    )


def runner(plan, dry_run, timeout):
    target = plan.workspace / "oscam.c"

    assert target.read_bytes() == b"original\n"

    if not dry_run:
        target.write_bytes(b"new patch\n")

    return PatchProcessResult(0)


def run_repatch(environment, **kwargs):
    workspace, backups, stored, patches = environment

    options = {
        "expected_source_id": "oscam",
        "expected_revision": "a" * 40,
        "runner": runner,
    }

    options.update(kwargs)

    selected = options.pop("patches", patches)

    return repatch_workspace(
        workspace,
        backups,
        stored.backup_id,
        selected,
        **options,
    )


def test_repatch_simulation(environment):
    result = run_repatch(environment)

    assert result.successful
    assert result.previously_patched
    assert not result.published
    assert result.application.finalized


def test_original_preserved(environment):
    workspace = environment[0]

    run_repatch(environment)

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"old patch\n"

    assert (
        read_patch_marker(workspace).patches[0].name
        == "old.patch"
    )


def test_clean_backup_used(environment):
    calls = []

    def recording_runner(plan, dry_run, timeout):
        calls.append(dry_run)
        return runner(plan, dry_run, timeout)

    result = run_repatch(
        environment,
        runner=recording_runner,
    )

    assert result.successful
    assert calls == [True, False]


def test_repatch_publication(environment, monkeypatch):
    workspace = environment[0]
    calls = []

    def simulated_exchange(original, staged):
        assert original == workspace

        assert (
            original / "oscam.c"
        ).read_bytes() == b"old patch\n"

        assert (
            staged / "oscam.c"
        ).read_bytes() == b"new patch\n"

        assert (
            read_patch_marker(staged).patches[0].name
            == "new.patch"
        )

        calls.append(staged)

    monkeypatch.setattr(
        repatch,
        "exchange_workspaces",
        simulated_exchange,
    )

    result = run_repatch(environment, publish=True)

    assert result.successful
    assert result.published
    assert len(calls) == 1


@pytest.mark.parametrize("failure_phase", [
    "check", "apply",
])
def test_failed_patch_preserves_original(
    environment, failure_phase
):
    workspace = environment[0]

    def failing_runner(plan, dry_run, timeout):
        if dry_run and failure_phase == "check":
            return PatchProcessResult(1)

        if not dry_run and failure_phase == "apply":
            (plan.workspace / "oscam.c").write_bytes(
                b"partial modification\n"
            )
            return PatchProcessResult(1)

        return PatchProcessResult(0)

    result = run_repatch(
        environment,
        runner=failing_runner,
        publish=True,
    )

    assert not result.successful
    assert not result.published

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"old patch\n"

    assert (
        read_patch_marker(workspace).patches[0].name
        == "old.patch"
    )


def test_backup_preserved(environment):
    stored = environment[2]

    run_repatch(environment)

    verify_backup(
        stored.path / "workspace",
        stored.identity,
    )


def test_corrupt_backup(environment):
    stored = environment[2]

    (stored.path / "workspace" / "oscam.c").write_bytes(
        b"corrupt\n"
    )

    with pytest.raises(PatchBackupError):
        run_repatch(environment, publish=True)


def test_wrong_source(environment):
    with pytest.raises(PatchBackupError):
        run_repatch(
            environment,
            expected_source_id="other",
        )


def test_wrong_revision(environment):
    with pytest.raises(PatchBackupError):
        run_repatch(
            environment,
            expected_revision="c" * 40,
        )


def test_empty_selection(environment):
    with pytest.raises(PatchBackupError):
        run_repatch(environment, patches=[])


def test_staging_cleanup(environment):
    workspace = environment[0]

    run_repatch(environment)

    assert not list(
        workspace.parent.glob(".patch-repatch-*")
    )


def test_json_report(environment):
    result = run_repatch(environment)
    data = result.to_dict()

    assert json.loads(json.dumps(data)) == data
    assert data["successful"] is True
    assert data["published"] is False


def test_unpatched_workspace(environment):
    workspace = environment[0]

    (workspace / MARKER_NAME).unlink()

    result = run_repatch(environment)

    assert result.successful
    assert not result.previously_patched


@pytest.mark.parametrize("value", [
    None, 1, "true",
])
def test_invalid_publish(environment, value):
    with pytest.raises(PatchBackupError):
        run_repatch(environment, publish=value)


@pytest.mark.parametrize("value", [
    None, 1, "true",
])
def test_invalid_webif(environment, value):
    with pytest.raises(PatchBackupError):
        run_repatch(environment, webif=value)


def test_publication_failure(environment, monkeypatch):
    workspace = environment[0]

    def fail(*args):
        raise OSError("Simulated exchange failure")

    monkeypatch.setattr(
        repatch,
        "exchange_workspaces",
        fail,
    )

    with pytest.raises(PatchBackupError):
        run_repatch(environment, publish=True)

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"old patch\n"


def test_concurrent_modification(environment):
    workspace = environment[0]

    def modifying_runner(plan, dry_run, timeout):
        if not dry_run:
            (workspace / "oscam.c").write_bytes(
                b"external modification\n"
            )

        return runner(plan, dry_run, timeout)

    with pytest.raises(PatchTransactionError):
        run_repatch(
            environment,
            runner=modifying_runner,
            publish=True,
        )


def test_webif_failure_preserves_original(environment):
    workspace = environment[0]

    result = run_repatch(
        environment,
        webif=True,
        publish=True,
    )

    assert not result.successful
    assert not result.published

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"old patch\n"
