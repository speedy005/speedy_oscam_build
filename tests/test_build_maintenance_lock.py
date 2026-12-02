from pathlib import Path
from contextlib import contextmanager

import pytest

from installer import maintenance_lock as module

from installer.maintenance_lock import (
    MaintenanceLockError,
    maintenance_reservation,
    runtime_instance_lock,
)

from installer.installation_transaction import (
    inspect_transaction,
    preparation_transaction,
)


OPERATIONS = (
    "install",
    "update",
    "backup",
    "restore",
)


@pytest.fixture
def roots(tmp_path):
    runtime = tmp_path / "runtime"
    control = tmp_path / "control"

    runtime.mkdir(mode=0o700)
    control.mkdir(mode=0o700)

    return runtime, control


@pytest.mark.parametrize("operation", OPERATIONS)
def test_maintenance_reservation(roots, operation):
    runtime, control = roots

    with maintenance_reservation(
        runtime, control, operation
    ) as result:
        assert result.runtime_root == runtime
        assert result.control_root == control
        assert result.operation == operation
        assert result.runtime_lock_acquired is True
        assert result.maintenance_lock_acquired is True

        assert inspect_transaction(control).state == (
            "preparing"
        )

    assert inspect_transaction(control).state == "aborted"


def test_authorization_disabled(roots):
    with maintenance_reservation(
        *roots, "install"
    ) as result:
        assert result.preparation_only is True
        assert result.installation_authorized is False
        assert result.backup_authorized is False
        assert result.restore_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False


def test_initial_lock_creation(roots):
    runtime, control = roots

    lock = runtime / ".speedy-build-station.lock"

    assert not lock.exists()

    with maintenance_reservation(
        runtime, control, "install"
    ):
        assert lock.is_file()
        assert lock.stat().st_mode & 0o777 == 0o600

    assert lock.is_file()


def test_existing_lock_reused(roots):
    runtime, control = roots

    with runtime_instance_lock(runtime, create=True):
        pass

    lock = runtime / ".speedy-build-station.lock"
    before = lock.stat().st_ino

    with maintenance_reservation(
        runtime, control, "update"
    ):
        assert lock.stat().st_ino == before


@pytest.mark.parametrize("operation", OPERATIONS)
def test_runtime_blocks_maintenance(roots, operation):
    runtime, control = roots

    with runtime_instance_lock(runtime):
        with pytest.raises(MaintenanceLockError):
            with maintenance_reservation(
                runtime, control, operation
            ):
                pytest.fail("Maintenance admitted.")

        assert inspect_transaction(control) is None


@pytest.mark.parametrize("operation", OPERATIONS)
def test_maintenance_blocks_runtime(roots, operation):
    runtime, control = roots

    with maintenance_reservation(
        runtime, control, operation
    ):
        with pytest.raises(Exception):
            with runtime_instance_lock(runtime):
                pytest.fail("Runtime admitted.")


@pytest.mark.parametrize(
    "first,second",
    [
        ("install", "update"),
        ("update", "backup"),
        ("backup", "restore"),
        ("restore", "install"),
        ("backup", "backup"),
    ],
)
def test_parallel_maintenance(roots, first, second):
    with maintenance_reservation(*roots, first):
        with pytest.raises(MaintenanceLockError):
            with maintenance_reservation(*roots, second):
                pytest.fail("Parallel operation admitted.")


def test_separate_control_cannot_bypass_runtime(
    roots, tmp_path
):
    runtime, control = roots
    other = tmp_path / "other-control"
    other.mkdir(mode=0o700)

    with maintenance_reservation(
        runtime, control, "update"
    ):
        with pytest.raises(MaintenanceLockError):
            with maintenance_reservation(
                runtime, other, "backup"
            ):
                pytest.fail("Runtime lock bypassed.")


def test_runtime_released_after_exit(roots):
    runtime, control = roots

    with maintenance_reservation(
        runtime, control, "backup"
    ):
        pass

    with runtime_instance_lock(runtime):
        pass


@pytest.mark.parametrize(
    "error",
    [RuntimeError, KeyboardInterrupt],
)
def test_runtime_released_after_exception(roots, error):
    runtime, control = roots

    with pytest.raises(error):
        with maintenance_reservation(
            runtime, control, "update"
        ):
            raise error("fixture")

    with runtime_instance_lock(runtime):
        pass

    assert inspect_transaction(control).state == "aborted"


