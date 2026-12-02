"""Own the resources of a registered, gated supervisor."""

import subprocess
from contextlib import ExitStack
from threading import RLock

from app.core.process_handle import ProcessHandle
from app.core.process_start_gate import ProcessStartGate
from app.core.process_supervisor_channel import SupervisorChannel
from app.core.process_supervisor_receiver import SupervisorReportReceiver
from app.core.process_supervisor_registration import register_supervisor
from app.core.process_supervisor_launch import (
    supervisor_command,
    supervisor_descriptors,
    validate_launch_child_descriptors,
)


class SupervisorStartError(RuntimeError):
    """Protected supervisor start transition failed."""


class ProtectedSupervisorStart:
    """Own one gated supervisor.

    The caller must hold the runtime instance lock and
    serialize process admission.

    Persistent journal evidence is never removed here.
    """

    def __init__(self):
        self._lock = RLock()
        self._resources = ExitStack()
        self._state = "new"

        self.process = None
        self.registered = None
        self.handle = None
        self.gate = None
        self.channel = None
        self.receiver = None

    @property
    def state(self):
        with self._lock:
            return self._state

    def prepare(
        self,
        root,
        reservation,
        command,
        *,
        workdir,
        inherited_fds=(),
        child_fds=(),
        process_environment=None,
        timeout_seconds=None,
        grace_seconds=2.0,
        cleanup_seconds=5.0,
    ):
        """Create and register a supervisor without releasing it."""

        with self._lock:
            if self._state != "new":
                raise SupervisorStartError(
                    "Supervisor start already attempted."
                )

            self._state = "preparing"

            try:
                environment_options = {}

                if process_environment is not None:
                    expected_environment = {
                        "PATH": "/usr/bin:/bin",
                        "LANG": "C",
                        "LC_ALL": "C",
                    }

                    if (
                        type(process_environment) is not dict
                        or any(
                            type(key) is not str
                            or type(value) is not str
                            for key, value in
                            process_environment.items()
                        )
                        or process_environment
                        != expected_environment
                    ):
                        raise SupervisorStartError(
                            "Invalid supervisor process environment."
                        )

                    environment_options["env"] = (
                        expected_environment
                    )

                self.receiver = self._resources.enter_context(
                    SupervisorReportReceiver()
                )

                self.channel = self._resources.enter_context(
                    SupervisorChannel()
                )

                self.gate = self._resources.enter_context(
                    ProcessStartGate()
                )

                child_descriptors = (
                    validate_launch_child_descriptors(
                        child_fds,
                        report_fd=self.receiver.child_fd,
                        control_fd=self.channel.child_fd,
                        command=command,
                    )
                )

                if not isinstance(
                    inherited_fds, (list, tuple)
                ):
                    raise SupervisorStartError(
                        "Invalid inherited descriptors."
                    )

                from app.core.nitro_repository_fd_policy import (
                    validate_repository_fd_request,
                    REPOSITORY_MEMFD_TARGET,
                )

                from app.core.nitro_url_fd_policy import (
                    validate_url_fd_request,
                )
                from app.core.nitro_url_descriptor import (
                    MEMFD_NAME,
                )
                import os

                dedicated_url = validate_url_fd_request(
                    command, child_descriptors
                )

                dedicated_repository = (
                    validate_repository_fd_request(
                        command, child_descriptors
                    )
                )

                if dedicated_repository and inherited_fds:
                    raise SupervisorStartError(
                        "Additional repository launch descriptors forbidden."
                    )

                if dedicated_repository and (
                    type(timeout_seconds) not in (int, float)
                    or timeout_seconds != int(command[9])
                ):
                    raise SupervisorStartError(
                        "Repository worker and supervisor timeout mismatch."
                    )

                if dedicated_url and inherited_fds:
                    raise SupervisorStartError(
                        "Additional URL launch descriptors forbidden."
                    )

                for fd in inherited_fds:
                    if (
                        type(fd) is int
                        and fd >= 3
                        and os.readlink(f"/proc/self/fd/{fd}")
                        == REPOSITORY_MEMFD_TARGET
                    ):
                        raise SupervisorStartError(
                            "Protected repository descriptor requires dedicated admission."
                        )

                    if (
                        type(fd) is int
                        and fd >= 3
                        and os.readlink(f"/proc/self/fd/{fd}")
                        == f"/memfd:{MEMFD_NAME} (deleted)"
                    ):
                        raise SupervisorStartError(
                            "Protected URL descriptor requires dedicated admission."
                        )

                combined_descriptors = (
                    *inherited_fds,
                    *child_descriptors,
                )

                descriptors = supervisor_descriptors(
                    report_fd=self.receiver.child_fd,
                    control_fd=self.channel.child_fd,
                    gate_fd=self.gate.child_fd,
                    inherited_fds=combined_descriptors,
                )

                child_options = {}

                if child_descriptors:
                    child_options["pass_fds"] = (
                        child_descriptors
                    )

                arguments = supervisor_command(
                    command,
                    report_fd=self.receiver.child_fd,
                    control_fd=self.channel.child_fd,
                    timeout_seconds=timeout_seconds,
                    grace_seconds=grace_seconds,
                    cleanup_seconds=cleanup_seconds,
                    **child_options,
                )

                self.process = subprocess.Popen(
                    self.gate.wrapped_command(arguments),
                    cwd=workdir,
                    pass_fds=descriptors,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    shell=False,
                    close_fds=True,
                    start_new_session=True,
                    **environment_options,
                )

                # Popen owns stdout separately from the other
                # supervisor resources. Close it deterministically.
                if self.process.stdout is not None:
                    self._resources.callback(
                        self.process.stdout.close
                    )

                self.gate.child_started()
                self.channel.child_started()

                self.registered = register_supervisor(
                    root,
                    reservation,
                    self.process,
                )

                self.handle = self._resources.enter_context(
                    ProcessHandle(
                        self.registered.identity
                    )
                )

                self.receiver.bind_process(self.process)

                self._state = "registered"

                return self

            except BaseException as exc:
                self._state = "failed"

                try:
                    self._resources.close()
                except BaseException as cleanup_error:
                    exc.add_note(
                        f"Start resource cleanup failed: "
                        f"{cleanup_error}"
                    )

                # The caller retains ownership of self.process
                # and must confirm its termination separately.
                raise

    def release(self):
        """Release only a fully registered supervisor."""

        with self._lock:
            if (
                self._state != "registered"
                or self.registered is None
                or self.handle is None
                or self.handle.closed
                or self.process is None
                or self.process.returncode is not None
            ):
                raise SupervisorStartError(
                    "Supervisor is not ready for release."
                )

            try:
                self.gate.release()
            except BaseException:
                self._state = "failed"
                raise

            self._state = "released"

    def request_stop(self, reason="cancelled"):
        """Request cooperative supervisor termination."""

        if reason not in ("cancelled", "shutdown"):
            raise ValueError("Invalid supervisor stop reason.")

        with self._lock:
            if self._state == "registered":
                self.abort()
                return True

            if self._state != "released":
                raise SupervisorStartError(
                    "Supervisor is not running."
                )

            return self.channel.request_stop(reason)

    def abort(self):
        """Abort a registered but unreleased supervisor."""

        with self._lock:
            if self._state == "aborted":
                return

            if self._state != "registered":
                raise SupervisorStartError(
                    "Supervisor cannot be aborted."
                )

            try:
                self.gate.close()
            except BaseException:
                self._state = "failed"
                raise

            self._state = "aborted"

    def receive_report(self):
        """Receive the validated terminal supervisor report."""

        with self._lock:
            if self._state != "released":
                raise SupervisorStartError(
                    "Released supervisor required."
                )

            if self.process.returncode is None:
                raise SupervisorStartError(
                    "Supervisor termination not confirmed."
                )

            try:
                report = self.receiver.receive()
            except BaseException:
                self._state = "failed"
                raise

            self._state = "completed"

            return report

    def close(self):
        """Close descriptors without signalling a process group."""

        with self._lock:
            if self._state == "closed":
                return

            try:
                self._resources.close()
            except BaseException:
                self._state = "failed"
                raise

            self._state = "closed"
