"""Real Linux subreaper cleanup integration tests."""

import subprocess
import sys

import pytest


BOOTSTRAP = """
import errno
import os
import signal
import subprocess
import sys

from app.core.process_subreaper import (
    activate_supervisor_subreaper,
)
from app.core.process_supervisor_cleanup import (
    cleanup_supervisor_children,
    terminate_owned_child,
    SupervisorCleanupError,
)
from app.core.process_supervisor_children import (
    discover_supervisor_children,
)

pid = os.getpid()

assert activate_supervisor_subreaper(
    supervisor_pid=pid,
) is True


def cleanup():
    result = cleanup_supervisor_children(
        supervisor_pid=pid,
        timeout_seconds=5,
        poll_seconds=0.02,
    )

    assert result.no_children_remaining is True

    assert discover_supervisor_children(
        supervisor_pid=pid,
    ) == ()

    try:
        os.waitpid(-1, os.WNOHANG)
    except ChildProcessError as exc:
        assert exc.errno == errno.ECHILD
    else:
        raise AssertionError(
            "Kernel completion not confirmed."
        )

    return result


def spawn_orphans(count, *, separate_session=False,
                  ignore_term=False):
    source = (
        "import os, signal, time\\n"
        "for _ in range(" + str(count) + "):\\n"
        "    if os.fork() == 0:\\n"
        "        if " + repr(separate_session) + ":\\n"
        "            os.setsid()\\n"
        "        if " + repr(ignore_term) + ":\\n"
        "            signal.signal("
        "signal.SIGTERM, signal.SIG_IGN)\\n"
        "        time.sleep(8)\\n"
        "        os._exit(0)\\n"
        "os._exit(0)\\n"
    )

    child = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", source],
        stdin=subprocess.DEVNULL,
        close_fds=True,
    )

    assert child.wait(timeout=5) == 0
"""


def run_isolated(source):
    result = subprocess.run(
        [sys.executable, "-c", BOOTSTRAP + source],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
        start_new_session=True,
    )

    assert result.returncode == 0, (
        result.stdout + result.stderr
    )


def test_real_empty_supervisor():
    run_isolated("""
result = cleanup()
assert result.reaped_children == ()
""")


def test_real_single_adopted_child():
    run_isolated("""
spawn_orphans(1)

children = discover_supervisor_children(
    supervisor_pid=pid,
)

assert len(children) == 1

result = cleanup()

assert result.reaped_children == (
    (children[0], -signal.SIGKILL),
)
""")


@pytest.mark.parametrize("count", [2, 4, 8])
def test_real_multiple_adopted_children(count):
    run_isolated(f"""
spawn_orphans({count})

children = discover_supervisor_children(
    supervisor_pid=pid,
)

assert len(children) == {count}

result = cleanup()

assert len(result.reaped_children) == {count}

assert set(result.reaped_children) == {{
    (child, -signal.SIGKILL)
    for child in children
}}
""")


def test_real_separate_session_child():
    run_isolated("""
spawn_orphans(1, separate_session=True)

result = cleanup()

assert len(result.reaped_children) == 1
assert result.reaped_children[0][1] == -signal.SIGKILL
""")


def test_real_sigterm_ignoring_child():
    run_isolated("""
spawn_orphans(
    1,
    separate_session=True,
    ignore_term=True,
)

result = cleanup()

assert len(result.reaped_children) == 1
assert result.reaped_children[0][1] == -signal.SIGKILL
""")


def test_real_nested_descendants():
    run_isolated("""
source = '''
import os, time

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
'''

child = subprocess.Popen(
    [sys.executable, "-I", "-S", "-c", source],
    stdin=subprocess.DEVNULL,
    close_fds=True,
)

assert child.wait(timeout=5) == 0

result = cleanup()

assert len(result.reaped_children) == 2

assert all(
    code == -signal.SIGKILL
    for _, code in result.reaped_children
)
""")


def test_real_already_exited_child():
    run_isolated("""
child_pid = os.fork()

if child_pid == 0:
    os._exit(17)

evidence = os.waitid(
    os.P_PID,
    child_pid,
    os.WEXITED | os.WNOWAIT,
)

assert evidence.si_pid == child_pid

assert terminate_owned_child(child_pid) is False

result = cleanup()

assert result.reaped_children == (
    (child_pid, 17),
)
""")


def test_real_foreign_process_refused():
    run_isolated("""
try:
    terminate_owned_child(os.getppid())
except SupervisorCleanupError:
    pass
else:
    raise AssertionError(
        "Foreign process ownership accepted."
    )

assert cleanup().reaped_children == ()
""")


def test_real_repeated_cleanup():
    run_isolated("""
spawn_orphans(2)

first = cleanup()
second = cleanup()

assert len(first.reaped_children) == 2
assert second.reaped_children == ()

spawn_orphans(3)

third = cleanup()

assert len(third.reaped_children) == 3
""")


def test_real_mixed_child_exit_statuses():
    run_isolated("""
exited = os.fork()

if exited == 0:
    os._exit(23)

os.waitid(
    os.P_PID,
    exited,
    os.WEXITED | os.WNOWAIT,
)

spawn_orphans(2)

result = cleanup()

assert len(result.reaped_children) == 3

assert (exited, 23) in result.reaped_children

assert sum(
    code == -signal.SIGKILL
    for _, code in result.reaped_children
) == 2
""")
