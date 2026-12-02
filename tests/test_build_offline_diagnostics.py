
"""Safety tests for non-creating offline diagnostics."""

import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import launcher
from app.core import offline_diagnostics as diagnostics
from app.core.instance_lock import (
    LOCK_FILENAME,
    runtime_instance_lock,
    InstanceBusyError,
    InstanceLockError,
)
from app.core.runtime_layout import WRITABLE_DIRECTORIES
from app.core.runtime_state import (
    STATE_FILE,
    ACTIVE,
    CLEAN,
    begin_runtime,
    complete_runtime,
)
from app.core.process_recovery import (
    ProcessRecoveryReport,
    ProcessRecoveryEntry,
)


@pytest.fixture
def configuration(tmp_path):
    root = tmp_path / "runtime"

    return SimpleNamespace(
        DATA_DIR=root,
        **{
            name: root / name.lower()
            for name in WRITABLE_DIRECTORIES
        },
    )


def inspect(configuration):
    return diagnostics.inspect_offline_diagnostics(
        configuration
    )


def test_missing_root_not_created(configuration):
    result = inspect(configuration)

    assert result["status"] == "unavailable"
    assert not configuration.DATA_DIR.exists()


def test_missing_lock_not_created(configuration):
    root = configuration.DATA_DIR
    root.mkdir()

    result = inspect(configuration)

    assert result["status"] == "unavailable"
    assert list(root.iterdir()) == []


def test_missing_nested_directories_not_created(tmp_path):
    root = tmp_path / "missing" / "nested"

    with pytest.raises(FileNotFoundError):
        with runtime_instance_lock(root, create=False):
            pass

    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize("value", [None, 0, 1, "false"])
def test_invalid_creation_mode(configuration, value):
    with pytest.raises(ValueError):
        with runtime_instance_lock(
            configuration.DATA_DIR,
            create=value,
        ):
            pass

    assert not configuration.DATA_DIR.exists()


@pytest.mark.parametrize("clean", [False, True])
def test_existing_runtime_state(configuration, clean):
    root = configuration.DATA_DIR

    with runtime_instance_lock(root):
        begin_runtime(root)

        if clean:
            complete_runtime(root)

    result = inspect(configuration)

    assert result["status"] == (
        "ready" if clean else "recovery_required"
    )

    assert result["runtime_state"] == (
        "clean" if clean else "active"
    )

    assert result["instance_lock"] == "released"

    assert (root / STATE_FILE).read_bytes() == (
        CLEAN if clean else ACTIVE
    )


def test_existing_lock_without_state(configuration):
    root = configuration.DATA_DIR

    with runtime_instance_lock(root):
        pass

    result = inspect(configuration)

    assert result["status"] == "ready"
    assert result["runtime_state"] == "missing"
    assert not (root / STATE_FILE).exists()


def test_busy_instance_not_inspected(
    configuration, monkeypatch
):
    reader = Mock()

    monkeypatch.setattr(
        diagnostics, "_read_state", reader
    )

    with runtime_instance_lock(configuration.DATA_DIR):
        result = inspect(configuration)

    assert result["status"] == "busy"
    assert result["instance_lock"] == "held"
    reader.assert_not_called()


def test_diagnostic_lock_excludes_runtime(configuration):
    root = configuration.DATA_DIR

    with runtime_instance_lock(root):
        pass

    with runtime_instance_lock(root, create=False):
        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(root):
                pass


def test_diagnostic_lock_released(configuration):
    root = configuration.DATA_DIR

    with runtime_instance_lock(root):
        pass

    inspect(configuration)

    with runtime_instance_lock(root):
        pass


@pytest.mark.parametrize(
    "kind",
    ["symlink", "hardlink", "fifo", "permissions"],
)
def test_unsafe_lock_refused(
    configuration, tmp_path, kind
):
    root = configuration.DATA_DIR
    root.mkdir()

    lock = root / LOCK_FILENAME
    target = tmp_path / "external"
    target.write_bytes(b"unchanged")
    target.chmod(0o600)

    if kind == "symlink":
        lock.symlink_to(target)

    elif kind == "hardlink":
        os.link(target, lock)

    elif kind == "fifo":
        os.mkfifo(lock, 0o600)

    else:
        lock.write_bytes(b"unchanged")
        lock.chmod(0o666)

    assert inspect(configuration)["status"] == "unavailable"
    assert target.read_bytes() == b"unchanged"


