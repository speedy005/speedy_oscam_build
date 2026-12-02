"""Offline tests for exclusive Build Station runtime ownership."""

import os
import subprocess
import sys

import pytest

from app.core.instance_lock import (
    LOCK_FILENAME,
    InstanceBusyError,
    InstanceLockError,
    runtime_instance_lock,
)


def test_create_runtime_directory(tmp_path):
    root = tmp_path / "new" / "runtime"

    with runtime_instance_lock(root) as locked:
        assert locked == root
        assert root.is_dir()
        assert (root / LOCK_FILENAME).is_file()


def test_existing_runtime_directory(tmp_path):
    with runtime_instance_lock(tmp_path) as root:
        assert root == tmp_path


def test_duplicate_instance_rejected(tmp_path):
    with runtime_instance_lock(tmp_path):
        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(tmp_path):
                pass


def test_independent_runtime_directories(tmp_path):
    with runtime_instance_lock(tmp_path / "first"):
        with runtime_instance_lock(tmp_path / "second"):
            pass


def test_release_after_normal_exit(tmp_path):
    with runtime_instance_lock(tmp_path):
        pass

    with runtime_instance_lock(tmp_path):
        pass


def test_release_after_exception(tmp_path):
    with pytest.raises(RuntimeError):
        with runtime_instance_lock(tmp_path):
            raise RuntimeError("Simulated failure")

    with runtime_instance_lock(tmp_path):
        pass


def test_lock_file_identity_preserved(tmp_path):
    path = tmp_path / LOCK_FILENAME

    with runtime_instance_lock(tmp_path):
        original = path.stat().st_ino

    with runtime_instance_lock(tmp_path):
        assert path.stat().st_ino == original


def test_lock_file_permissions(tmp_path):
    with runtime_instance_lock(tmp_path):
        assert (tmp_path / LOCK_FILENAME).stat().st_mode & 0o077 == 0


def test_unsafe_permissions_rejected(tmp_path):
    path = tmp_path / LOCK_FILENAME
    path.touch()
    path.chmod(0o666)

    with pytest.raises(InstanceLockError):
        with runtime_instance_lock(tmp_path):
            pass


def test_lock_symlink_rejected(tmp_path):
    target = tmp_path / "outside"
    target.write_text("preserve")
    (tmp_path / LOCK_FILENAME).symlink_to(target)

    with pytest.raises(OSError):
        with runtime_instance_lock(tmp_path):
            pass

    assert target.read_text() == "preserve"


def test_lock_hardlink_rejected(tmp_path):
    target = tmp_path / "outside"
    target.write_text("preserve")
    target.chmod(0o600)

    os.link(target, tmp_path / LOCK_FILENAME)

    with pytest.raises(InstanceLockError):
        with runtime_instance_lock(tmp_path):
            pass

    assert target.read_text() == "preserve"


def test_runtime_symlink_rejected(tmp_path):
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "linked"
    link.symlink_to(target, target_is_directory=True)

    with pytest.raises(OSError):
        with runtime_instance_lock(link):
            pass

    assert not (target / LOCK_FILENAME).exists()


def test_parent_symlink_rejected(tmp_path):
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "linked"
    link.symlink_to(target, target_is_directory=True)

    with pytest.raises(OSError):
        with runtime_instance_lock(link / "runtime"):
            pass

    assert not (target / "runtime").exists()


def test_directory_as_lock_rejected(tmp_path):
    (tmp_path / LOCK_FILENAME).mkdir()

    with pytest.raises(OSError):
        with runtime_instance_lock(tmp_path):
            pass


def test_fifo_as_lock_rejected(tmp_path):
    os.mkfifo(tmp_path / LOCK_FILENAME, 0o600)

    with pytest.raises(InstanceLockError):
        with runtime_instance_lock(tmp_path):
            pass


@pytest.mark.parametrize("root", ["/", "/tmp/../runtime"])
def test_invalid_runtime_root(root):
    with pytest.raises(InstanceLockError):
        with runtime_instance_lock(root):
            pass


CHILD = """
import os
import sys
from app.core.instance_lock import (
    runtime_instance_lock,
    InstanceBusyError,
)

try:
    with runtime_instance_lock(sys.argv[1]):
        if sys.argv[2] == "crash":
            os._exit(73)
        print("ACQUIRED")
except InstanceBusyError:
    print("BLOCKED")
"""


def child_attempt(root, mode="normal"):
    return subprocess.run(
        [sys.executable, "-c", CHILD, str(root), mode],
        capture_output=True,
        text=True,
        timeout=10,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )


def test_cross_process_exclusion(tmp_path):
    with runtime_instance_lock(tmp_path):
        result = child_attempt(tmp_path)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "BLOCKED"


def test_cross_process_release(tmp_path):
    with runtime_instance_lock(tmp_path):
        pass

    result = child_attempt(tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ACQUIRED"


def test_abrupt_process_exit_releases_lock(tmp_path):
    result = child_attempt(tmp_path, "crash")
    assert result.returncode == 73

    with runtime_instance_lock(tmp_path):
        pass
