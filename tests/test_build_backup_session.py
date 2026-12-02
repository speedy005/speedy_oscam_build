from pathlib import Path

import hashlib
import pytest

from installer.backup_session import (
    BackupSessionError,
    prepare_backup_session,
)

from installer.maintenance_lock import (
    MaintenanceLockError,
    maintenance_reservation,
    runtime_instance_lock,
)

from installer.installation_transaction import (
    inspect_transaction,
    preparation_transaction,
)


@pytest.fixture
def roots(tmp_path):
    program = tmp_path / "speedy_oscam_build"
    runtime = tmp_path / "speedy-oscam-build"
    control = tmp_path / "backup-control"

    for root in (program, runtime, control):
        root.mkdir(mode=0o700)

    return program, runtime, control


def write_file(root, relative, content=b"fixture"):
    path = root / relative
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    path.write_bytes(content)
    return path


def write_state(root, content):
    path = root / ".speedy-runtime-state"
    path.write_bytes(content)
    path.chmod(0o600)
    return path


def test_empty_backup_session(roots):
    with prepare_backup_session(*roots) as result:
        assert result.manifest.file_count == 0

    assert inspect_transaction(
        roots[2]
    ).state == "preparation_complete"


def test_verified_backup_content(roots):
    program, runtime, _ = roots

    write_file(program, "VERSION", b"1.0.0")
    write_file(runtime, "settings.json", b"settings")

    with prepare_backup_session(*roots) as result:
        assert result.manifest.file_count == 2
        assert result.manifest.total_bytes == 13

        assert result.manifest.sha256 == (
            hashlib.sha256(
                result.manifest.document
            ).hexdigest()
        )


def test_transaction_state(roots):
    control = roots[2]

    with prepare_backup_session(*roots):
        state = inspect_transaction(control)

        assert state.operation == "backup"
        assert state.state == "preflight_verified"

    assert inspect_transaction(
        control
    ).state == "preparation_complete"


def test_authorizations_disabled(roots):
    with prepare_backup_session(*roots) as result:
        assert result.runtime_lock_acquired is True
        assert result.transaction_lock_acquired is True
        assert result.content_hashes_verified is True
        assert result.preparation_only is True
        assert result.process_evidence_verified is False
        assert result.archive_created is False
        assert result.backup_authorized is False
        assert result.restore_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False


def test_running_application_blocks_backup(roots):
    with runtime_instance_lock(roots[1]):
        with pytest.raises(BackupSessionError):
            with prepare_backup_session(*roots):
                pytest.fail("Running application bypassed.")

    assert inspect_transaction(roots[2]) is None


def test_backup_blocks_application(roots):
    with prepare_backup_session(*roots):
        with pytest.raises(Exception):
            with runtime_instance_lock(roots[1]):
                pytest.fail("Runtime admitted.")


@pytest.mark.parametrize(
    "operation",
    ["install", "update", "backup", "restore"],
)
def test_backup_blocks_other_maintenance(
    roots, operation
):
    with prepare_backup_session(*roots):
        with pytest.raises(MaintenanceLockError):
            with maintenance_reservation(
                roots[1],
                roots[2],
                operation,
            ):
                pytest.fail("Parallel maintenance admitted.")


@pytest.mark.parametrize(
    "operation",
    ["install", "update", "backup", "restore"],
)
def test_maintenance_blocks_backup(
    roots, operation
):
    with maintenance_reservation(
        roots[1],
        roots[2],
        operation,
    ):
        with pytest.raises(BackupSessionError):
            with prepare_backup_session(*roots):
                pytest.fail("Parallel backup admitted.")


def test_separate_control_cannot_bypass_lock(
    roots, tmp_path
):
    other = tmp_path / "other-control"
    other.mkdir(mode=0o700)

    with prepare_backup_session(*roots):
        with pytest.raises(BackupSessionError):
            with prepare_backup_session(
                roots[0],
                roots[1],
                other,
            ):
                pytest.fail("Runtime lock bypassed.")


def test_busy_transaction_releases_runtime(roots):
    with preparation_transaction(
        roots[2], "update"
    ):
        with pytest.raises(BackupSessionError):
            with prepare_backup_session(*roots):
                pytest.fail("Busy transaction bypassed.")

        with runtime_instance_lock(roots[1]):
            pass


@pytest.mark.parametrize(
    "raw",
    [b"clean-v1", b"clean-v1\n"],
)
def test_clean_runtime_admitted(roots, raw):
    path = write_state(roots[1], raw)

    with prepare_backup_session(*roots) as result:
        assert result.runtime_state == "clean"

    assert path.read_bytes() == raw


@pytest.mark.parametrize(
    "raw",
    [
        b"active-v1",
        b"active-v1\n",
        b"unknown",
        b"",
        b"x" * 129,
    ],
)
def test_unsafe_runtime_blocks_backup(roots, raw):
    path = write_state(roots[1], raw)

    with pytest.raises(BackupSessionError):
        with prepare_backup_session(*roots):
            pytest.fail("Unsafe runtime admitted.")

    assert path.read_bytes() == raw
    assert inspect_transaction(roots[2]) is None


def test_runtime_state_change_aborts(roots):
    with pytest.raises(BackupSessionError):
        with prepare_backup_session(*roots):
            write_state(
                roots[1],
                b"active-v1\n",
            )

    assert inspect_transaction(
        roots[2]
    ).state == "aborted"


