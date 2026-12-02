"""Protected supervisor launch preparation tests."""

import os
import subprocess
import sys
import time

import pytest

from app.core.process_start_gate import ProcessStartGate
from app.core.process_supervisor_channel import (
    SupervisorChannel,
)
from app.core.process_supervisor_receiver import (
    SupervisorReportReceiver,
)
from app.core.process_supervisor_launch import (
    SupervisorLaunchError,
    supervisor_command,
    supervisor_descriptors,
)


@pytest.fixture
def resources():
    with SupervisorReportReceiver() as receiver:
        with SupervisorChannel() as channel:
            with ProcessStartGate() as gate:
                yield receiver, channel, gate


def command(resources, args=None, **options):
    receiver, channel, _ = resources

    if args is None:
        args = ["synthetic-command"]

    return supervisor_command(
        args,
        report_fd=receiver.child_fd,
        control_fd=channel.child_fd,
        **options,
    )


def descriptors(resources, inherited_fds=()):
    receiver, channel, gate = resources

    return supervisor_descriptors(
        report_fd=receiver.child_fd,
        control_fd=channel.child_fd,
        gate_fd=gate.child_fd,
        inherited_fds=inherited_fds,
    )


def test_isolated_python_command(resources):
    result = command(resources)

    assert result[:5] == [
        sys.executable, "-I", "-S", "-B", "-c",
    ]

    assert os.path.isabs(result[6])
    assert result[-2:] == [
        "--", "synthetic-command",
    ]


def test_timeout_forwarded(resources):
    result = command(
        resources,
        timeout_seconds=12.5,
        grace_seconds=0.5,
        cleanup_seconds=3,
    )

    assert result[result.index("--timeout") + 1] == "12.5"
    assert result[result.index("--grace") + 1] == "0.5"
    assert result[result.index("--cleanup") + 1] == "3"


def test_no_timeout_option(resources):
    assert "--timeout" not in command(resources)


def test_command_arguments_preserved(resources):
    args = [
        "synthetic-command",
        "argument with spaces",
        "--timeout",
        "123",
        "",
        "$HOME",
        ";",
    ]

    result = command(resources, args)

    assert result[result.index("--") + 1:] == args


@pytest.mark.parametrize("args", [
    [],
    "",
    "command",
    [""],
    [None],
    [123],
    ["command", None],
    ["command", "bad\x00argument"],
])
def test_invalid_command_refused(resources, args):
    with pytest.raises(SupervisorLaunchError):
        command(resources, args)


@pytest.mark.parametrize("value", [
    0, -1, True, float("inf"), float("nan"), "5",
])
@pytest.mark.parametrize("option", [
    "timeout_seconds",
    "grace_seconds",
    "cleanup_seconds",
])
def test_invalid_intervals(resources, option, value):
    with pytest.raises(ValueError):
        command(resources, **{option: value})


@pytest.mark.parametrize("fd", [
    -1, 0, 1, 2, True, None, "3",
])
def test_invalid_report_descriptor(resources, fd):
    _, channel, _ = resources

    with pytest.raises(SupervisorLaunchError):
        supervisor_command(
            ["synthetic-command"],
            report_fd=fd,
            control_fd=channel.child_fd,
        )


def test_overlapping_report_and_control(resources):
    receiver, _, _ = resources

    with pytest.raises(SupervisorLaunchError):
        supervisor_command(
            ["synthetic-command"],
            report_fd=receiver.child_fd,
            control_fd=receiver.child_fd,
        )


def test_descriptor_collection(resources):
    receiver, channel, gate = resources

    assert descriptors(resources) == (
        receiver.child_fd,
        channel.child_fd,
        gate.child_fd,
    )


def test_workspace_descriptor(resources, tmp_path):
    fd = os.open(
        tmp_path,
        os.O_RDONLY | os.O_DIRECTORY,
    )

    try:
        assert descriptors(resources, (fd,))[-1] == fd
    finally:
        os.close(fd)


def test_duplicate_descriptor_refused(resources):
    receiver, _, _ = resources

    with pytest.raises(SupervisorLaunchError):
        descriptors(
            resources,
            (receiver.child_fd,),
        )


@pytest.mark.parametrize("value", [
    None, "3", 3, {3},
])
def test_invalid_inherited_descriptors(resources, value):
    with pytest.raises(SupervisorLaunchError):
        descriptors(resources, value)


def test_closed_descriptor_refused(resources):
    read_fd, write_fd = os.pipe()

    os.close(read_fd)
    os.close(write_fd)

    with pytest.raises(OSError):
        descriptors(resources, (read_fd,))


@pytest.mark.parametrize("release", [True, False])
def test_real_gated_supervisor(
    resources, tmp_path, release
):
    receiver, channel, gate = resources

    marker = tmp_path / "executed.txt"

    # An intentionally invalid workspace-local package.
    # The supervisor must not import this package.
    fake_app = tmp_path / "app"
    fake_app.mkdir()

    (fake_app / "__init__.py").write_text(
        "raise RuntimeError('Untrusted workspace import')"
    )

    source = (
        "from pathlib import Path; "
        "Path('executed.txt').write_text('OK')"
    )

    args = command(
        resources,
        [sys.executable, "-I", "-S", "-c", source],
        timeout_seconds=5,
        cleanup_seconds=3,
    )

    wrapped = gate.wrapped_command(args)

    child = subprocess.Popen(
        wrapped,
        cwd=tmp_path,
        pass_fds=descriptors(resources),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )

    try:
        gate.child_started()
        channel.child_started()
        receiver.bind_process(child)

        time.sleep(0.2)

        assert child.poll() is None
        assert not marker.exists()

        if release:
            gate.release()
        else:
            gate.close()

        stdout, stderr = child.communicate(
            timeout=15
        )

        if release:
            assert child.returncode == 0, (
                stdout + stderr
            )

            report = receiver.receive()

            assert report.publication_allowed
            assert report.no_children_remaining is True
            assert marker.read_text() == "OK"

        else:
            assert child.returncode != 0
            assert not marker.exists()

            with pytest.raises(
                RuntimeError
            ):
                receiver.receive()

    finally:
        gate.close()
        channel.close()

        if child.poll() is None:
            try:
                child.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.communicate(timeout=15)
