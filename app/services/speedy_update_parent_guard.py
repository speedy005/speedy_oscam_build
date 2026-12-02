"""Linux parent-death protection for the metadata worker."""

import ctypes
import os
import signal
import sys


PR_SET_PDEATHSIG = 1
PR_GET_PDEATHSIG = 2


def arm_parent_guard(expected_parent):
    """Fail closed unless parent-death protection is armed."""

    if (
        type(expected_parent) is not int
        or expected_parent <= 1
    ):
        raise ValueError("Invalid expected parent")

    if sys.platform != "linux":
        raise RuntimeError(
            "Linux parent protection required"
        )

    if os.getppid() != expected_parent:
        raise RuntimeError(
            "Update worker parent already lost"
        )

    libc = ctypes.CDLL(None, use_errno=True)

    prctl = libc.prctl
    prctl.restype = ctypes.c_int
    prctl.argtypes = (
        ctypes.c_int,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
    )

    if prctl(
        PR_SET_PDEATHSIG,
        int(signal.SIGKILL),
        0,
        0,
        0,
    ) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))

    configured = ctypes.c_int()

    if prctl(
        PR_GET_PDEATHSIG,
        ctypes.addressof(configured),
        0,
        0,
        0,
    ) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))

    if configured.value != signal.SIGKILL:
        raise RuntimeError(
            "Parent protection not confirmed"
        )

    # Close the race between the first parent check
    # and activation of the kernel death signal.
    if os.getppid() != expected_parent:
        raise RuntimeError(
            "Update worker parent lost during setup"
        )
