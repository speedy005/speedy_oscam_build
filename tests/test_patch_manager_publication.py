"""Offline tests for transactional patch publication."""

import subprocess

import pytest

from app.services.patch_manager import (
    application as module,
)

from app.services.patch_manager.application import (
    PatchProcessResult,
    apply_patch_sequence,
)

from app.services.patch_manager.service import (
    PatchManagerError,
    discover_patches,
)

from app.services.patch_manager.workspace_lock import (
    WorkspaceBusyError,
    lock_workspace,
)

from app.services.patch_manager.workspace_exchange import (
    WorkspaceExchangeError,
)


@pytest.fixture(autouse=True)
def prevent_real_operations(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real operation forbidden.")

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )

    monkeypatch.setattr(
        module, "exchange_workspaces", forbidden
    )


@pytest.fixture
def environment(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    (workspace / "oscam.c").write_bytes(
        b"original\n"
    )

    patch_dir = tmp_path / "patches"
    patch_dir.mkdir()

    (patch_dir / "test.patch").write_bytes(
        b"--- a/oscam.c\n"
        b"+++ b/oscam.c\n"
        b"@@ -1 +1 @@\n"
        b"-original\n"
        b"+patched\n"
    )

    return workspace, discover_patches(
        patch_dir
    )


def successful_runner(plan, dry_run, timeout):
    if not dry_run:
        (plan.workspace / "oscam.c").write_bytes(
            b"patched\n"
        )

    return PatchProcessResult(
        returncode=0
    )


def test_publication_disabled_by_default(environment):
    workspace, patches = environment

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=successful_runner,
    )

    assert report.successful
    assert not report.published
    assert report.publication_error is None

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"original\n"


def test_successful_publication(
    environment, monkeypatch
):
    workspace, patches = environment
    calls = []

    def simulated_exchange(original, staged):
        assert original == workspace

        assert (
            original / "oscam.c"
        ).read_bytes() == b"original\n"

        assert (
            staged / "oscam.c"
        ).read_bytes() == b"patched\n"

        calls.append((original, staged))

        # Simulate the exchange using synthetic files.
        old = (original / "oscam.c").read_bytes()
        new = (staged / "oscam.c").read_bytes()

        (original / "oscam.c").write_bytes(new)
        (staged / "oscam.c").write_bytes(old)

    monkeypatch.setattr(
        module,
        "exchange_workspaces",
        simulated_exchange,
    )

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=successful_runner,
        publish=True,
    )

    assert report.successful
    assert report.published
    assert not report.rolled_back
    assert report.publication_error is None

    assert len(calls) == 1

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"patched\n"

    assert not calls[0][1].exists()


def test_failed_patch_prevents_publication(environment):
    workspace, patches = environment

    def runner(plan, dry_run, timeout):
        return PatchProcessResult(
            returncode=1
        )

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=runner,
        publish=True,
    )

    assert not report.successful
    assert report.rolled_back
    assert not report.published

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"original\n"


def test_exchange_failure(
    environment, monkeypatch
):
    workspace, patches = environment

    def fail(original, staged):
        raise WorkspaceExchangeError(
            "Simulated exchange failure"
        )

    monkeypatch.setattr(
        module, "exchange_workspaces", fail
    )

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=successful_runner,
        publish=True,
    )

    assert not report.successful
    assert not report.published
    assert report.rolled_back

    assert report.publication_error == (
        "Simulated exchange failure"
    )

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"original\n"


@pytest.mark.parametrize("change", [
    "modify",
    "create",
    "delete",
    "chmod",
])
def test_original_change_prevents_publication(
    environment, change
):
    workspace, patches = environment

    def runner(plan, dry_run, timeout):
        if not dry_run:
            successful_runner(
                plan, dry_run, timeout
            )

            original = workspace / "oscam.c"

            if change == "modify":
                original.write_bytes(
                    b"external change\n"
                )

            elif change == "create":
                (workspace / "new.c").touch()

            elif change == "delete":
                original.unlink()

            elif change == "chmod":
                original.chmod(0o700)

        return PatchProcessResult(
            returncode=0
        )

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=runner,
        publish=True,
    )

    assert not report.successful
    assert not report.published
    assert report.rolled_back
    assert report.publication_error

    if change == "modify":
        assert (
            workspace / "oscam.c"
        ).read_bytes() == b"external change\n"


def test_lock_held_during_patch_execution(environment):
    workspace, patches = environment

    def runner(plan, dry_run, timeout):
        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(workspace):
                pytest.fail("Workspace not locked.")

        return successful_runner(
            plan, dry_run, timeout
        )

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=runner,
    )

    assert report.successful


def test_lock_held_during_publication(
    environment, monkeypatch
):
    workspace, patches = environment

    def simulated_exchange(original, staged):
        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(original):
                pytest.fail("Workspace not locked.")

    monkeypatch.setattr(
        module,
        "exchange_workspaces",
        simulated_exchange,
    )

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=successful_runner,
        publish=True,
    )

    assert report.published


def test_busy_workspace_rejected(environment):
    workspace, patches = environment

    def forbidden(*args):
        pytest.fail("Runner must not start.")

    with lock_workspace(workspace):
        with pytest.raises(WorkspaceBusyError):
            apply_patch_sequence(
                workspace,
                patches,
                runner=forbidden,
                publish=True,
            )


def test_lock_released_after_success(environment):
    workspace, patches = environment

    apply_patch_sequence(
        workspace,
        patches,
        runner=successful_runner,
    )

    with lock_workspace(workspace):
        pass


def test_lock_released_after_failure(environment):
    workspace, patches = environment

    apply_patch_sequence(
        workspace,
        patches,
        runner=lambda *args: PatchProcessResult(
            returncode=1
        ),
    )

    with lock_workspace(workspace):
        pass


def test_empty_selection_not_published(environment):
    workspace, patches = environment

    report = apply_patch_sequence(
        workspace,
        [],
        runner=successful_runner,
        publish=True,
    )

    assert report.successful
    assert not report.published


@pytest.mark.parametrize("publish", [
    None, 1, "true",
])
def test_invalid_publication_flag(
    environment, publish
):
    workspace, patches = environment

    with pytest.raises(PatchManagerError):
        apply_patch_sequence(
            workspace,
            patches,
            runner=successful_runner,
            publish=publish,
        )


def test_publication_error_in_report(
    environment, monkeypatch
):
    workspace, patches = environment

    def fail(*args):
        raise WorkspaceExchangeError(
            "Publication unavailable"
        )

    monkeypatch.setattr(
        module, "exchange_workspaces", fail
    )

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=successful_runner,
        publish=True,
    )

    data = report.to_dict()

    assert data["published"] is False
    assert data["successful"] is False
    assert data["rolled_back"] is True

    assert data["publication_error"] == (
        "Publication unavailable"
    )
