"""Internal guarded repository worker entry point.

Production callers must provide persistent supervisor ownership.
This module is not a public command execution interface.
"""

import os
import sys
import time

from app.services.source_manager.nitro_repository_cli_arguments import (
    parse_repository_cli_arguments,
)

from app.services.speedy_update_parent_guard import (
    arm_parent_guard,
)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]

    try:
        args = parse_repository_cli_arguments(argv)
    except ValueError:
        return 64

    # No command payload may be read before the
    # kernel parent-death guard is armed.
    try:
        arm_parent_guard(args.parent_pid)
    except Exception:
        return 65

    from app.services.source_manager.nitro_repository_command_fd import (
        read_repository_command_fd,
        RepositoryCommandTransportError,
    )

    fd = args.command_fd

    try:
        os.set_inheritable(fd, False)
        command = read_repository_command_fd(fd)

    except (OSError, RepositoryCommandTransportError):
        return 64

    finally:
        try:
            os.close(fd)
        except OSError:
            pass

    from pathlib import Path

    from app.services.source_manager.nitro_repository_worker import (
        execute_repository_worker,
        RepositoryWorkerCleanupError,
    )

    from app.services.source_manager.nitro_repository_capture import (
        RepositoryCaptureError,
    )

    from app.services.source_manager.nitro_repository_output import (
        RepositoryOutputError,
        MAX_WIRE_BYTES,
    )

    from app.core.process_subreaper import (
        activate_supervisor_subreaper,
    )
    from app.core.process_supervisor_children import (
        discover_supervisor_children,
    )
    from app.core.process_supervisor_completion import (
        await_supervisor_children,
    )

    # This dedicated CLI owns repository descendants.
    # The outer supervisor remains responsible for
    # emergency cleanup if this worker exits early.
    try:
        if activate_supervisor_subreaper(
            supervisor_pid=os.getpid(),
        ) is not True:
            return 70

        if discover_supervisor_children(
            supervisor_pid=os.getpid(),
        ):
            return 70

    except Exception:
        return 70

    deadline = time.monotonic() + args.timeout_seconds

    try:
        payload = execute_repository_worker(
            command,
            workdir=Path.cwd(),
            timeout_seconds=args.timeout_seconds,
        )

    except RepositoryWorkerCleanupError:
        return 70

    except (
        RepositoryCaptureError,
        RepositoryOutputError,
        OSError,
        ValueError,
    ):
        return 66

    if (
        type(payload) is not bytes
        or not payload
        or len(payload) > MAX_WIRE_BYTES
    ):
        return 66

    # Never publish a frame before kernel-confirmed
    # descendant completion. Do not signal children here.
    try:
        remaining = deadline - time.monotonic()

        if remaining <= 0:
            return 70

        completion = await_supervisor_children(
            supervisor_pid=os.getpid(),
            timeout_seconds=min(5.0, remaining),
        )

        if completion.no_children_remaining is not True:
            return 70

        if any(
            code != 0
            for _, code in completion.reaped_children
        ):
            return 70

        if time.monotonic() >= deadline:
            return 70

    except Exception:
        return 70

    # A repository exit code is result data, not the
    # worker CLI exit code. Emit exactly one result frame.
    try:
        written = sys.stdout.buffer.write(payload)

        if written != len(payload):
            return 74

        sys.stdout.buffer.flush()

    except OSError:
        return 74

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
