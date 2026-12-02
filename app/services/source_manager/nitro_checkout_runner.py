"""Bridge checkout subprocess calls to persistent supervision."""

from pathlib import Path
import subprocess

from .checkout import SourceCheckoutError
from .nitro_repository_persistent import (
    run_persistent_repository,
)
from .nitro_repository_output import (
    decode_repository_result,
)
from .nitro_repository_cli_arguments import (
    MAX_REPOSITORY_TIMEOUT_SECONDS,
)


def create_persistent_checkout_runner(
    *,
    process_root,
    workdir,
    admission_lock,
    abort_requested=None,
):
    """Create a restricted internal checkout command runner."""

    process_root = Path(process_root)
    workdir = Path(workdir)

    if not process_root.is_absolute():
        raise ValueError("Absolute process root required")

    if not workdir.is_absolute() or not workdir.is_dir():
        raise ValueError("Invalid checkout working directory")

    if (
        abort_requested is not None
        and not callable(abort_requested)
    ):
        raise TypeError("Invalid checkout cancellation callback")

    def cancelled():
        return (
            abort_requested is not None
            and bool(abort_requested())
        )

    def run(command, **kwargs):
        required = {
            "stdin",
            "capture_output",
            "text",
            "timeout",
            "check",
        }

        if (
            not required.issubset(kwargs)
            or set(kwargs) - required - {"cwd"}
        ):
            raise SourceCheckoutError(
                "Unsupported checkout process options."
            )

        if (
            type(kwargs["stdin"]) is not int
            or kwargs["stdin"] != subprocess.DEVNULL
            or kwargs["capture_output"] is not True
            or kwargs["text"] is not True
            or kwargs["check"] is not False
        ):
            raise SourceCheckoutError(
                "Invalid checkout process options."
            )

        timeout = kwargs["timeout"]

        if (
            type(timeout) is not int
            or not 1 <= timeout
            <= MAX_REPOSITORY_TIMEOUT_SECONDS
        ):
            raise SourceCheckoutError(
                "Unsupported checkout process timeout."
            )

        if (
            type(command) not in (list, tuple)
            or not command
            or any(
                type(item) is not str
                or "\x00" in item
                for item in command
            )
            or command[0] not in (
                "git", "svn",
                "/usr/bin/git", "/usr/bin/svn",
            )
        ):
            raise SourceCheckoutError(
                "Invalid checkout command."
            )

        command = tuple(command)

        # The checkout API uses conventional executable names.
        # The persistent worker accepts trusted absolute paths.
        executable = {
            "git": "/usr/bin/git",
            "svn": "/usr/bin/svn",
            "/usr/bin/git": "/usr/bin/git",
            "/usr/bin/svn": "/usr/bin/svn",
        }[command[0]]

        supervised_command = (
            executable,
            *command[1:],
        )

        cwd = Path(kwargs.get("cwd", workdir))

        if not cwd.is_absolute() or not cwd.is_dir():
            raise SourceCheckoutError(
                "Invalid checkout command directory."
            )

        # Keep the Python worker in the trusted application
        # directory. Git receives its repository directory
        # through its native global -C option instead.
        if "cwd" in kwargs and cwd != workdir:
            if executable != "/usr/bin/git":
                raise SourceCheckoutError(
                    "Unsupported repository command directory."
                )

            supervised_command = (
                executable,
                "-C",
                str(cwd),
                *command[1:],
            )

        if cancelled():
            raise SourceCheckoutError(
                "Checkout cancelled."
            )

        result = run_persistent_repository(
            supervised_command,
            process_root=process_root,
            workdir=workdir,
            admission_lock=admission_lock,
            timeout_seconds=timeout,
            abort_requested=abort_requested,
        )

        if (
            result.cancelled is not False
            or cancelled()
        ):
            raise SourceCheckoutError(
                "Checkout cancelled."
            )

        if result.output_exceeded is not False:
            raise SourceCheckoutError(
                "Checkout process output limit exceeded."
            )

        if (
            result.successful is not True
            or not result.phase_id
            or not result.payload
        ):
            raise SourceCheckoutError(
                "Supervised checkout process failed."
            )

        completed = decode_repository_result(
            result.payload,
            command,
        )

        if cancelled():
            raise SourceCheckoutError(
                "Checkout cancelled."
            )

        return completed

    return run
