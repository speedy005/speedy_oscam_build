"""Offline tests for persistent runtime startup protection."""

import os

import pytest

from app.core import runtime_state
from app.core.instance_lock import runtime_instance_lock


@pytest.fixture
def root(tmp_path):
    with runtime_instance_lock(tmp_path / "runtime") as directory:
        yield directory


def state_file(root):
    return root / runtime_state.STATE_FILE


def test_first_start_creates_active_state(root):
    runtime_state.begin_runtime(root)

    assert state_file(root).read_bytes() == runtime_state.ACTIVE


def test_state_file_permissions(root):
    runtime_state.begin_runtime(root)

    assert state_file(root).stat().st_mode & 0o777 == 0o600


def test_clean_shutdown(root):
    runtime_state.begin_runtime(root)
    runtime_state.complete_runtime(root)

    assert state_file(root).read_bytes() == runtime_state.CLEAN


def test_restart_after_clean_shutdown(root):
    runtime_state.begin_runtime(root)
    runtime_state.complete_runtime(root)
    runtime_state.begin_runtime(root)

    assert state_file(root).read_bytes() == runtime_state.ACTIVE


def test_active_state_blocks_restart(root):
    runtime_state.begin_runtime(root)
    before = state_file(root).read_bytes()

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)

    assert state_file(root).read_bytes() == before


def test_missing_state_cannot_be_completed(root):
    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.complete_runtime(root)

    assert not state_file(root).exists()


def test_duplicate_completion_refused(root):
    runtime_state.begin_runtime(root)
    runtime_state.complete_runtime(root)

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.complete_runtime(root)


@pytest.mark.parametrize(
    "content",
    [b"", b"unknown", b"active-v2", b"clean-v1", b"x" * 100],
)
def test_corrupt_state_blocks_start(root, content):
    path = state_file(root)
    path.write_bytes(content)
    path.chmod(0o600)

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)

    assert path.read_bytes() == content


def test_symlink_state_refused(root, tmp_path):
    target = tmp_path / "external"
    target.write_bytes(runtime_state.CLEAN)

    state_file(root).symlink_to(target)

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)

    assert target.read_bytes() == runtime_state.CLEAN


def test_hardlinked_state_refused(root, tmp_path):
    target = tmp_path / "external"
    target.write_bytes(runtime_state.CLEAN)
    target.chmod(0o600)

    os.link(target, state_file(root))

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)

    assert target.read_bytes() == runtime_state.CLEAN


def test_directory_state_refused(root):
    state_file(root).mkdir()

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)


def test_fifo_state_refused(root):
    os.mkfifo(state_file(root), 0o600)

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)


def test_unsafe_permissions_refused(root):
    path = state_file(root)
    path.write_bytes(runtime_state.CLEAN)
    path.chmod(0o666)

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)


def test_failed_completion_preserves_active_state(
    root, monkeypatch
):
    runtime_state.begin_runtime(root)

    def fail(*args, **kwargs):
        raise OSError("Simulated replacement failure")

    monkeypatch.setattr(
        runtime_state.os, "replace", fail
    )

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.complete_runtime(root)

    assert state_file(root).read_bytes() == runtime_state.ACTIVE

    assert not list(
        root.glob(".speedy-runtime-state-*.tmp")
    )


def test_failed_start_does_not_publish_active_state(
    root, monkeypatch
):
    def fail(*args, **kwargs):
        raise OSError("Simulated write failure")

    monkeypatch.setattr(
        runtime_state.os, "write", fail
    )

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)

    assert not state_file(root).exists()

    assert not list(
        root.glob(".speedy-runtime-state-*.tmp")
    )


def test_state_survives_instance_lock_release(tmp_path):
    root = tmp_path / "runtime"

    with runtime_instance_lock(root):
        runtime_state.begin_runtime(root)

    with runtime_instance_lock(root):
        with pytest.raises(
            runtime_state.RuntimeRecoveryRequired
        ):
            runtime_state.begin_runtime(root)