def test_failed_transaction_releases_runtime(roots):
    runtime, control = roots

    with preparation_transaction(control, "backup"):
        with pytest.raises(MaintenanceLockError):
            with maintenance_reservation(
                runtime, control, "update"
            ):
                pytest.fail("Busy transaction admitted.")

        with runtime_instance_lock(runtime):
            pass


@pytest.mark.parametrize(
    "operation",
    [None, "", [], {}, True, "build", "unknown"],
)
def test_invalid_operation(roots, operation):
    with pytest.raises(MaintenanceLockError):
        with maintenance_reservation(
            *roots, operation
        ):
            pytest.fail("Invalid operation admitted.")


@pytest.mark.parametrize("index", [0, 1])
def test_unsafe_directory_permissions(roots, index):
    roots[index].chmod(0o755)

    with pytest.raises(MaintenanceLockError):
        with maintenance_reservation(*roots, "backup"):
            pytest.fail("Unsafe directory admitted.")


def test_overlapping_roots(roots):
    runtime, _ = roots

    with pytest.raises(MaintenanceLockError):
        with maintenance_reservation(
            runtime, runtime, "install"
        ):
            pytest.fail("Overlapping roots admitted.")


def test_nested_roots(roots):
    runtime, _ = roots

    nested = runtime / "control"
    nested.mkdir(mode=0o700)

    with pytest.raises(MaintenanceLockError):
        with maintenance_reservation(
            runtime, nested, "update"
        ):
            pytest.fail("Nested roots admitted.")


def test_relative_root_rejected(roots):
    _, control = roots

    with pytest.raises(MaintenanceLockError):
        with maintenance_reservation(
            Path("relative"), control, "backup"
        ):
            pytest.fail("Relative root admitted.")


@pytest.mark.parametrize("index", [0, 1])
def test_missing_root_not_created(
    roots, tmp_path, index
):
    missing = tmp_path / "missing"

    arguments = list(roots)
    arguments[index] = missing

    with pytest.raises(MaintenanceLockError):
        with maintenance_reservation(
            *arguments, "install"
        ):
            pytest.fail("Missing root admitted.")

    assert not missing.exists()


@pytest.mark.parametrize("index", [0, 1])
def test_symlink_root_rejected(
    roots, tmp_path, index
):
    alias = tmp_path / "alias"

    alias.symlink_to(
        roots[index],
        target_is_directory=True,
    )

    arguments = list(roots)
    arguments[index] = alias

    with pytest.raises(MaintenanceLockError):
        with maintenance_reservation(
            *arguments, "backup"
        ):
            pytest.fail("Symlink root admitted.")


def test_runtime_data_preserved(roots):
    runtime, control = roots

    directories = (
        "sources",
        "toolchains",
        "profiles",
        "patches",
        "backups",
        "logs",
        "artifacts",
        "source-config",
    )

    for name in directories:
        directory = runtime / name
        directory.mkdir()

        (directory / "fixture").write_bytes(
            name.encode("ascii")
        )

    for operation in OPERATIONS:
        with maintenance_reservation(
            runtime, control, operation
        ):
            pass

    for name in directories:
        assert (
            runtime / name / "fixture"
        ).read_bytes() == name.encode("ascii")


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

    with maintenance_reservation(*roots, "update"):
        pass


def test_runtime_acquired_before_transaction(
    roots, monkeypatch
):
    events = []

    original_runtime = module.runtime_instance_lock
    original_transaction = module.preparation_transaction

    @contextmanager
    def runtime(*args, **kwargs):
        with original_runtime(*args, **kwargs):
            events.append("runtime_acquired")
            yield

        events.append("runtime_released")

    @contextmanager
    def transaction(*args, **kwargs):
        with original_transaction(*args, **kwargs):
            events.append("transaction_acquired")
            yield

        events.append("transaction_released")

    monkeypatch.setattr(
        module, "runtime_instance_lock", runtime
    )

    monkeypatch.setattr(
        module, "preparation_transaction", transaction
    )

    with maintenance_reservation(*roots, "install"):
        events.append("reserved")

    assert events == [
        "runtime_acquired",
        "transaction_acquired",
        "reserved",
        "transaction_released",
        "runtime_released",
    ]
