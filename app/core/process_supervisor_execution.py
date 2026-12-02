"""Controlled execution inside an isolated build supervisor."""

import errno
import os
import sys
import signal
import subprocess
import time

from dataclasses import dataclass

from app.core.process_subreaper import (
    activate_supervisor_subreaper,
)
from app.core.process_supervisor import SupervisorError
from app.core.process_supervisor_control import (
    SupervisorControl,
    validate_interval,
)
from app.core.process_supervisor_termination import (
    SupervisorChildTermination,
)
from app.core.process_supervisor_children import (
    discover_supervisor_children,
)
from app.core.process_supervisor_cleanup import (
    cleanup_supervisor_children,
    terminate_owned_child,
)
from app.core.process_supervisor_completion import (
    SupervisorCompletion,
)


@dataclass(frozen=True)
class ControlledSupervisorResult:
    returncode: int
    reaped_children: tuple
    no_children_remaining: bool
    stop_reason: str | None




def _bind_update_worker_parent(command):
    """Bind the update worker to this supervisor before spawn."""
    # Nitro URL workers must use the dedicated sealed FD
    # protocol. Never bind a legacy URL argv request.
    if (
        isinstance(command, (list, tuple))
        and tuple(command[:6]) == (
            sys.executable,
            "-E",
            "-s",
            "-B",
            "-m",
            "app.services.nitro_url_worker",
        )
    ):
        raise ValueError(
            "Nitro URL worker requires dedicated FD admission."
        )

    if not isinstance(command, (list, tuple)):
        return command

    prefix = (
        sys.executable,
        "-E",
        "-s",
        "-B",
        "-m",
        "app.services.speedy_update_worker",
    )

    if tuple(command[:6]) != prefix:
        return command

    if len(command) != 10:
        raise ValueError("Invalid supervised update command")

    if command[6] != "@speedy-supervisor-parent":
        return command

    return (
        *command[:6],
        str(os.getpid()),
        *command[7:],
    )


def validate_supervisor_pass_fds(pass_fds):
    """Validate explicitly transferred child descriptors."""

    if type(pass_fds) is not tuple:
        raise SupervisorError(
            "Invalid supervisor descriptor collection."
        )

    if len(pass_fds) > 4:
        raise SupervisorError(
            "Supervisor descriptor limit exceeded."
        )

    if any(
        type(fd) is not int or fd < 3
        for fd in pass_fds
    ):
        raise SupervisorError(
            "Invalid supervisor child descriptor."
        )

    if len(set(pass_fds)) != len(pass_fds):
        raise SupervisorError(
            "Duplicate supervisor child descriptor."
        )

    for fd in pass_fds:
        try:
            os.fstat(fd)

            if os.get_inheritable(fd):
                raise SupervisorError(
                    "Unexpected inheritable child descriptor."
                )

        except OSError as exc:
            raise SupervisorError(
                "Supervisor child descriptor unavailable."
            ) from exc

    if len(pass_fds) == 4:
        import stat

        from app.core.process_supervisor_launch import (
            _validate_sealed_supervisor_archive,
            SupervisorLaunchError,
        )

        try:
            for fd in pass_fds[:3]:
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise SupervisorError(
                        "Supervisor child directory descriptor required."
                    )

            if stat.S_ISDIR(os.fstat(pass_fds[3]).st_mode):
                raise SupervisorError(
                    "Supervisor descriptor limit exceeded."
                )

            _validate_sealed_supervisor_archive(
                pass_fds[3]
            )

        except (OSError, SupervisorLaunchError) as exc:
            raise SupervisorError(
                "Invalid supervisor archive descriptor."
            ) from exc

    return pass_fds



