"""Kernel integration tests for supervisor reporting V2."""

import json
import os
import select
import subprocess
import sys
import tempfile

import pytest

from app.core.process_supervisor_channel import (
    SupervisorChannel,
)
from app.core.process_supervisor_report_v2 import (
    validate_controlled_supervisor_report,
    SupervisorReportError,
)
from app.core.process_supervisor_entry_v2 import (
    validate_descriptors,
)


def run_entry(
    source,
    *,
    timeout=5,
    stop=None,
):
    with tempfile.TemporaryFile() as report:
        with SupervisorChannel() as channel:
            report_fd = report.fileno()
            control_fd = channel.child_fd

            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "app.core.process_supervisor_entry_v2",
                    "--report-fd",
                    str(report_fd),
                    "--control-fd",
                    str(control_fd),
                    "--timeout",
                    str(timeout),
                    "--grace",
                    "0.3",
                    "--cleanup",
                    "3",
                    "--",
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    source,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=(report_fd, control_fd),
                start_new_session=True,
            )

            try:
                channel.child_started()

                if stop is not None:
                    readable, _, _ = select.select(
                        [process.stdout], [], [], 5
                    )

                    assert readable, "Readiness timeout."

                    assert (
                        process.stdout.readline()
                        == b"READY\n"
                    )

                    if stop == "parent_lost":
                        channel.close()
                    else:
                        channel.request_stop(stop)

                stdout, stderr = process.communicate(
                    timeout=15
                )

                report.seek(0)

                payload = report.read(
                    4 * 1024 * 1024 + 1
                )

                return (
                    payload,
                    process.pid,
                    process.returncode,
                    stdout,
                    stderr,
                )

            finally:
                if process.poll() is None:
                    channel.close()

                    try:
                        process.communicate(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate(timeout=15)


def validated(source, **kwargs):
    payload, pid, code, stdout, stderr = run_entry(
        source, **kwargs
    )

    assert code == 0, stdout + stderr + payload

    return validate_controlled_supervisor_report(
        payload,
        expected_pid=pid,
        supervisor_returncode=code,
    )


@pytest.mark.parametrize("code", [
    0, 1, 7, 23, 125, 255,
])
def test_real_exit_report(code):
    result = validated(
        f"import sys; sys.exit({code})"
    )

    assert result.returncode == code
    assert result.stop_reason is None
    assert result.no_children_remaining is True
    assert result.reaped_children == ()

    assert result.publication_allowed is (code == 0)


@pytest.mark.parametrize("reason", [
    "cancelled",
    "shutdown",
    "parent_lost",
])
def test_real_stop_report(reason):
    result = validated(
        "import time; "
        "print('READY', flush=True); "
        "time.sleep(8)",
        stop=reason,
    )

    assert result.returncode == -15
    assert result.stop_reason == reason
    assert result.publication_allowed is False


def test_real_timeout_report():
    result = validated(
        "import time; time.sleep(8)",
        timeout=0.5,
    )

    assert result.stop_reason == "timeout"
    assert result.publication_allowed is False


def test_real_escalation_report():
    result = validated(
        "import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('READY', flush=True); "
        "time.sleep(8)",
        stop="cancelled",
    )

    assert result.returncode == -9
    assert result.stop_reason == "cancelled"
    assert result.publication_allowed is False


def test_real_descendant_report():
    result = validated("""
import os
import time

read_fd, write_fd = os.pipe()

if os.fork() == 0:
    os.close(read_fd)
    os.setsid()
    os.write(write_fd, b"R")
    os.close(write_fd)
    time.sleep(8)
    os._exit(0)

os.close(write_fd)
assert os.read(read_fd, 1) == b"R"
os.close(read_fd)
os._exit(0)
""")

    assert result.returncode == 0
    assert result.no_children_remaining is True
    assert len(result.reaped_children) == 1
    assert result.reaped_children[0][1] == -9
    assert result.publication_allowed is False


def test_real_stdout_not_used_as_report():
    result = validated(
        "print('{\"version\":999}', flush=True)"
    )

    assert result.returncode == 0
    assert result.publication_allowed is True


def test_invalid_timeout_reports_unresolved():
    payload, pid, code, _, _ = run_entry(
        "raise RuntimeError('Must not execute')",
        timeout=-1,
    )

    assert code == 1

    report = json.loads(payload)

    assert report["version"] == 2
    assert report["status"] == "unresolved"
    assert report["supervisor_pid"] == pid
    assert report["no_children_remaining"] is False

    with pytest.raises(SupervisorReportError):
        validate_controlled_supervisor_report(
            payload,
            expected_pid=pid,
            supervisor_returncode=code,
        )


@pytest.mark.parametrize("fd", [
    -1, 0, 1, 2, True, None, "3",
])
def test_invalid_descriptor_refused(fd):
    with pytest.raises(ValueError):
        validate_descriptors(fd, 10)


def test_overlapping_descriptors_refused():
    with tempfile.TemporaryFile() as report:
        fd = report.fileno()

        with pytest.raises(ValueError):
            validate_descriptors(fd, fd)


def test_nonempty_report_refused():
    with tempfile.TemporaryFile() as report:
        with SupervisorChannel() as channel:
            report.write(b"Existing evidence")
            report.flush()
            report.seek(0)

            with pytest.raises(ValueError):
                validate_descriptors(
                    report.fileno(),
                    channel.child_fd,
                )

            assert report.read() == b"Existing evidence"


def test_regular_control_file_refused():
    with tempfile.TemporaryFile() as report:
        with tempfile.TemporaryFile() as control:
            with pytest.raises(ValueError):
                validate_descriptors(
                    report.fileno(),
                    control.fileno(),
                )


def test_pipe_report_refused():
    with SupervisorChannel() as report:
        with SupervisorChannel() as control:
            with pytest.raises(ValueError):
                validate_descriptors(
                    report.child_fd,
                    control.child_fd,
                )


def test_nonzero_report_position_refused():
    with tempfile.TemporaryFile() as report:
        with SupervisorChannel() as channel:
            report.seek(1)

            with pytest.raises(ValueError):
                validate_descriptors(
                    report.fileno(),
                    channel.child_fd,
                )


def test_descriptors_marked_noninheritable():
    with tempfile.TemporaryFile() as report:
        with SupervisorChannel() as channel:
            report_fd = report.fileno()
            control_fd = channel.child_fd

            os.set_inheritable(report_fd, True)
            os.set_inheritable(control_fd, True)

            validate_descriptors(
                report_fd,
                control_fd,
            )

            assert not os.get_inheritable(report_fd)
            assert not os.get_inheritable(control_fd)
