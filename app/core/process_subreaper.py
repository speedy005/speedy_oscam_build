"""Linux child subreaper support for a dedicated supervisor."""

import ctypes
import os
import platform


PR_SET_CHILD_SUBREAPER = 36
PR_GET_CHILD_SUBREAPER = 37


class SubreaperError(RuntimeError):
    """Subreaper state could not be established."""


def _load_prctl():
    if platform.system() != "Linux":
        raise SubreaperError("Linux required.")

    try:
        libc = ctypes.CDLL(None, use_errno=True)
        prctl = libc.prctl
    except (OSError, AttributeError) as exc:
        raise SubreaperError("prctl unavailable.") from exc

    prctl.argtypes = [
        ctypes.c_int,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    prctl.restype = ctypes.c_int

    return prctl


def _invoke(prctl, operation, argument):
    ctypes.set_errno(0)

    result = prctl(operation, argument, 0, 0, 0)

    if result != 0:
        error = ctypes.get_errno()
        raise SubreaperError(
            f"prctl failed: {error}: {os.strerror(error)}"
        )


def _read_state(prctl):
    value = ctypes.c_int(-1)

    _invoke(
        prctl,
        PR_GET_CHILD_SUBREAPER,
        ctypes.addressof(value),
    )

    if value.value not in (0, 1):
        raise SubreaperError(
            "Invalid kernel subreaper state."
        )

    return bool(value.value)


def read_subreaper_state():
    """Read state without changing process settings."""
    return _read_state(_load_prctl())


def activate_supervisor_subreaper(*, supervisor_pid):
    """Activate only inside a dedicated supervisor.

    The caller must establish process isolation before
    calling this function. PID matching alone does not
    prove that the process is a dedicated supervisor.
    """
    if (
        type(supervisor_pid) is not int
        or supervisor_pid <= 0
        or supervisor_pid != os.getpid()
    ):
        raise SubreaperError(
            "Supervisor process identity mismatch."
        )

    prctl = _load_prctl()

    if not _read_state(prctl):
        _invoke(
            prctl,
            PR_SET_CHILD_SUBREAPER,
            1,
        )

    if not _read_state(prctl):
        raise SubreaperError(
            "Subreaper activation not confirmed."
        )

    return True
