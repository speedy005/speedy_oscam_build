"""Supervisor direct-child discovery tests."""

import os
import subprocess
import sys
from unittest.mock import Mock

import pytest

from app.core import process_supervisor_children as module


@pytest.mark.parametrize("payload, expected", [
    (b"", ()),
    (b" ", ()),
    (b"123 ", (123,)),
    (b"321 123 ", (123, 321)),
    (b"123 456\n", (123, 456)),
])
def test_valid_child_snapshots(payload, expected):
    assert module.parse_child_ids(
        payload,
        supervisor_pid=999,
    ) == expected


@pytest.mark.parametrize("payload", [
    None,
    "",
    [],
    b"0",
    b"-1",
    b"+123",
    b"abc",
    b"123.4",
    b"999",
    b"123 123",
    b"2147483648",
    b"999999999999999999999",
    b"123\x00",
])
def test_invalid_child_snapshots(payload):
    with pytest.raises(module.SupervisorChildrenError):
        module.parse_child_ids(
            payload,
            supervisor_pid=999,
        )


@pytest.mark.parametrize("pid", [
    None, True, 0, -1, "123",
])
def test_invalid_supervisor_identity(pid):
    with pytest.raises(module.SupervisorChildrenError):
        module.parse_child_ids(
            b"",
            supervisor_pid=pid,
        )


def test_payload_limit(monkeypatch):
    monkeypatch.setattr(module, "MAX_BYTES", 3)

    with pytest.raises(module.SupervisorChildrenError):
        module.parse_child_ids(
            b"1234",
            supervisor_pid=999,
        )


def test_child_count_limit(monkeypatch):
    monkeypatch.setattr(module, "MAX_CHILDREN", 1)

    with pytest.raises(module.SupervisorChildrenError):
        module.parse_child_ids(
            b"123 456",
            supervisor_pid=999,
        )


def test_foreign_supervisor_refused():
    with pytest.raises(module.SupervisorChildrenError):
        module.discover_supervisor_children(
            supervisor_pid=os.getpid() + 1,
        )


def test_inactive_subreaper_refused(monkeypatch):
    monkeypatch.setattr(
        module,
        "read_subreaper_state",
        Mock(return_value=False),
    )

    with pytest.raises(module.SupervisorChildrenError):
        module.discover_supervisor_children(
            supervisor_pid=os.getpid(),
        )


def test_kernel_read_failure(monkeypatch):
    monkeypatch.setattr(
        module,
        "read_subreaper_state",
        Mock(return_value=True),
    )

    def fail(*args):
        raise PermissionError("Denied")

    monkeypatch.setattr(
        module.Path,
        "iterdir",
        fail,
    )

    with pytest.raises(module.SupervisorChildrenError):
        module.discover_supervisor_children(
            supervisor_pid=os.getpid(),
        )


def run_isolated(source):
    result = subprocess.run(
        [sys.executable, "-c", source],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )

    assert result.returncode == 0, (
        result.stdout + result.stderr
    )


def test_real_empty_supervisor():
    run_isolated("""
import os
from app.core.process_subreaper import (
    activate_supervisor_subreaper,
)
from app.core.process_supervisor_children import (
    discover_supervisor_children,
)

pid = os.getpid()
activate_supervisor_subreaper(supervisor_pid=pid)

assert discover_supervisor_children(
    supervisor_pid=pid,
) == ()
""")


def test_real_direct_child_discovery():
    run_isolated("""
import os
import subprocess
import sys

from app.core.process_subreaper import (
    activate_supervisor_subreaper,
)
from app.core.process_supervisor_children import (
    discover_supervisor_children,
)

pid = os.getpid()
activate_supervisor_subreaper(supervisor_pid=pid)

child = subprocess.Popen([
    sys.executable, "-c",
    "import time; time.sleep(5)",
])

try:
    assert discover_supervisor_children(
        supervisor_pid=pid,
    ) == (child.pid,)
finally:
    if child.poll() is None:
        child.kill()
    child.wait(timeout=5)

assert discover_supervisor_children(
    supervisor_pid=pid,
) == ()
""")


def test_real_adopted_descendant_discovery():
    run_isolated("""
import os
import subprocess
import sys

from app.core.process_subreaper import (
    activate_supervisor_subreaper,
)
from app.core.process_supervisor_children import (
    discover_supervisor_children,
)

pid = os.getpid()
activate_supervisor_subreaper(supervisor_pid=pid)

source = (
    "import os, time\\n"
    "if os.fork() == 0:\\n"
    "    os.setsid()\\n"
    "    time.sleep(2)\\n"
    "    os._exit(17)\\n"
    "os._exit(0)\\n"
)

child = subprocess.Popen([
    sys.executable, "-c", source,
])

assert child.wait(timeout=5) == 0

children = discover_supervisor_children(
    supervisor_pid=pid,
)

assert len(children) == 1
assert children[0] != child.pid

reaped_pid, status = os.waitpid(
    children[0], 0
)

assert reaped_pid == children[0]
assert os.waitstatus_to_exitcode(status) == 17

assert discover_supervisor_children(
    supervisor_pid=pid,
) == ()
""")
