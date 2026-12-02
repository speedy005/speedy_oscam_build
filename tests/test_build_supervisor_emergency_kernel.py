"""Real kernel tests for independent emergency cleanup."""

import subprocess
import sys

import pytest


BOOTSTRAP = r"""
import errno
import os
import select
import sys
import time

from app.core.process_supervisor_execution import (
    execute_controlled_build,
)
from app.core.process_supervisor_channel import (
    SupervisorControlReader,
    SupervisorChannelError,
)
from app.core.process_supervisor_children import (
    discover_supervisor_children,
)

mode = sys.argv[1]
failure = sys.argv[2]

ready_read, ready_write = os.pipe()
control_read, control_write = os.pipe()

os.set_inheritable(ready_write, True)

# The synthetic build receives its readiness descriptor
# through stdout, rather than inheriting control descriptors.
os.close(ready_read)
os.close(ready_write)

source = r'''
import os
import signal
import sys
import time

mode = sys.argv[1]

if mode == "ignore_term":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)

if mode in ("descendant", "nested", "multiple"):
    read_fd, write_fd = os.pipe()

    count = 3 if mode == "multiple" else 1

    for _ in range(count):
        if os.fork() == 0:
            os.close(read_fd)
            os.setsid()

            if mode == "nested":
                if os.fork() == 0:
                    os.close(write_fd)
                    time.sleep(8)
                    os._exit(0)

            os.write(write_fd, b"R")
            os.close(write_fd)

            time.sleep(8)
            os._exit(0)

    os.close(write_fd)

    received = b""

    while len(received) < count:
        chunk = os.read(
            read_fd, count - len(received)
        )

        if not chunk:
            raise RuntimeError("Readiness incomplete.")

        received += chunk

    os.close(read_fd)

print("READY", flush=True)
time.sleep(8)
'''

# Redirect only the synthetic child's output to a
# dedicated readiness pipe.
output_read, output_write = os.pipe()
saved_stdout = os.dup(1)

os.dup2(output_write, 1)
os.close(output_write)

original = RuntimeError("Permanent control failure")

with SupervisorControlReader(control_read) as channel:

    class BrokenReader:
        def __init__(self):
            self.ready = False
            self.failures = 0

        def poll(self):
            if not self.ready:
                readable, _, _ = select.select(
                    [output_read], [], [], 0
                )

                if not readable:
                    return None

                payload = os.read(output_read, 4096)

                if payload != b"READY\n":
                    raise AssertionError(
                        "Unexpected readiness payload."
                    )

                self.ready = True

                if failure == "invalid_token":
                    os.write(control_write, b"X")

                elif failure == "closed_reader":
                    channel.close()

            self.failures += 1

            if failure == "exception":
                raise original

            return channel.poll()

    reader = BrokenReader()

    started = time.monotonic()

    try:
        execute_controlled_build(
            [
                sys.executable,
                "-I",
                "-S",
                "-c",
                source,
                mode,
            ],
            supervisor_pid=os.getpid(),
            reader=reader,
            timeout_seconds=5,
            grace_seconds=0.3,
            cleanup_seconds=3,
            poll_seconds=0.02,
        )

    except (RuntimeError, SupervisorChannelError) as exc:
        assert reader.ready
        assert reader.failures == 1

        if failure == "exception":
            assert exc is original

        elif failure == "invalid_token":
            assert isinstance(
                exc, SupervisorChannelError
            )
            assert "Invalid" in str(exc)

        elif failure == "closed_reader":
            assert isinstance(
                exc, SupervisorChannelError
            )
            assert "closed" in str(exc)

        assert not any(
            "Emergency cleanup failed" in note
            for note in getattr(exc, "__notes__", ())
        )

    else:
        raise AssertionError(
            "Control failure incorrectly accepted."
        )

    finally:
        os.dup2(saved_stdout, 1)
        os.close(saved_stdout)
        os.close(output_read)
        os.close(control_write)

elapsed = time.monotonic() - started

assert elapsed < 7, elapsed

assert discover_supervisor_children(
    supervisor_pid=os.getpid()
) == ()

try:
    os.waitpid(-1, os.WNOHANG)
except ChildProcessError as exc:
    assert exc.errno == errno.ECHILD
else:
    raise AssertionError(
        "Emergency cleanup left children behind."
    )

print("EMERGENCY_CLEANUP_CONFIRMED", flush=True)
"""


def run_emergency(mode, failure):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            BOOTSTRAP,
            mode,
            failure,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=20,
        start_new_session=True,
    )

    assert result.returncode == 0, (
        result.stdout + result.stderr
    )

    assert (
        result.stdout.strip()
        == "EMERGENCY_CLEANUP_CONFIRMED"
    )


@pytest.mark.parametrize("mode", [
    "normal",
    "ignore_term",
    "descendant",
    "nested",
    "multiple",
])
def test_real_permanent_control_failure(mode):
    run_emergency(mode, "exception")


@pytest.mark.parametrize("mode", [
    "normal",
    "ignore_term",
    "descendant",
    "nested",
    "multiple",
])
def test_real_invalid_control_token(mode):
    run_emergency(mode, "invalid_token")


@pytest.mark.parametrize("mode", [
    "normal",
    "ignore_term",
    "descendant",
    "nested",
    "multiple",
])
def test_real_closed_control_reader(mode):
    run_emergency(mode, "closed_reader")
