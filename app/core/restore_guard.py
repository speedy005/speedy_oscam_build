"""Fail-closed startup guard for interrupted restoration."""

import os
import stat


RESTORE_JOURNAL = ".speedy-restore-journal.json"


class RestoreRecoveryRequired(RuntimeError):
    """Restoration requires recovery before startup."""


def require_restore_clear(directory_fd):
    """Reject every existing restore journal, including invalid ones."""

    require_release_clear(directory_fd)

    try:
        os.stat(
            RESTORE_JOURNAL,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )

    except FileNotFoundError:
        return

    except OSError as exc:
        raise RestoreRecoveryRequired(
            "Restore journal unavailable."
        ) from exc

    raise RestoreRecoveryRequired(
        "Interrupted restoration requires recovery."
    )



RESTORE_RELEASE_PENDING = ".speedy-restore-release-pending"


def require_release_clear(directory_fd):
    """Reject every pending release marker."""

    try:
        os.stat(
            RESTORE_RELEASE_PENDING,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )

    except FileNotFoundError:
        return

    except OSError as exc:
        raise RestoreRecoveryRequired(
            "Restore release state unavailable."
        ) from exc

    raise RestoreRecoveryRequired(
        "Interrupted restore release requires recovery."
    )
