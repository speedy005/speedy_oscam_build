"""Supervisor report receiver security tests."""

import json
import os
import stat
import subprocess
import sys

from unittest.mock import Mock

import pytest

from app.core.process_supervisor_receiver import (
    SupervisorReportReceiver,
    SupervisorReportError,
    MAX_REPORT_BYTES,
)
from app.core.process_supervisor_channel import (
    SupervisorChannel,
)


PID = 12345


@pytest.fixture
def receiver():
    with SupervisorReportReceiver() as value:
        yield value


def process(returncode=0, pid=PID):
    return Mock(
        pid=pid,
        poll=Mock(return_value=returncode),
    )


def payload(**changes):
    report = {
        "version": 2,
        "status": "completed",
        "supervisor_pid": PID,
        "returncode": 0,
        "reaped_children": [],
        "no_children_remaining": True,
        "stop_reason": None,
    }

    report.update(changes)

    return (
        json.dumps(report) + "\n"
    ).encode("utf-8")


def prepare(receiver, data=None, returncode=0):
    fd = receiver.child_fd

    if data is None:
        data = payload()

    os.write(fd, data)

    child = process(returncode)

    receiver.bind_process(child)

    return child, fd


def test_private_report_file(receiver):
    fd = receiver.child_fd
    info = os.fstat(fd)

    assert stat.S_ISREG(info.st_mode)
    assert info.st_nlink == 0
    assert stat.S_IMODE(info.st_mode) == 0o600
    assert info.st_size == 0
    assert not os.get_inheritable(fd)


def test_successful_reception(receiver):
    prepare(receiver)

    report = receiver.receive()

    assert report.supervisor_pid == PID
    assert report.publication_allowed is True


@pytest.mark.parametrize("code", [
    1, 7, 125, 255, -9, -15,
])
def test_failed_build_report(receiver, code):
    prepare(
        receiver,
        payload(returncode=code),
    )

    report = receiver.receive()

    assert report.returncode == code
    assert report.publication_allowed is False


@pytest.mark.parametrize("reason", [
    "cancelled",
    "shutdown",
    "parent_lost",
    "timeout",
])
def test_stopped_build_report(receiver, reason):
    prepare(
        receiver,
        payload(stop_reason=reason),
    )

    report = receiver.receive()

    assert report.stop_reason == reason
    assert report.publication_allowed is False


def test_descendant_report(receiver):
    prepare(
        receiver,
        payload(reaped_children=[[23456, -9]]),
    )

    report = receiver.receive()

    assert report.reaped_children == ((23456, -9),)
    assert report.publication_allowed is False


def test_receive_before_binding_refused(receiver):
    with pytest.raises(
        SupervisorReportError,
        match="not bound",
    ):
        receiver.receive()


def test_running_supervisor_refused(receiver):
    child, _ = prepare(
        receiver,
        returncode=None,
    )

    with pytest.raises(
        SupervisorReportError,
        match="still running",
    ):
        receiver.receive()

    child.poll.return_value = 0

    assert receiver.receive().publication_allowed


@pytest.mark.parametrize("code", [
    1, -9, -15, True, "0",
])
def test_failed_supervisor_refused(receiver, code):
    prepare(receiver, returncode=code)

    with pytest.raises(SupervisorReportError):
        receiver.receive()


def test_wrong_report_pid_refused(receiver):
    prepare(
        receiver,
        payload(supervisor_pid=99999),
    )

    with pytest.raises(SupervisorReportError):
        receiver.receive()


def test_changed_process_identity_refused(receiver):
    child, _ = prepare(receiver)

    child.pid = 99999

    with pytest.raises(
        SupervisorReportError,
        match="identity",
    ):
        receiver.receive()


def test_duplicate_binding_refused(receiver):
    receiver.bind_process(process())

    with pytest.raises(SupervisorReportError):
        receiver.bind_process(process())