def _prepare_supervisor_child_command(command, pass_fds):
    """Validate dedicated worker protocols before child spawn."""

    from app.core.nitro_repository_fd_policy import (
        NitroRepositoryFDPolicyError,
        REPOSITORY_MEMFD_TARGET,
        validate_repository_fd_request,
        bind_repository_fd_parent,
    )

    from app.core.nitro_url_fd_policy import (
        FD_PROTOCOL,
        NitroURLFDPolicyError,
        bind_url_fd_parent,
        validate_url_fd_request,
    )

    from app.core.nitro_url_descriptor import (
        MEMFD_NAME,
    )

    # Preserve the existing generic descriptor validation.
    validated = validate_supervisor_pass_fds(pass_fds)

    try:
        if validate_repository_fd_request(command, validated):
            return bind_repository_fd_parent(command, validated)

    except NitroRepositoryFDPolicyError:
        raise SupervisorError(
            "Invalid protected Nitro repository worker request."
        ) from None

    try:
        if validate_url_fd_request(command, validated):
            return bind_url_fd_parent(command, validated)

    except NitroURLFDPolicyError:
        raise SupervisorError(
            "Invalid protected Nitro URL worker request."
        ) from None

    # A Nitro URL memory descriptor is not a generic
    # build, archive or UPX descriptor.
    for fd in validated:
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")

        except OSError:
            raise SupervisorError(
                "Child descriptor identity unavailable."
            ) from None

        if target == REPOSITORY_MEMFD_TARGET:
            raise SupervisorError(
                "Protected repository descriptor requires dedicated worker."
            )

        if target == f"/memfd:{MEMFD_NAME} (deleted)":
            raise SupervisorError(
                "Protected URL descriptor requires dedicated worker."
            )

    return _bind_update_worker_parent(command)


