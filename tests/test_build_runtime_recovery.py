"""Offline runtime recovery diagnostics tests."""

from dataclasses import FrozenInstanceError

import os
import pytest

from app.core import runtime_recovery
from app.core import runtime_state
from app.core.instance_lock import runtime_instance_lock


@pytest.fixture
def root(tmp_path):
    return tmp_path / "runtime"


def inspect(root):
    return runtime_recovery.inspect_runtime_recovery(root)


def state_file(root):
    return root / runtime_state.STATE_FILE


def test_first_start_status(root):
    result = inspect(root)

    assert result.status == "ready"
    assert result.startup_allowed is True
    assert result.recovery_required is False
    assert result.reason == "first_start"
    assert not state_file(root).exists()


def test_clean_runtime_status(root):
    with runtime_instance_lock(root):
        runtime_state.begin_runtime(root)
        runtime_state.complete_runtime(root)

    result = inspect(root)

    assert result.status == "ready"
    assert result.startup_allowed is True
    assert result.reason == "clean_shutdown"


def test_unclean_runtime_status(root):
    with runtime_instance_lock(root):
        runtime_state.begin_runtime(root)

    result = inspect(root)

    assert result.status == "recovery_required"
    assert result.startup_allowed is False
    assert result.recovery_required is True
    assert result.reason == "unclean_runtime_shutdown"


def test_busy_runtime_status(root):
    with runtime_instance_lock(root):
        result = inspect(root)

        assert result.status == "busy"
        assert result.startup_allowed is False
        assert result.recovery_required is False
        assert result.reason == "instance_lock_held"


def test_busy_status_takes_priority(root):
    with runtime_instance_lock(root):
        runtime_state.begin_runtime(root)

        result = inspect(root)

        assert result.status == "busy"
        assert result.startup_allowed is False


@pytest.mark.parametrize(
    "content",
    [b"", b"unknown", b"active-v2", b"x" * 100],
)
def test_corrupt_runtime_status(root, content):
    with runtime_instance_lock(root):
        path = state_file(root)
        path.write_bytes(content)
        path.chmod(0o600)

    result = inspect(root)

    assert result.status == "unavailable"
    assert result.startup_allowed is False
    assert result.recovery_required is True
    assert path.read_bytes() == content


def test_active_state_is_not_modified(root):
    with runtime_instance_lock(root):
        runtime_state.begin_runtime(root)

    before = state_file(root).stat()

    for _ in range(3):
        assert inspect(root).status == "recovery_required"

    after = state_file(root).stat()

    assert state_file(root).read_bytes() == runtime_state.ACTIVE
    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns


def test_clean_state_is_not_modified(root):
    with runtime_instance_lock(root):
        runtime_state.begin_runtime(root)
        runtime_state.complete_runtime(root)

    before = state_file(root).stat()

    assert inspect(root).status == "ready"

    after = state_file(root).stat()

    assert state_file(root).read_bytes() == runtime_state.CLEAN
    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns


def test_symlink_state_is_unavailable(root, tmp_path):
    target = tmp_path / "external"
    target.write_bytes(runtime_state.CLEAN)

    with runtime_instance_lock(root):
        state_file(root).symlink_to(target)

    assert inspect(root).status == "unavailable"
    assert target.read_bytes() == runtime_state.CLEAN


def test_hardlinked_state_is_unavailable(root, tmp_path):
    target = tmp_path / "external"
    target.write_bytes(runtime_state.CLEAN)
    target.chmod(0o600)

    with runtime_instance_lock(root):
        os.link(target, state_file(root))

    assert inspect(root).status == "unavailable"


def test_fifo_state_is_unavailable(root):
    with runtime_instance_lock(root):
        os.mkfifo(state_file(root), 0o600)

    assert inspect(root).status == "unavailable"


def test_unsafe_permissions_are_unavailable(root):
    with runtime_instance_lock(root):
        state_file(root).write_bytes(runtime_state.CLEAN)
        state_file(root).chmod(0o666)

    assert inspect(root).status == "unavailable"


def test_read_failure_is_unavailable(root, monkeypatch):
    def fail(*args):
        raise OSError("Simulated read failure")

    monkeypatch.setattr(
        runtime_recovery, "_read_state", fail
    )

    result = inspect(root)

    assert result.status == "unavailable"
    assert result.startup_allowed is False


def test_diagnostics_hold_instance_lock(root, monkeypatch):
    from app.core.instance_lock import InstanceBusyError

    original = runtime_recovery._read_state

    def read(descriptor):
        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(root):
                pass

        return original(descriptor)

    monkeypatch.setattr(
        runtime_recovery, "_read_state", read
    )

    assert inspect(root).status == "ready"


def test_diagnostics_release_instance_lock(root):
    assert inspect(root).status == "ready"

    with runtime_instance_lock(root):
        pass


def test_read_failure_releases_lock(root, monkeypatch):
    def fail(*args):
        raise OSError("Simulated read failure")

    monkeypatch.setattr(
        runtime_recovery, "_read_state", fail
    )

    assert inspect(root).status == "unavailable"

    with runtime_instance_lock(root):
        pass


def test_invalid_runtime_root():
    result = inspect("/")

    assert result.status == "unavailable"
    assert result.startup_allowed is False


def test_recovery_status_is_immutable(root):
    result = inspect(root)

    with pytest.raises(FrozenInstanceError):
        result.startup_allowed = False
