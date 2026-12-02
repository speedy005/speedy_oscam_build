"""Local restore staging regression tests."""

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from installer.restore_local_staging import (
    create_isolated_restore_staging,
    verify_isolated_restore_staging,
    remove_empty_isolated_restore_staging,
    RestoreLocalStagingError,
)


@pytest.fixture
def sandbox():
    with TemporaryDirectory(
        prefix="speedy-restore-staging-"
    ) as directory:
        root = Path(directory).resolve()

        for name in (
            "program", "runtime", "control"
        ):
            (root / name).mkdir(mode=0o700)

        yield root


def test_create_local_staging(sandbox):
    staging = create_isolated_restore_staging(
        sandbox
    )

    assert not staging.production_authorized

    for scope in (
        staging.program, staging.runtime
    ):
        assert scope.workspace.is_dir()
        assert scope.incoming.is_dir()
        assert scope.rollback.is_dir()

        assert scope.workspace.parent == (
            scope.target.parent
        )


def test_separate_workspaces(sandbox):
    staging = create_isolated_restore_staging(
        sandbox
    )

    assert staging.program.workspace != (
        staging.runtime.workspace
    )


def test_unique_workspaces(sandbox):
    first = create_isolated_restore_staging(
        sandbox
    )

    second = create_isolated_restore_staging(
        sandbox
    )

    assert first.program.workspace != (
        second.program.workspace
    )

    assert first.runtime.workspace != (
        second.runtime.workspace
    )


def test_same_device_as_target(sandbox):
    staging = create_isolated_restore_staging(
        sandbox
    )

    for scope in (
        staging.program, staging.runtime
    ):
        assert (
            scope.target.stat().st_dev
            == scope.workspace.stat().st_dev
            == scope.incoming.stat().st_dev
            == scope.rollback.stat().st_dev
        )


def test_verify_staging(sandbox):
    staging = create_isolated_restore_staging(
        sandbox
    )

    assert verify_isolated_restore_staging(
        sandbox, staging
    ) == staging


def test_empty_cleanup(sandbox):
    staging = create_isolated_restore_staging(
        sandbox
    )

    remove_empty_isolated_restore_staging(
        sandbox, staging
    )

    assert not staging.program.workspace.exists()
    assert not staging.runtime.workspace.exists()

    assert (sandbox / "program").is_dir()
    assert (sandbox / "runtime").is_dir()
    assert (sandbox / "control").is_dir()


@pytest.mark.parametrize("scope_name", [
    "program", "runtime",
])
@pytest.mark.parametrize("directory", [
    "incoming", "rollback",
])
def test_nonempty_staging_retained(
    sandbox, scope_name, directory
):
    staging = create_isolated_restore_staging(
        sandbox
    )

    scope = getattr(staging, scope_name)

    evidence = (
        getattr(scope, directory) / "evidence.txt"
    )

    evidence.write_text("retain this")

    with pytest.raises(RestoreLocalStagingError):
        remove_empty_isolated_restore_staging(
            sandbox, staging
        )

    assert evidence.read_text() == "retain this"
    assert staging.program.workspace.exists()
    assert staging.runtime.workspace.exists()


@pytest.mark.parametrize("directory", [
    "incoming", "rollback", "workspace",
])
def test_changed_identity_rejected(
    sandbox, directory
):
    staging = create_isolated_restore_staging(
        sandbox
    )

    original = getattr(
        staging.program, directory
    )

    moved = original.with_name(
        original.name + "-moved"
    )

    original.rename(moved)
    original.mkdir(mode=0o700)

    with pytest.raises(RestoreLocalStagingError):
        verify_isolated_restore_staging(
            sandbox, staging
        )

    assert original.exists()
    assert moved.exists()


def test_symbolic_staging_rejected(sandbox):
    staging = create_isolated_restore_staging(
        sandbox
    )

    incoming = staging.program.incoming

    incoming.rmdir()

    incoming.symlink_to(
        sandbox / "runtime",
        target_is_directory=True,
    )

    with pytest.raises(RestoreLocalStagingError):
        verify_isolated_restore_staging(
            sandbox, staging
        )

    assert incoming.is_symlink()


def test_unexpected_workspace_content(sandbox):
    staging = create_isolated_restore_staging(
        sandbox
    )

    unexpected = (
        staging.program.workspace / "unexpected"
    )

    unexpected.write_text("preserve")

    with pytest.raises(RestoreLocalStagingError):
        remove_empty_isolated_restore_staging(
            sandbox, staging
        )

    assert unexpected.read_text() == "preserve"


def test_external_directory_rejected(tmp_path):
    with pytest.raises(RestoreLocalStagingError):
        create_isolated_restore_staging(
            tmp_path
        )

    assert not list(tmp_path.iterdir())


def test_nonprivate_fixture_rejected(sandbox):
    sandbox.chmod(0o755)

    with pytest.raises(RestoreLocalStagingError):
        create_isolated_restore_staging(
            sandbox
        )

    assert len(list(sandbox.iterdir())) == 3


def test_missing_control_rejected(sandbox):
    (sandbox / "control").rmdir()

    with pytest.raises(RestoreLocalStagingError):
        create_isolated_restore_staging(
            sandbox
        )

    assert len(list(sandbox.iterdir())) == 2


def test_creation_failure_cleanup(
    sandbox, monkeypatch
):
    import installer.restore_local_staging as module

    original = module._create_scope

    def fail_runtime(scope, created):
        if scope.scope == "runtime":
            raise OSError("Injected staging failure")

        return original(scope, created)

    monkeypatch.setattr(
        module, "_create_scope", fail_runtime
    )

    with pytest.raises(RestoreLocalStagingError):
        create_isolated_restore_staging(
            sandbox
        )

    assert sorted(
        path.name for path in sandbox.iterdir()
    ) == ["control", "program", "runtime"]


def test_target_content_unchanged(sandbox):
    program = sandbox / "program" / "VERSION"
    runtime = sandbox / "runtime" / "settings.json"

    program.write_text("1.0.0")
    runtime.write_text('{"preserve": true}')

    staging = create_isolated_restore_staging(
        sandbox
    )

    verify_isolated_restore_staging(
        sandbox, staging
    )

    remove_empty_isolated_restore_staging(
        sandbox, staging
    )

    assert program.read_text() == "1.0.0"
    assert runtime.read_text() == (
        '{"preserve": true}'
    )
