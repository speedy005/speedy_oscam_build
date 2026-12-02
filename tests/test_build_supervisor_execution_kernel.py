"""Real kernel tests for controlled supervisor execution."""

import json
import os
import subprocess
import sys

import pytest

from app.core.process_supervisor_channel import (
    SupervisorChannel,
)


BOOTSTRAP = """
import errno
import json
import os
import sys

from app.core.process_supervisor_channel import (
    SupervisorControlReader,
)
from app.core.process_supervisor_execution import (
    execute_controlled_build,
)

with SupervisorControlReader(int(sys.argv[1])) as reader:
    result = execute_controlled_build(
        [sys.executable, "-I", "-S", "-c", sys.argv[2]],
        supervisor_pid=os.getpid(),
        reader=reader,
        timeout_seconds=float(sys.argv[3]),
        grace_seconds=0.3,
        cleanup_seconds=3,
        poll_seconds=0.02,
    )

try:
    os.waitpid(-1, os.WNOHANG)
except ChildProcessError as exc:
    assert exc.errno == errno.ECHILD
else:
    raise AssertionError("Remaining children.")

print(json.dumps({
    "returncode": result.returncode,
    "stop_reason": result.stop_reason,
    "reaped_children": result.reaped_children,
    "no_children_remaining": result.no_children_remaining,
}), flush=True)
"""


def run_supervisor(
    source,
    *,
    timeout=3,
    stop=None,
    before_start=False,
):
    with SupervisorChannel() as channel:
        fd = channel.child_fd

        process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                BOOTSTRAP,
                str(fd),
                source,
                str(timeout),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            pass_fds=(fd,),
            start_new_session=True,
        )

        try:
            channel.child_started()

            if stop is not None:
                if not before_start:
                    import select

                    ready, _, _ = select.select(
                        [process.stdout], [], [], 5
                    )

                    assert ready, "Child readiness timeout."

                    assert (
                        process.stdout.readline().strip()
                        == "READY"
                    )

                if stop == "parent_lost":
                    channel.close()
                else:
                    channel.request_stop(stop)

            stdout, stderr = process.communicate(
                timeout=15
            )

            assert process.returncode == 0, (
                stdout + stderr
            )

            result = json.loads(stdout.strip())

            assert result["no_children_remaining"] is True

            return result

        finally:
            if process.poll() is None:
                channel.close()

                try:
                    process.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate(timeout=15)


@pytest.mark.parametrize("code", [0, 1, 7, 23, 125, 255])
def test_real_exit_codes(code):
    result = run_supervisor(
        f"import sys; sys.exit({code})"
    )

    assert result["returncode"] == code
    assert result["stop_reason"] is None
    assert result["reaped_children"] == []


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown", "parent_lost",
])
def test_real_running_child_stop(reason):
    result = run_supervisor(
        "import time; "
        "print('READY', flush=True); "
        "time.sleep(8)",
        timeout=6,
        stop=reason,
    )

    assert result["returncode"] == -15
    assert result["stop_reason"] == reason


def test_real_timeout():
    result = run_supervisor(
        "import time; time.sleep(8)",
        timeout=0.5,
    )

    assert result["returncode"] == -15
    assert result["stop_reason"] == "timeout"


def test_real_timeout_escalation():
    result = run_supervisor(
        "import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "time.sleep(8)",
        timeout=1,
    )

    assert result["returncode"] == -9
    assert result["stop_reason"] == "timeout"


def test_real_cancel_escalation():
    result = run_supervisor(
        "import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('READY', flush=True); "
        "time.sleep(8)",
        timeout=6,
        stop="cancelled",
    )

    assert result["returncode"] == -9
    assert result["stop_reason"] == "cancelled"


def test_real_descendant_cleanup():
    result = run_supervisor("""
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

    assert result["returncode"] == 0
    assert result["stop_reason"] is None

    assert len(result["reaped_children"]) == 1

    assert result["reaped_children"][0][1] == -9


def test_real_cancel_with_descendant():
    result = run_supervisor("""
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

print("READY", flush=True)
time.sleep(8)
""",
        timeout=6,
        stop="cancelled",
    )

    assert result["returncode"] == -15
    assert result["stop_reason"] == "cancelled"

    assert len(result["reaped_children"]) == 1
    assert result["reaped_children"][0][1] == -9


def test_real_nested_descendants():
    result = run_supervisor("""
import os
import time

read_fd, write_fd = os.pipe()

if os.fork() == 0:
    os.close(read_fd)
    os.setsid()

    if os.fork() == 0:
        os.close(write_fd)
        time.sleep(8)
        os._exit(0)

    os.write(write_fd, b"R")
    os.close(write_fd)
    time.sleep(8)
    os._exit(0)

os.close(write_fd)
assert os.read(read_fd, 1) == b"R"
os.close(read_fd)
os._exit(0)
""")

    assert result["returncode"] == 0
    assert len(result["reaped_children"]) == 2

    assert all(
        code == -9
        for _, code in result["reaped_children"]
    )


def test_real_repeated_supervisor_execution():
    source = """
import errno
import os
import sys

from app.core.process_supervisor_execution import (
    execute_controlled_build,
)

class Reader:
    def poll(self):
        return None

for code in (0, 7, 0, 23, 0):
    result = execute_controlled_build(
        [
            sys.executable,
            "-I", "-S", "-c",
            "import sys; sys.exit(" + str(code) + ")",
        ],
        supervisor_pid=os.getpid(),
        reader=Reader(),
        timeout_seconds=3,
        poll_seconds=0.02,
    )

    assert result.returncode == code
    assert result.stop_reason is None
    assert result.no_children_remaining is True

    try:
        os.waitpid(-1, os.WNOHANG)
    except ChildProcessError as exc:
        assert exc.errno == errno.ECHILD
    else:
        raise AssertionError("Remaining children.")
"""

    result = subprocess.run(
        [sys.executable, "-c", source],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=20,
        start_new_session=True,
    )

    assert result.returncode == 0, (
        result.stdout + result.stderr
    )


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown", "parent_lost",
])
def test_real_stop_before_execution(reason):
    with SupervisorChannel() as channel:
        fd = os.dup(channel.child_fd)

        try:
            channel.child_started()

            if reason == "parent_lost":
                channel.close()
            else:
                channel.request_stop(reason)

            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    BOOTSTRAP,
                    str(fd),
                    "raise RuntimeError('Must not execute')",
                    "3",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                pass_fds=(fd,),
                timeout=15,
                start_new_session=True,
            )

            assert result.returncode == 0, result.stderr

            report = json.loads(result.stdout)

            assert report["returncode"] == 125
            assert report["stop_reason"] == reason
            assert report["no_children_remaining"] is True
            assert report["reaped_children"] == []

        finally:
            os.close(fd)