def test_runtime_lock_released(roots):
    with prepare_backup_session(*roots):
        pass

    with runtime_instance_lock(roots[1]):
        pass


@pytest.mark.parametrize(
    "error",
    [RuntimeError, KeyboardInterrupt],
)
def test_exception_releases_locks(roots, error):
    with pytest.raises(error):
        with prepare_backup_session(*roots):
            raise error("fixture")

    with runtime_instance_lock(roots[1]):
        pass

    assert inspect_transaction(
        roots[2]
    ).state == "aborted"


@pytest.mark.parametrize(
    "action",
    [
        "modify",
        "delete",
        "replace",
        "chmod",
        "add",
        "symlink",
    ],
)
def test_content_change_aborts(roots, action):
    program, runtime, control = roots

    path = write_file(program, "example")
    target = write_file(runtime, "target")

    with pytest.raises(BackupSessionError):
        with prepare_backup_session(*roots):
            if action == "modify":
                path.write_bytes(b"changed")

            elif action == "delete":
                path.unlink()

            elif action == "replace":
                path.unlink()
                path.write_bytes(b"fixture")

            elif action == "chmod":
                path.chmod(0o700)

            elif action == "add":
                write_file(runtime, "new-file")

            elif action == "symlink":
                path.unlink()
                path.symlink_to(target)

    assert inspect_transaction(
        control
    ).state == "aborted"


def test_progress_callback_change_aborts(roots):
    path = write_file(roots[0], "example")

    def progress(stage, completed, total):
        if (
            stage == "backup_hashing"
            and completed == 1
        ):
            path.write_bytes(b"changed")

    with pytest.raises(BackupSessionError):
        with prepare_backup_session(
            *roots,
            progress=progress,
        ):
            pytest.fail("Changed inventory admitted.")

    assert inspect_transaction(
        roots[2]
    ).state == "aborted"


def test_progress_reporting(roots):
    write_file(roots[0], "VERSION")
    events = []

    with prepare_backup_session(
        *roots,
        progress=lambda *event: events.append(event),
    ):
        pass

    assert events == [
        ("backup_hashing", 0, 1),
        ("backup_hashing", 1, 1),
        ("backup_inventory_verification", 0, 1),
        ("backup_inventory_verification", 1, 1),
    ]


@pytest.mark.parametrize(
    "callback",
    [True, 1, "invalid", [], {}],
)
def test_invalid_callback(roots, callback):
    with pytest.raises(BackupSessionError):
        with prepare_backup_session(
            *roots,
            progress=callback,
        ):
            pytest.fail("Invalid callback admitted.")


@pytest.mark.parametrize("index", [0, 1])
def test_overlapping_control_rejected(roots, index):
    with pytest.raises(BackupSessionError):
        with prepare_backup_session(
            roots[0],
            roots[1],
            roots[index],
        ):
            pytest.fail("Overlapping control admitted.")


@pytest.mark.parametrize("index", [0, 1])
def test_nested_control_rejected(roots, index):
    nested = roots[index] / "control"
    nested.mkdir(mode=0o700)

    with pytest.raises(BackupSessionError):
        with prepare_backup_session(
            roots[0],
            roots[1],
            nested,
        ):
            pytest.fail("Nested control admitted.")


@pytest.mark.parametrize("index", [0, 1, 2])
def test_missing_root_rejected(
    roots, tmp_path, index
):
    arguments = list(roots)
    missing = tmp_path / "missing"
    arguments[index] = missing

    with pytest.raises(BackupSessionError):
        with prepare_backup_session(*arguments):
            pytest.fail("Missing directory admitted.")

    assert not missing.exists()


@pytest.mark.parametrize("index", [0, 1, 2])
def test_symlink_root_rejected(
    roots, tmp_path, index
):
    arguments = list(roots)
    alias = tmp_path / "alias"

    alias.symlink_to(
        roots[index],
        target_is_directory=True,
    )

    arguments[index] = alias

    with pytest.raises(BackupSessionError):
        with prepare_backup_session(*arguments):
            pytest.fail("Symlink directory admitted.")


@pytest.mark.parametrize("index", [1, 2])
def test_unsafe_permissions_rejected(roots, index):
    roots[index].chmod(0o755)

    with pytest.raises(BackupSessionError):
        with prepare_backup_session(*roots):
            pytest.fail("Unsafe permissions admitted.")


def test_configuration_backups_preserved(roots):
    path = write_file(
        roots[1],
        "backups/config.tar.gz",
        b"configuration backup",
    )

    with prepare_backup_session(*roots) as result:
        assert any(
            entry.relative_path == "backups/config.tar.gz"
            for entry in result.manifest.entries
        )

    assert path.read_bytes() == b"configuration backup"


def test_no_archive_created(roots):
    program, runtime, control = roots

    write_file(program, "VERSION")
    write_file(runtime, "settings.json")

    with prepare_backup_session(*roots):
        pass

    assert not list(program.rglob("*.tar.gz"))
    assert not list(runtime.rglob("*.tar.gz"))
    assert not list(control.rglob("*.tar.gz"))


def test_no_execution_or_network(roots, monkeypatch):
    import subprocess
    import socket
    import os

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    with prepare_backup_session(*roots):
        pass
