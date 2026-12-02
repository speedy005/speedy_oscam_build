"""Offline regression of kernel PIDFD evidence validation."""

import io
import os
import select
from pathlib import Path
from types import SimpleNamespace

import pytest

from installer import process_supervisor_guard as guard


VALID_INFO = (
    "pos: 0\n"
    "flags: 02000002\n"
    "mnt_id: 4\n"
    "ino: 903385\n"
    "Pid: 123456\n"
    "NSpid: 123456\n"
)


@pytest.fixture
def kernel(monkeypatch):
    state = SimpleNamespace(
        link="anon_inode:[pidfd]",
        inheritable=False,
        contents=[VALID_INFO, VALID_INFO],
        events=[],
        reads=0,
        links=0,
        inheritance_checks=0,
        polls=0,
        registrations=[],
    )

    original_readlink = os.readlink
    original_inheritable = os.get_inheritable
    original_open = Path.open

    def readlink(path, *args, **kwargs):
        if str(path) != "/proc/self/fd/42":
            return original_readlink(
                path, *args, **kwargs
            )

        state.links += 1

        if isinstance(state.link, Exception):
            raise state.link

        return state.link

    def inheritable(fd):
        if fd != 42:
            return original_inheritable(fd)

        state.inheritance_checks += 1

        if isinstance(state.inheritable, Exception):
            raise state.inheritable

        return state.inheritable

    def open_info(path, *args, **kwargs):
        if str(path) != "/proc/self/fdinfo/42":
            return original_open(
                path, *args, **kwargs
            )

        index = state.reads
        state.reads += 1

        content = state.contents[index]

        if isinstance(content, Exception):
            raise content

        return io.StringIO(content)

    class Poll:
        def register(self, fd, mask):
            assert fd == 42

            assert mask == (
                select.POLLIN
                | select.POLLHUP
                | select.POLLERR
                | select.POLLNVAL
            )

            state.registrations.append((fd, mask))

        def poll(self, timeout):
            assert timeout == 0

            state.polls += 1

            if isinstance(state.events, Exception):
                raise state.events

            return state.events

    monkeypatch.setattr(os, "readlink", readlink)

    monkeypatch.setattr(
        os, "get_inheritable", inheritable
    )

    monkeypatch.setattr(Path, "open", open_info)
    monkeypatch.setattr(select, "poll", Poll)

    return state


def test_valid_pidfd(kernel):
    assert guard.verify_installer_pidfd_identity(
        42, 123456
    ) == (123456, (123456,))

    assert kernel.links == 2
    assert kernel.reads == 2
    assert kernel.inheritance_checks == 2
    assert kernel.polls == 2
    assert len(kernel.registrations) == 2


def test_nested_namespace(kernel):
    content = VALID_INFO.replace(
        "NSpid: 123456",
        "NSpid: 123456 2",
    )

    kernel.contents = [content, content]

    assert guard.verify_installer_pidfd_identity(
        42, 123456
    ) == (123456, (123456, 2))


@pytest.mark.parametrize(
    "descriptor",
    [-1, 0, 1, 2, True, False, "42", None, 42.0],
)
def test_invalid_descriptor(kernel, descriptor):
    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="Invalid PIDFD descriptor",
    ):
        guard.verify_installer_pidfd_identity(
            descriptor, 123456
        )

    assert kernel.links == 0
    assert kernel.reads == 0


@pytest.mark.parametrize(
    "pid",
    [-1, 0, True, False, "123456", None, 123456.0],
)
def test_invalid_expected_pid(kernel, pid):
    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="Invalid expected PIDFD process",
    ):
        guard.verify_installer_pidfd_identity(
            42, pid
        )

    assert kernel.links == 0
    assert kernel.reads == 0


@pytest.mark.parametrize(
    "link",
    [
        "/tmp/ordinary-file",
        "pipe:[123456]",
        "socket:[123456]",
        "anon_inode:[eventfd]",
    ],
)
def test_wrong_descriptor_type(kernel, link):
    kernel.link = link

    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="Descriptor is not a PIDFD",
    ):
        guard.verify_installer_pidfd_identity(
            42, 123456
        )

    assert kernel.reads == 0


def test_inheritable_pidfd(kernel):
    kernel.inheritable = True

    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="Inheritable PIDFD refused",
    ):
        guard.verify_installer_pidfd_identity(
            42, 123456
        )

    assert kernel.reads == 0


@pytest.mark.parametrize(
    "content",
    [
        "",
        "Pid: 123456\n",
        "NSpid: 123456\n",
        "Pid: 123456\nNSpid: 123456\nPid: 123456\n",
        "Pid: 123456\nNSpid: 123456\nNSpid: 123456\n",
        "Pid 123456\nNSpid: 123456\n",
        "Pid: invalid\nNSpid: 123456\n",
        "Pid: 123456\nNSpid: invalid\n",
        "Pid: 123456\nNSpid:\n",
        "Pid: 123457\nNSpid: 123456\n",
        "Pid: 123456\nNSpid: 123457\n",
        "Pid: -1\nNSpid: -1\n",
        "Pid: 0\nNSpid: 0\n",
        "Pid: 123456\nNSpid: 123456 0\n",
        "Pid: 123456\nNSpid: 123456 -1\n",
        "x" * 16385,
    ],
)
@pytest.mark.parametrize("observation", [0, 1])
def test_invalid_kernel_information(
    kernel, content, observation
):
    kernel.contents[observation] = content

    with pytest.raises(
        guard.InstallerSupervisorGuardError
    ):
        guard.verify_installer_pidfd_identity(
            42, 123456
        )

    assert kernel.reads == observation + 1


@pytest.mark.parametrize(
    "event",
    [
        select.POLLIN,
        select.POLLHUP,
        select.POLLERR,
        select.POLLNVAL,
    ],
)
def test_process_unavailable(kernel, event):
    kernel.events = [(42, event)]

    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="PIDFD process unavailable",
    ):
        guard.verify_installer_pidfd_identity(
            42, 123456
        )

    assert kernel.polls == 1


def test_namespace_identity_changed(kernel):
    kernel.contents[1] = VALID_INFO.replace(
        "NSpid: 123456",
        "NSpid: 123456 2",
    )

    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="Kernel PIDFD identity changed",
    ):
        guard.verify_installer_pidfd_identity(
            42, 123456
        )

    assert kernel.reads == 2
    assert kernel.polls == 2


@pytest.mark.parametrize(
    "stage",
    [
        "readlink",
        "inheritance",
        "first_read",
        "second_read",
        "poll",
    ],
)
def test_kernel_read_failure(kernel, stage):
    error = OSError("Simulated kernel read failure")

    if stage == "readlink":
        kernel.link = error

    elif stage == "inheritance":
        kernel.inheritable = error

    elif stage == "first_read":
        kernel.contents[0] = error

    elif stage == "second_read":
        kernel.contents[1] = error

    elif stage == "poll":
        kernel.events = error

    with pytest.raises(
        guard.InstallerSupervisorGuardError,
        match="Kernel PIDFD verification failed",
    ) as caught:
        guard.verify_installer_pidfd_identity(
            42, 123456
        )

    assert caught.value.__cause__ is error
