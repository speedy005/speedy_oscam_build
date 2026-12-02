"""Regression tests for supervisor entry descriptor handling."""

import json
import os
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from app.core import process_supervisor_entry_v2 as entry


@pytest.fixture
def directories(tmp_path):
    with ExitStack() as stack:
        descriptors = []

        for index in range(4):
            path = tmp_path / str(index)
            path.mkdir()

            fd = os.open(
                path,
                os.O_RDONLY
                | os.O_DIRECTORY
                | os.O_CLOEXEC,
            )

            stack.callback(os.close, fd)
            descriptors.append(fd)

        yield tuple(descriptors)


@pytest.fixture
def channels(tmp_path):
    path = tmp_path / "report.json"

    report_fd = os.open(
        path,
        os.O_CREAT
        | os.O_EXCL
        | os.O_RDWR
        | os.O_CLOEXEC,
        0o600,
    )

    control_fd, writer_fd = os.pipe()

    try:
        yield SimpleNamespace(
            path=path,
            report_fd=report_fd,
            control_fd=control_fd,
            writer_fd=writer_fd,
        )

    finally:
        for fd in (
            report_fd,
            control_fd,
            writer_fd,
        ):
            try:
                os.close(fd)
            except OSError:
                pass


def prepare(value, channels):
    return entry.prepare_supervisor_child_descriptors(
        value,
        report_fd=channels.report_fd,
        control_fd=channels.control_fd,
    )


@pytest.mark.parametrize("count", [0, 1, 2, 3])
def test_valid_directory_descriptors(
    directories, channels, count
):
    selected = directories[:count]

    for fd in selected:
        os.set_inheritable(fd, True)

    assert prepare(selected, channels) is selected

    for fd in selected:
        assert not os.get_inheritable(fd)
        os.fstat(fd)


@pytest.mark.parametrize(
    "value",
    [None, [], {}, "3", 3, True],
)
def test_invalid_collection(value, channels):
    with pytest.raises(
        ValueError,
        match="Invalid supervisor child descriptor collection",
    ):
        prepare(value, channels)


@pytest.mark.parametrize(
    "value",
    [None, True, False, -1, 0, 1, 2, "3", 3.0],
)
def test_invalid_descriptor(value, channels):
    with pytest.raises(
        ValueError,
        match="Invalid supervisor child descriptor",
    ):
        prepare((value,), channels)


def test_descriptor_limit(directories, channels):
    with pytest.raises(
        ValueError,
        match="Supervisor child descriptor limit exceeded",
    ):
        prepare(directories, channels)


def test_duplicate_descriptor(directories, channels):
    fd = directories[0]

    with pytest.raises(
        ValueError,
        match="Duplicate supervisor child descriptor",
    ):
        prepare((fd, fd), channels)


@pytest.mark.parametrize(
    "channel",
    ["report_fd", "control_fd"],
)
def test_channel_overlap(channels, channel):
    with pytest.raises(
        ValueError,
        match="Supervisor child descriptors overlap",
    ):
        prepare(
            (getattr(channels, channel),),
            channels,
        )


def test_regular_file_rejected(tmp_path, channels):
    path = tmp_path / "ordinary-file"
    path.write_bytes(b"test")

    fd = os.open(path, os.O_RDONLY)

    try:
        with pytest.raises(
            ValueError,
            match="Supervisor child directory descriptor required",
        ):
            prepare((fd,), channels)
    finally:
        os.close(fd)


def test_pipe_rejected(channels):
    with pytest.raises(
        ValueError,
        match="Supervisor child directory descriptor required",
    ):
        prepare(
            (channels.writer_fd,),
            channels,
        )


def test_closed_descriptor(tmp_path, channels):
    fd = os.open(
        tmp_path,
        os.O_RDONLY | os.O_DIRECTORY,
    )

    os.close(fd)

    with pytest.raises(OSError):
        prepare((fd,), channels)


def test_validate_all_before_mutation(
    directories, channels
):
    fd = directories[0]
    os.set_inheritable(fd, True)

    try:
        with pytest.raises(ValueError):
            prepare(
                (fd, channels.writer_fd),
                channels,
            )

        assert os.get_inheritable(fd)
    finally:
        os.set_inheritable(fd, False)


def test_original_validator_called(
    monkeypatch, directories, channels
):
    original = entry.validate_supervisor_pass_fds
    calls = []

    def validate(value):
        calls.append(value)

        for fd in value:
            assert not os.get_inheritable(fd)

        return original(value)

    monkeypatch.setattr(
        entry,
        "validate_supervisor_pass_fds",
        validate,
    )

    selected = directories[:3]

    assert prepare(selected, channels) == selected
    assert calls == [selected]


