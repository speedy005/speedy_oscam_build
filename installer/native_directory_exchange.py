"""Native Linux directory exchange for the installer and workspace manager."""

import ctypes
import os


RENAME_EXCHANGE = 2


class DirectoryExchangeError(RuntimeError):
    """An atomic exchange could not be completed."""


def rename_exchange(
    first_fd: int,
    first_name: bytes,
    second_fd: int,
    second_name: bytes,
) -> None:
    """Call Linux renameat2 without a non-atomic fallback."""
    _rename(first_fd, first_name, second_fd, second_name, RENAME_EXCHANGE)


def rename_noreplace(first_fd, first_name, second_fd, second_name):
    """Move to a vacant name without overwriting an unexpected destination."""
    _rename(first_fd, first_name, second_fd, second_name, 1)


def _rename(first_fd, first_name, second_fd, second_name, flags):
    libc = ctypes.CDLL(
        None, use_errno=True
    )

    try:
        renameat2 = libc.renameat2

    except AttributeError as exc:
        raise DirectoryExchangeError(
            "Atomic directory exchange unavailable."
        ) from exc

    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]

    renameat2.restype = ctypes.c_int

    ctypes.set_errno(0)

    result = renameat2(
        first_fd,
        first_name,
        second_fd,
        second_name,
        flags,
    )

    if result != 0:
        error = ctypes.get_errno()

        raise DirectoryExchangeError(
            f"Atomic directory exchange failed: "
            f"{os.strerror(error)}"
        )

