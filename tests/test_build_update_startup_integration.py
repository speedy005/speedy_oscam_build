"""Update startup integration without starting services."""

import errno
import os

import pytest

from app.core.instance_lock import runtime_instance_lock

from app.core.runtime_state import (
    STATE_FILE,
    ACTIVE,
    CLEAN,
    RuntimeRecoveryRequired,
    begin_runtime,
    complete_runtime,
)

from app.core.update_guard import (
    UPDATE_PENDING,
    UpdateRecoveryRequired,
)

from app.core.restore_guard import (
    RESTORE_JOURNAL,
    RESTORE_RELEASE_PENDING,
    RestoreRecoveryRequired,
)


@pytest.fixture
def runtime(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)
    return root


def snapshot(root):
    result = {}

    for path in root.iterdir():
        info = path.lstat()

        result[path.name] = (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    return result


def test_clean_runtime_without_marker(runtime):
    with runtime_instance_lock(runtime, create=True):
        begin_runtime(runtime)

        assert (
            runtime / STATE_FILE
        ).read_bytes() == ACTIVE

        complete_runtime(runtime)

        assert (
            runtime / STATE_FILE
        ).read_bytes() == CLEAN


@pytest.mark.parametrize(
    "previous", [None, CLEAN, ACTIVE]
)
@pytest.mark.parametrize(
    "kind",
    [
        "empty",
        "invalid",
        "regular",
        "directory",
        "symlink",
        "dangling_symlink",
        "hardlink",
        "fifo",
        "unreadable",
    ],
)
def test_update_marker_blocks_runtime(
    runtime, previous, kind
):
    with runtime_instance_lock(runtime, create=True):

        state = runtime / STATE_FILE

        if previous is not None:
            state.write_bytes(previous)
            state.chmod(0o600)

        marker = runtime / UPDATE_PENDING

        if kind == "directory":
            marker.mkdir()

        elif kind == "symlink":
            target = runtime / "target"
            target.write_bytes(b"test")
            marker.symlink_to(target)

        elif kind == "dangling_symlink":
            marker.symlink_to(runtime / "missing")

        elif kind == "hardlink":
            target = runtime / "target"
            target.write_bytes(b"test")
            marker.hardlink_to(target)

        elif kind == "fifo":
            os.mkfifo(marker, 0o600)

        elif kind == "unreadable":
            marker.write_bytes(b"pending")
            marker.chmod(0)

        else:
            marker.write_bytes(
                b"" if kind == "empty"
                else b"update pending"
            )

        before = snapshot(runtime)

        with pytest.raises(
            RuntimeRecoveryRequired,
            match="Interrupted update",
        ) as caught:
            begin_runtime(runtime)

        assert isinstance(
            caught.value.__cause__,
            UpdateRecoveryRequired,
        )

        assert snapshot(runtime) == before
        assert os.path.lexists(marker)

        if previous is None:
            assert not state.exists()
        else:
            assert state.read_bytes() == previous


@pytest.mark.parametrize(
    "restore_marker",
    [RESTORE_JOURNAL, RESTORE_RELEASE_PENDING],
)
@pytest.mark.parametrize(
    "with_update_marker", [False, True]
)
def test_restore_guard_remains_active(
    runtime, restore_marker, with_update_marker
):
    with runtime_instance_lock(runtime, create=True):

        marker = runtime / restore_marker
        marker.write_bytes(b"restore pending")

        if with_update_marker:
            (runtime / UPDATE_PENDING).write_bytes(
                b"update pending"
            )

        before = snapshot(runtime)

        with pytest.raises(
            RuntimeRecoveryRequired
        ) as caught:
            begin_runtime(runtime)

        assert isinstance(
            caught.value.__cause__,
            RestoreRecoveryRequired,
        )

        assert snapshot(runtime) == before
        assert marker.read_bytes() == b"restore pending"
        assert not (runtime / STATE_FILE).exists()


def test_update_stat_failure_blocks_runtime(
    runtime, monkeypatch
):
    import app.core.update_guard as guard

    with runtime_instance_lock(runtime, create=True):

        original_stat = guard.os.stat

        def fail(path, *args, **kwargs):
            if path == UPDATE_PENDING:
                raise OSError(
                    errno.EIO,
                    "Simulated marker stat failure",
                )

            return original_stat(
                path, *args, **kwargs
            )

        before = snapshot(runtime)

        with monkeypatch.context() as patch:
            patch.setattr(guard.os, "stat", fail)

            with pytest.raises(
                RuntimeRecoveryRequired,
                match="Interrupted update",
            ):
                begin_runtime(runtime)

        assert snapshot(runtime) == before
        assert not (runtime / STATE_FILE).exists()


def test_repeated_start_attempts_remain_blocked(runtime):
    with runtime_instance_lock(runtime, create=True):

        marker = runtime / UPDATE_PENDING
        marker.write_bytes(b"pending")

        before = snapshot(runtime)

        for _ in range(5):
            with pytest.raises(RuntimeRecoveryRequired):
                begin_runtime(runtime)

        assert snapshot(runtime) == before
        assert marker.read_bytes() == b"pending"


def test_active_runtime_without_marker_still_blocked(
    runtime
):
    with runtime_instance_lock(runtime, create=True):

        begin_runtime(runtime)

        before = snapshot(runtime)

        with pytest.raises(RuntimeRecoveryRequired):
            begin_runtime(runtime)

        assert snapshot(runtime) == before
        assert (
            runtime / STATE_FILE
        ).read_bytes() == ACTIVE

        complete_runtime(runtime)
