"""Persistent coordination of simulated update checks."""

from contextlib import contextmanager
from dataclasses import replace
import fcntl
import os
import stat

from updater.check_controller import (
    UpdateCheckController,
    UpdateCheckError,
    UpdateCheckResult,
    _validate_timestamp,
)

from updater.check_storage import (
    UpdateCheckState,
    read_check_state,
    write_check_state,
    validate_check_state,
    _validate_control,
)


CHECK_LOCK_NAME = ".update-check.lock"


class UpdateCheckBusy(RuntimeError):
    """Another persistent check is running."""


class PersistentCheckError(RuntimeError):
    """Unsafe persistent check coordination."""


@contextmanager
def persistent_check_lock(control):
    _validate_control(control)

    directory = os.open(
        control,
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
    )

    descriptor = None

    try:
        root_info = os.fstat(directory)

        if (
            root_info.st_uid != os.geteuid()
            or stat.S_IMODE(root_info.st_mode) != 0o700
        ):
            raise PersistentCheckError(
                "Unsafe check control directory."
            )

        descriptor = os.open(
            CHECK_LOCK_NAME,
            os.O_RDWR
            | os.O_CREAT
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory,
        )

        info = os.fstat(descriptor)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise PersistentCheckError(
                "Unsafe persistent check lock."
            )

        try:
            fcntl.flock(
                descriptor,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

        except BlockingIOError as exc:
            raise UpdateCheckBusy(
                "Update check already running."
            ) from exc

        def verify_identity():
            current = os.stat(
                CHECK_LOCK_NAME,
                dir_fd=directory,
                follow_symlinks=False,
            )

            opened = os.fstat(descriptor)
            root = control.lstat()

            if (
                (current.st_dev, current.st_ino)
                != (info.st_dev, info.st_ino)
                or opened.st_nlink != 1
                or opened.st_uid != os.geteuid()
                or stat.S_IMODE(opened.st_mode) != 0o600
                or (root.st_dev, root.st_ino)
                != (root_info.st_dev, root_info.st_ino)
                or root.st_uid != os.geteuid()
                or stat.S_IMODE(root.st_mode) != 0o700
            ):
                raise PersistentCheckError(
                    "Persistent check identity changed."
                )

        verify_identity()

        yield verify_identity

        verify_identity()

    finally:
        if descriptor is not None:
            os.close(descriptor)

        os.close(directory)


def run_persistent_check(
    control,
    installed,
    *,
    trigger,
    now,
    simulated_provider=None,
    simulate=False,
    authenticated=False,
):
    """Restore, execute and persist an update check."""

    if (
        type(simulate) is not bool
        or type(authenticated) is not bool
    ):
        raise UpdateCheckError(
            "Invalid update check mode."
        )

    if authenticated:
        if simulate or simulated_provider is not None:
            raise UpdateCheckError(
                "Conflicting update check modes."
            )
    elif simulate is not True:
        raise UpdateCheckError(
            "Production update checking unavailable."
        )

    if trigger not in ("startup", "manual"):
        raise UpdateCheckError(
            "Invalid update check trigger."
        )

    _validate_timestamp(now)

    try:
        with persistent_check_lock(control) as verify:
            previous = read_check_state(control)

            state = (
                previous
                if previous is not None
                else UpdateCheckState()
            )

            validate_check_state(state)

            controller = UpdateCheckController(
                state.settings,
                last_attempt=state.last_attempt,
                last_success=state.last_success,
            )

            if authenticated:
                result = controller.check_authenticated(
                    installed,
                    trigger=trigger,
                    now=now,
                )
            else:
                result = controller.check(
                    installed,
                    trigger=trigger,
                    now=now,
                    simulated_provider=simulated_provider,
                    simulate=True,
                )

            updated = replace(
                state,
                last_attempt=controller.last_attempt,
                last_success=controller.last_success,
            )

            verify()

            if updated != state:
                write_check_state(
                    control,
                    updated,
                    expected_previous=previous,
                )

            verify()

            return result

    except UpdateCheckBusy:
        return UpdateCheckResult(
            trigger=trigger,
            status="check_in_progress",
            simulated=not authenticated,
        )