def test_descriptor_after_binding_refused(receiver):
    receiver.bind_process(process())

    with pytest.raises(SupervisorReportError):
        _ = receiver.child_fd


@pytest.mark.parametrize("pid", [
    0, -1, True, None, "12345",
])
def test_invalid_process_identity(receiver, pid):
    with pytest.raises(SupervisorReportError):
        receiver.bind_process(process(pid=pid))


def test_self_binding_refused(receiver):
    with pytest.raises(SupervisorReportError):
        receiver.bind_process(
            process(pid=os.getpid())
        )


def test_empty_report_refused(receiver):
    prepare(receiver, b"")

    with pytest.raises(SupervisorReportError):
        receiver.receive()


def test_oversized_report_refused(receiver):
    fd = receiver.child_fd

    os.ftruncate(fd, MAX_REPORT_BYTES + 1)

    receiver.bind_process(process())

    with pytest.raises(
        SupervisorReportError,
        match="size",
    ):
        receiver.receive()


@pytest.mark.parametrize("data", [
    b"{}",
    b"{}\n",
    b"{}\n{}\n",
    b"\xff\n",
])
def test_invalid_report_refused(receiver, data):
    prepare(receiver, data)

    with pytest.raises(SupervisorReportError):
        receiver.receive()


def test_changed_permissions_refused(receiver):
    _, fd = prepare(receiver)

    os.fchmod(fd, 0o644)

    with pytest.raises(SupervisorReportError):
        receiver.receive()


def test_single_use_report(receiver):
    prepare(receiver)

    receiver.receive()

    with pytest.raises(
        SupervisorReportError,
        match="consumed",
    ):
        receiver.receive()


def test_invalid_report_cannot_be_replaced(receiver):
    _, fd = prepare(receiver, b"Invalid")

    with pytest.raises(SupervisorReportError):
        receiver.receive()

    os.ftruncate(fd, 0)
    os.pwrite(fd, payload(), 0)

    with pytest.raises(
        SupervisorReportError,
        match="consumed",
    ):
        receiver.receive()


def test_file_position_independent(receiver):
    _, fd = prepare(receiver)

    os.lseek(fd, 100, os.SEEK_SET)

    assert receiver.receive().publication_allowed

    assert os.lseek(
        fd, 0, os.SEEK_CUR
    ) == 100


def test_close_is_idempotent(receiver):
    fd = receiver.child_fd

    receiver.close()
    receiver.close()

    with pytest.raises(OSError):
        os.fstat(fd)


def test_closed_receiver_refuses_operations(receiver):
    receiver.close()

    with pytest.raises(SupervisorReportError):
        receiver.receive()

    with pytest.raises(SupervisorReportError):
        receiver.bind_process(process())

    with pytest.raises(SupervisorReportError):
        _ = receiver.child_fd


@pytest.mark.parametrize("code", [0, 7, 23])
def test_real_supervisor_reception(receiver, code):
    with SupervisorChannel() as channel:
        report_fd = receiver.child_fd
        control_fd = channel.child_fd

        child = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "app.core.process_supervisor_entry_v2",
                "--report-fd",
                str(report_fd),
                "--control-fd",
                str(control_fd),
                "--timeout",
                "5",
                "--cleanup",
                "3",
                "--",
                sys.executable,
                "-I",
                "-S",
                "-c",
                f"import sys; sys.exit({code})",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=(report_fd, control_fd),
            start_new_session=True,
        )

        try:
            channel.child_started()
            receiver.bind_process(child)

            stdout, stderr = child.communicate(
                timeout=15
            )

            assert child.returncode == 0, (
                stdout + stderr
            )

            report = receiver.receive()

            assert report.supervisor_pid == child.pid
            assert report.returncode == code
            assert report.no_children_remaining is True

            assert (
                report.publication_allowed
                is (code == 0)
            )

        finally:
            if child.poll() is None:
                channel.close()

                try:
                    child.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.communicate(timeout=15)