@pytest.fixture
def simulated_execution(monkeypatch):
    calls = []

    def execute(command, **kwargs):
        calls.append((command, kwargs))

        return SimpleNamespace(
            returncode=0,
            reaped_children=(),
            no_children_remaining=True,
            stop_reason=None,
        )

    monkeypatch.setattr(
        entry,
        "execute_controlled_build",
        execute,
    )

    return calls


@pytest.mark.parametrize("count", [0, 1, 2, 3])
def test_entry_descriptor_forwarding(
    directories,
    channels,
    simulated_execution,
    count,
):
    selected = directories[:count]

    for fd in selected:
        os.set_inheritable(fd, True)

    command = (
        "/usr/bin/bwrap",
        "--",
        "/usr/bin/false",
    )

    result = entry.run_controlled_supervisor(
        command,
        report_fd=channels.report_fd,
        control_fd=channels.control_fd,
        timeout_seconds=30,
        pass_fds=selected,
    )

    assert result == 0
    assert len(simulated_execution) == 1

    actual_command, options = simulated_execution[0]

    assert actual_command == command
    assert options["supervisor_pid"] == os.getpid()
    assert options["timeout_seconds"] == 30
    assert options["grace_seconds"] == 2.0
    assert options["cleanup_seconds"] == 5.0

    if selected:
        assert options["pass_fds"] == selected
    else:
        assert "pass_fds" not in options

    report = json.loads(channels.path.read_text())

    assert report["version"] == 2
    assert report["status"] == "completed"
    assert report["returncode"] == 0
    assert report["no_children_remaining"] is True
    assert report["stop_reason"] is None

    for fd in selected:
        os.fstat(fd)
        assert not os.get_inheritable(fd)


def test_legacy_entry(
    channels,
    simulated_execution,
):
    result = entry.run_controlled_supervisor(
        ("/usr/bin/false",),
        report_fd=channels.report_fd,
        control_fd=channels.control_fd,
    )

    assert result == 0
    assert len(simulated_execution) == 1
    assert "pass_fds" not in simulated_execution[0][1]

    report = json.loads(channels.path.read_text())
    assert report["status"] == "completed"


@pytest.mark.parametrize(
    "scenario",
    [
        "boolean",
        "duplicate",
        "report_overlap",
        "control_overlap",
        "pipe",
        "too_many",
    ],
)
def test_invalid_handoff_prevents_execution(
    channels,
    directories,
    simulated_execution,
    scenario,
):
    values = {
        "boolean": (True,),
        "duplicate": (directories[0], directories[0]),
        "report_overlap": (channels.report_fd,),
        "control_overlap": (channels.control_fd,),
        "pipe": (channels.writer_fd,),
        "too_many": directories,
    }

    result = entry.run_controlled_supervisor(
        ("/usr/bin/false",),
        report_fd=channels.report_fd,
        control_fd=channels.control_fd,
        pass_fds=values[scenario],
    )

    assert result == 1
    assert simulated_execution == []

    report = json.loads(channels.path.read_text())

    assert report["version"] == 2
    assert report["status"] == "unresolved"
    assert report["no_children_remaining"] is False
    assert report["error_type"] == "ValueError"


def test_validator_failure_prevents_execution(
    monkeypatch,
    channels,
    directories,
    simulated_execution,
):
    def reject(value):
        raise RuntimeError("Descriptor verification failed.")

    monkeypatch.setattr(
        entry,
        "validate_supervisor_pass_fds",
        reject,
    )

    result = entry.run_controlled_supervisor(
        ("/usr/bin/false",),
        report_fd=channels.report_fd,
        control_fd=channels.control_fd,
        pass_fds=directories[:3],
    )

    assert result == 1
    assert simulated_execution == []

    report = json.loads(channels.path.read_text())

    assert report["status"] == "unresolved"
    assert report["error_type"] == "RuntimeError"


def test_execution_failure_report(
    monkeypatch,
    channels,
    directories,
):
    def fail(command, **kwargs):
        assert kwargs["pass_fds"] == directories[:3]
        raise RuntimeError("Simulated execution failure.")

    monkeypatch.setattr(
        entry,
        "execute_controlled_build",
        fail,
    )

    result = entry.run_controlled_supervisor(
        ("/usr/bin/false",),
        report_fd=channels.report_fd,
        control_fd=channels.control_fd,
        pass_fds=directories[:3],
    )

    assert result == 1

    report = json.loads(channels.path.read_text())

    assert report["status"] == "unresolved"
    assert report["no_children_remaining"] is False

    for fd in directories[:3]:
        os.fstat(fd)
        assert not os.get_inheritable(fd)


def test_production_gate():
    from installer.process_isolation import (
        ProcessIsolationError,
        require_production_isolation,
    )

    with pytest.raises(
        ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        require_production_isolation()