def execute_controlled_build(
    command,
    *,
    supervisor_pid,
    reader,
    timeout_seconds=None,
    grace_seconds=2.0,
    cleanup_seconds=5.0,
    poll_seconds=0.05,
    clock=time.monotonic,
    sleep=time.sleep,
    pass_fds=(),
):
    """Run inside a dedicated single-threaded supervisor.

    Requires exclusive child ownership.
    Never call inside the API or launcher process.
    """

    if (
        type(supervisor_pid) is not int
        or supervisor_pid <= 0
        or supervisor_pid != os.getpid()
    ):
        raise SupervisorError(
            "Supervisor identity mismatch."
        )

    if (
        not isinstance(command, (list, tuple))
        or not command
        or any(
            not isinstance(item, str)
            or "\x00" in item
            for item in command
        )
        or not command[0]
    ):
        raise ValueError("Invalid build command.")

    pass_fds = validate_supervisor_pass_fds(
        pass_fds
    )

    if not callable(getattr(reader, "poll", None)):
        raise TypeError("Invalid control reader.")

    poll_seconds = validate_interval(poll_seconds)
    cleanup_seconds = validate_interval(cleanup_seconds)

    if not callable(sleep):
        raise TypeError("Invalid polling sleep.")

    control = SupervisorControl(
        timeout_seconds=timeout_seconds,
        grace_seconds=grace_seconds,
        cleanup_seconds=cleanup_seconds,
        clock=clock,
    )

    if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise SupervisorError(
            "Default SIGCHLD handling required."
        )

    if activate_supervisor_subreaper(
        supervisor_pid=supervisor_pid,
    ) is not True:
        raise SupervisorError(
            "Subreaper activation not confirmed."
        )

    if discover_supervisor_children(
        supervisor_pid=supervisor_pid,
    ):
        raise SupervisorError(
            "Supervisor already owns children."
        )

    try:
        os.waitid(
            os.P_ALL,
            0,
            os.WEXITED | os.WNOHANG | os.WNOWAIT,
        )
    except ChildProcessError as exc:
        if exc.errno != errno.ECHILD:
            raise SupervisorError(
                "Initial child ownership unresolved."
            ) from exc
    else:
        raise SupervisorError(
            "Supervisor is not empty."
        )

    def read_control():
        reason = reader.poll()

        if reason is not None:
            control.request_stop(reason)

        return control.snapshot()

    cleanup_deadline = None

    def cleanup_clock(*, emergency=False):
        nonlocal cleanup_deadline

        if not emergency:
            read_control()

        now = clock()
        remaining = control.remaining_cleanup_budget()
        candidate = now + remaining

        if cleanup_deadline is None:
            cleanup_deadline = candidate
        else:
            cleanup_deadline = min(
                cleanup_deadline, candidate
            )

        if now >= cleanup_deadline:
            raise SupervisorError(
                "Absolute cleanup deadline exceeded."
            )

        return now

    def collect_emergency_main_child(child):
        """Collect the main child before any wildcard wait."""

        cleanup_clock(emergency=True)

        returncode = child.poll()

        if returncode is None:
            cleanup_clock(emergency=True)

            terminate_owned_child(child.pid)

            while True:
                now = cleanup_clock(emergency=True)

                returncode = child.poll()

                if returncode is not None:
                    break

                remaining = cleanup_deadline - now

                if remaining <= 0:
                    raise SupervisorError(
                        "Main child cleanup deadline exceeded."
                    )

                sleep(min(poll_seconds, remaining))

        cleanup_clock(emergency=True)

        if (
            type(returncode) is not int
            or not -64 <= returncode <= 255
        ):
            raise SupervisorError(
                "Emergency main child exit unresolved."
            )

        return returncode

    def collect_children(*, emergency=False):
        def bounded_clock():
            return cleanup_clock(emergency=emergency)

        now = bounded_clock()
        remaining = cleanup_deadline - now

        completion = cleanup_supervisor_children(
            supervisor_pid=supervisor_pid,
            timeout_seconds=remaining,
            poll_seconds=poll_seconds,
            clock=bounded_clock,
            sleep=sleep,
        )

        bounded_clock()

        if (
            not isinstance(completion, SupervisorCompletion)
            or completion.no_children_remaining is not True
        ):
            raise SupervisorError(
                "Child completion not confirmed."
            )

        return completion

    initial = read_control()

    if initial.reason is not None:
        return ControlledSupervisorResult(
            returncode=125,
            reaped_children=(),
            no_children_remaining=True,
            stop_reason=initial.reason,
        )

    pass_fds = validate_supervisor_pass_fds(
        pass_fds
    )

    launch_options = {
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
        "shell": False,
    }

    if pass_fds:
        launch_options["pass_fds"] = pass_fds

    child = subprocess.Popen(
        _prepare_supervisor_child_command(command, pass_fds),
        **launch_options,
    )

    try:
        with SupervisorChildTermination(child) as termination:
            while True:
                state = read_control()

                if state.recovery_required:
                    raise SupervisorError(
                        "Main child deadline exceeded."
                    )

                returncode = child.poll()

                if returncode is not None:
                    break

                termination.apply(state)

                sleep(poll_seconds)

        if (
            type(returncode) is not int
            or not -64 <= returncode <= 255
        ):
            raise SupervisorError(
                "Invalid main child exit code."
            )

        completion = collect_children()

        if (
            not isinstance(completion, SupervisorCompletion)
            or completion.no_children_remaining is not True
        ):
            raise SupervisorError(
                "Child completion not confirmed."
            )

        state = read_control()

        if state.recovery_required:
            raise SupervisorError(
                "Supervisor deadline exceeded."
            )

        return ControlledSupervisorResult(
            returncode=returncode,
            reaped_children=completion.reaped_children,
            no_children_remaining=True,
            stop_reason=state.reason,
        )

    except BaseException as original:
        # Do not use Popen.__exit__ here: it may wait
        # indefinitely for an unresolved child.
        try:
            collect_emergency_main_child(child)

            collect_children(emergency=True)

        except BaseException as cleanup:
            original.add_note(
                f"Emergency cleanup failed: {cleanup}"
            )

        # Never convert an execution error into success.
        raise