@pytest.mark.parametrize(
    "content",
    [b"", b"unknown", b"x" * 100],
)
def test_invalid_state_preserved(configuration, content):
    root = configuration.DATA_DIR

    with runtime_instance_lock(root):
        path = root / STATE_FILE
        path.write_bytes(content)
        path.chmod(0o600)

    assert inspect(configuration)["status"] == "unavailable"
    assert path.read_bytes() == content


@pytest.mark.parametrize(
    "journal_status",
    [
        "unresolved",
        "children_reaped",
        "invalid_evidence",
        "inspection_unavailable",
        "inspection_incomplete",
    ],
)
def test_journal_blocks_ready_status(
    configuration, monkeypatch, journal_status
):
    with runtime_instance_lock(configuration.DATA_DIR):
        pass

    monkeypatch.setattr(
        diagnostics,
        "inspect_process_recovery",
        Mock(return_value=ProcessRecoveryReport(
            journal_status
        )),
    )

    result = inspect(configuration)

    assert result["status"] == "recovery_required"
    assert result["recovery_allowed"] is False


def test_unclean_state_still_inspects_journal(
    configuration, monkeypatch
):
    with runtime_instance_lock(configuration.DATA_DIR):
        begin_runtime(configuration.DATA_DIR)

    reader = Mock(
        return_value=ProcessRecoveryReport(
            "unresolved",
            entries=(
                ProcessRecoveryEntry(
                    "a" * 32,
                    "registered_pending",
                    pid=12345,
                ),
            ),
        )
    )

    monkeypatch.setattr(
        diagnostics, "inspect_process_recovery", reader
    )

    result = inspect(configuration)

    reader.assert_called_once()
    assert result["status"] == "recovery_required"
    assert result["journal"]["entries"] == 1


def test_external_layout_refused(configuration, tmp_path):
    configuration.LOG_DIR = tmp_path / "external"

    result = inspect(configuration)

    assert result["status"] == "unavailable"
    assert not configuration.DATA_DIR.exists()
    assert not configuration.LOG_DIR.exists()


def test_files_not_modified(configuration):
    root = configuration.DATA_DIR

    with runtime_instance_lock(root):
        begin_runtime(root)
        complete_runtime(root)

    def snapshot():
        return {
            path.name: (
                path.read_bytes(),
                path.stat().st_ino,
                path.stat().st_mtime_ns,
                path.stat().st_mode,
            )
            for path in root.iterdir()
        }

    before = snapshot()

    for _ in range(3):
        assert inspect(configuration)["status"] == "ready"

    assert snapshot() == before


def test_diagnostic_output_sanitized(configuration):
    with runtime_instance_lock(configuration.DATA_DIR):
        pass

    result = inspect(configuration)
    encoded = json.dumps(result)

    assert str(configuration.DATA_DIR) not in encoded
    assert result["read_only"] is True
    assert result["startup_authorized"] is False
    assert result["recovery_allowed"] is False
    assert result["containment"]["containment_verified"] is False


@pytest.mark.parametrize(
    "status,code",
    [
        ("ready", 0),
        ("recovery_required", 2),
        ("busy", 3),
        ("unavailable", 4),
    ],
)
def test_launcher_diagnostic_exit_codes(
    monkeypatch, capsys, status, code
):
    server = Mock()

    monkeypatch.setattr(launcher, "run_server", server)

    monkeypatch.setattr(
        diagnostics,
        "inspect_offline_diagnostics",
        Mock(return_value={"status": status}),
    )

    assert launcher.main(["--diagnose"]) == code
    assert json.loads(capsys.readouterr().out) == {
        "status": status
    }

    server.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        ["--unknown"],
        ["--diagnose", "--start"],
        ["--recover"],
        ["--diagnose", "--diagnose"],
    ],
)
def test_invalid_arguments_never_start_server(
    monkeypatch, args
):
    server = Mock()

    monkeypatch.setattr(launcher, "run_server", server)

    assert launcher.main(args) == 64
    server.assert_not_called()


def test_diagnostics_never_initialize_runtime(
    configuration, monkeypatch, capsys
):
    server = Mock()
    ensure = Mock()

    configuration.ensure_runtime_dirs = ensure

    monkeypatch.setattr(
        launcher, "config", configuration
    )
    monkeypatch.setattr(
        launcher, "run_server", server
    )

    assert launcher.main(["--diagnose"]) == 4

    result = json.loads(capsys.readouterr().out)

    assert result["mode"] == "offline"
    assert result["read_only"] is True

    server.assert_not_called()
    ensure.assert_not_called()

    assert not configuration.DATA_DIR.exists()