def test_independent_runtime_directories(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"

    with runtime_instance_lock(first):
        runtime_state.begin_runtime(first)

    with runtime_instance_lock(second):
        runtime_state.begin_runtime(second)
        runtime_state.complete_runtime(second)

    assert state_file(first).read_bytes() == runtime_state.ACTIVE
    assert state_file(second).read_bytes() == runtime_state.CLEAN


def test_clean_restart_requires_file_sync(
    root, monkeypatch
):
    runtime_state.begin_runtime(root)
    runtime_state.complete_runtime(root)

    def fail(descriptor):
        raise OSError("Simulated fsync failure")

    monkeypatch.setattr(runtime_state.os, "fsync", fail)

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)

    assert state_file(root).read_bytes() == runtime_state.CLEAN


def test_first_start_requires_directory_sync(
    root, monkeypatch
):
    def fail(descriptor):
        raise OSError("Simulated directory sync failure")

    monkeypatch.setattr(runtime_state.os, "fsync", fail)

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)

    assert not state_file(root).exists()


def test_clean_restart_sync_order(root, monkeypatch):
    import stat

    runtime_state.begin_runtime(root)
    runtime_state.complete_runtime(root)

    original = os.fsync
    calls = []

    def observe(descriptor):
        mode = os.fstat(descriptor).st_mode

        calls.append(
            "directory" if stat.S_ISDIR(mode) else "file"
        )

        original(descriptor)

    monkeypatch.setattr(runtime_state.os, "fsync", observe)

    runtime_state.begin_runtime(root)

    assert calls == [
        "file", "directory", "file", "directory"
    ]

    assert state_file(root).read_bytes() == runtime_state.ACTIVE


def test_completion_file_sync_failure_preserves_active(
    root, monkeypatch
):
    runtime_state.begin_runtime(root)

    def fail(descriptor):
        raise OSError("Simulated file sync failure")

    monkeypatch.setattr(runtime_state.os, "fsync", fail)

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.complete_runtime(root)

    assert state_file(root).read_bytes() == runtime_state.ACTIVE


def test_completion_directory_sync_failure_reported(
    root, monkeypatch
):
    import stat

    runtime_state.begin_runtime(root)

    original = os.fsync

    def fail_directory(descriptor):
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError("Simulated directory sync failure")

        original(descriptor)

    monkeypatch.setattr(
        runtime_state.os, "fsync", fail_directory
    )

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.complete_runtime(root)

    assert state_file(root).read_bytes() == runtime_state.CLEAN

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)


def test_restart_after_sync_recovery(root, monkeypatch):
    import stat

    runtime_state.begin_runtime(root)

    original = os.fsync

    def fail_directory(descriptor):
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError("Simulated directory sync failure")

        original(descriptor)

    with monkeypatch.context() as patch:
        patch.setattr(
            runtime_state.os, "fsync", fail_directory
        )

        with pytest.raises(
            runtime_state.RuntimeRecoveryRequired
        ):
            runtime_state.complete_runtime(root)

    runtime_state.begin_runtime(root)

    assert state_file(root).read_bytes() == runtime_state.ACTIVE


def test_active_state_never_cleared_by_sync(
    root, monkeypatch
):
    runtime_state.begin_runtime(root)

    def unexpected(descriptor):
        pytest.fail("Active state must block before syncing")

    monkeypatch.setattr(
        runtime_state.os, "fsync", unexpected
    )

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)

    assert state_file(root).read_bytes() == runtime_state.ACTIVE


def test_active_publication_sync_failure_blocks_restart(
    root, monkeypatch
):
    import stat

    original = os.fsync
    directory_calls = 0

    def fail_second_directory_sync(descriptor):
        nonlocal directory_calls

        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            directory_calls += 1

            if directory_calls == 2:
                raise OSError("Simulated publication failure")

        original(descriptor)

    with monkeypatch.context() as patch:
        patch.setattr(
            runtime_state.os,
            "fsync",
            fail_second_directory_sync,
        )

        with pytest.raises(
            runtime_state.RuntimeRecoveryRequired
        ):
            runtime_state.begin_runtime(root)

    assert state_file(root).read_bytes() == runtime_state.ACTIVE

    with pytest.raises(
        runtime_state.RuntimeRecoveryRequired
    ):
        runtime_state.begin_runtime(root)
