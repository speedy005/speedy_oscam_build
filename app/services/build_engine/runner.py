"""Process execution backend for OSCam builds.

This module does not execute original S3 shell scripts.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from contextlib import contextmanager

from app.core.process_completion import (
    finish_owned_child,
)
from app.core.process_completion_record import (
    persist_completion,
)
from app.core.process_output import (
    collect_process_output,
    ProcessOutputError,
)
from app.core.process_exit_evidence import (
    observe_child_exit,
    confirm_reaped_child,
    reap_observed_child,
)
from app.core.process_start_gate import ProcessStartGate
from app.core.process_handle import ProcessHandle, ProcessHandleError
from app.core.process_identity import ProcessIdentity
from app.core.process_reservation import reserve_process_start
from app.core.process_release import release_completed_process
from app.core.process_recovery import inspect_process_recovery
from app.core.process_session_guard import (
    require_session_process_clear,
    ProcessSessionError,
)
from app.core.process_registration import register_started_process
from collections.abc import Sequence

from app.services.build_engine.monitor import BuildLogMonitor


class BuildRunner:
    """Run an explicitly supplied command and record its output."""

    def __init__(
        self, monitor: BuildLogMonitor, *,
        process_root=None, supervised=False
    ):
        if type(supervised) is not bool:
            raise TypeError("Invalid supervisor mode.")

        if supervised and process_root is None:
            raise ValueError(
                "Supervisor mode requires a protected runtime."
            )

        self._supervised = supervised
        self._process_root = process_root
        self.monitor = monitor
        self._lock = threading.RLock()
        self._processes: dict[str, subprocess.Popen] = {}
        self._handles: dict[str, ProcessHandle] = {}
        self._cancelled: set[str] = set()
        self._starting: set[str] = set()
        self._shutting_down = False
        self._signal_failures: dict[str, str] = {}
        self._unresolved_children = {}
        self._termination_deadlines = {}
        self._confirmed_child_exits = {}
        self._supervisors = {}
        self._session_release_ready = set()
        self._upx_verifications = set()

    def _register_supervisor_owner(self, build_id, owner):
        """Register a supervisor without legacy signal routing."""

        from app.core.process_supervisor_start import (
            ProtectedSupervisorStart,
        )

        with self._lock:
            if self._process_root is None:
                raise ProcessHandleError(
                    "Protected runtime required."
                )

            if not isinstance(owner, ProtectedSupervisorStart):
                raise TypeError("Invalid supervisor owner.")

            if self._shutting_down or self._signal_failures:
                raise ProcessHandleError(
                    "Supervisor admission closed."
                )

            if (
                build_id not in self._starting
                or build_id in self._supervisors
                or build_id in self._processes
                or build_id in self._handles
            ):
                raise ProcessHandleError(
                    "Invalid supervisor admission state."
                )

            if owner.state != "registered":
                raise ProcessHandleError(
                    "Registered supervisor required."
                )

            if any(
                existing is owner
                for existing in self._supervisors.values()
            ):
                raise ProcessHandleError(
                    "Supervisor already owned."
                )

            self._supervisors[build_id] = owner

    def _remove_supervisor_owner(self, build_id, owner):
        """Remove only the exact completed supervisor owner."""

        with self._lock:
            if self._supervisors.get(build_id) is not owner:
                raise ProcessHandleError(
                    "Supervisor ownership mismatch."
                )

            if owner.state != "completed":
                raise ProcessHandleError(
                    "Supervisor completion required."
                )

            del self._supervisors[build_id]

    def _request_supervisor_stop(self, build_id, reason):
        """Use the supervisor control channel exclusively."""

        if reason not in ("cancelled", "shutdown"):
            raise ValueError("Invalid supervisor stop reason.")

        with self._lock:
            owner = self._supervisors.get(build_id)

            if owner is None:
                return False

            try:
                if owner.state in ("completed", "aborted"):
                    return False

                if build_id in self._cancelled:
                    return True

                owner.request_stop(reason)

                self._cancelled.add(build_id)

                return True

            except BaseException as exc:
                self._remember_signal_failure(build_id, exc)
                raise

    def _reserve_session_process(self, build_id):
        """Serialize protected journal inspection and reservation."""
        with self._lock:
            if self._process_root is None:
                raise ProcessSessionError(
                    "Protected process root required."
                )

            if self._shutting_down:
                raise ProcessSessionError(
                    "Build runner is shutting down."
                )

            if self._signal_failures:
                raise ProcessSessionError(
                    "Unresolved process supervision failures."
                )

            if self._unresolved_children:
                raise ProcessSessionError(
                    "Unresolved child processes."
                )

            if (
                self._processes
                or self._handles
                or self._supervisors
            ):
                raise ProcessSessionError(
                    "Another protected process is active."
                )

            if self._starting != {build_id}:
                raise ProcessSessionError(
                    "Exclusive build reservation required."
                )

            require_session_process_clear(
                self._process_root
            )

            return reserve_process_start(
                self._process_root, build_id
            )

    def _release_session_process(self, build_id):
        """Archive one completed child while admission is locked.

        The caller must own the managed runtime instance lock.
        This does not establish descendant termination.
        """
        with self._lock:
            if self._process_root is None:
                raise ProcessSessionError(
                    "Protected process root required."
                )

            if (
                self._shutting_down
                or self._starting
                or self._processes
                or self._handles
                or self._supervisors
                or self._cancelled
                or self._signal_failures
                or self._unresolved_children
                or self._termination_deadlines
                or self._confirmed_child_exits
            ):
                raise ProcessSessionError(
                    "Runner is not ready for session release."
                )

            try:
                report = inspect_process_recovery(
                    self._process_root
                )

                if (
                    report.status != "children_reaped"
                    or report.invalid_names
                    or report.recovery_allowed is not False
                    or len(report.entries) != 1
                ):
                    raise ProcessSessionError(
                        "Exclusive completed evidence required."
                    )

                entry = report.entries[0]

                if (
                    entry.build_id != build_id
                    or entry.status != "child_reaped"
                    or entry.descendants_verified is not False
                ):
                    raise ProcessSessionError(
                        "Process completion evidence mismatch."
                    )

                name = release_completed_process(
                    self._process_root, build_id
                )

                require_session_process_clear(
                    self._process_root
                )

                return name

            except BaseException as exc:
                self._remember_signal_failure(
                    build_id, exc
                )
                raise

    def release_completed_task(self, build_id):
        """Release a completed task before admitting another build."""
        with self._lock:
            if not self._supervised:
                return None

            if self._shutting_down:
                return None

            if self._signal_failures or self._unresolved_children:
                raise ProcessSessionError(
                    "Unresolved process supervision failures."
                )

            if build_id not in self._session_release_ready:
                require_session_process_clear(
                    self._process_root
                )
                return None

            return self.release_finished_session(build_id)

    def release_finished_session(self, build_id):
        """Release evidence confirmed by this runtime only."""
        with self._lock:
            if not self._supervised:
                raise ProcessSessionError(
                    "Supervised runtime required."
                )

            if build_id not in self._session_release_ready:
                raise ProcessSessionError(
                    "Session completion proof unavailable."
                )

            name = self._release_session_process(build_id)
            self._session_release_ready.remove(build_id)
            return name

    def _persist_child_outcome(
        self, reservation, registration, process,
        *, unresolved,
    ):
        with self._lock:
            confirmed = self._confirmed_child_exits.pop(
                reservation.build_id, None
            )

        if (
            unresolved
            or confirmed is None
            or confirmed[0] is not process
            or registration is None
            or process is None
            or type(process.returncode) is not int
            or confirmed[1].pid != registration.pid
            or confirmed[1].returncode != process.returncode
        ):
            status = "unresolved"
            returncode = None
            self._remember_signal_failure(
                reservation.build_id,
                ProcessHandleError(
                    "Protected process completion unresolved."
                ),
            )
        else:
            status = "child_reaped"
            returncode = process.returncode

        try:
            return persist_completion(
                self._process_root,
                reservation,
                registration,
                status=status,
                returncode=returncode,
            )
        except BaseException as exc:
            self._remember_signal_failure(
                reservation.build_id, exc
            )
            raise

    @contextmanager
    def _bounded_process_context(
        self, build_id, command, options,
        reservation, registration_state,
    ):
        """Own a protected child and persist diagnostic evidence."""
        process = None
        original_error = None

        try:
            process = subprocess.Popen(command, **options)
            yield process

        except BaseException as exc:
            original_error = exc
            raise

        finally:
            cleanup_error = None

            if process is not None:
                try:
                    finish_owned_child(
                        process,
                        lambda: self._protected_leader_exited(
                            process
                        ),
                    )
                except BaseException as exc:
                    cleanup_error = exc
                    with self._lock:
                        self._unresolved_children[build_id] = process
                        self._remember_signal_failure(
                            build_id, exc
                        )

            try:
                self._persist_child_outcome(
                    reservation,
                    registration_state[0],
                    process,
                    unresolved=(
                        original_error is not None
                        or cleanup_error is not None
                        or self._protected_supervision_failed(
                            build_id
                        )
                    ),
                )
            except BaseException as exc:
                if cleanup_error is None:
                    cleanup_error = exc
                else:
                    cleanup_error.add_note(
                        f"Completion persistence failed: {exc}"
                    )

            if cleanup_error is not None:
                if original_error is not None:
                    original_error.add_note(
                        f"Process cleanup failed: {cleanup_error}"
                    )
                else:
                    raise cleanup_error

    @contextmanager
    def _open_build_process(
        self, build_id, command, workdir, inherited_fds
    ):
        """Create a gated process when protected mode is enabled."""

        options = dict(
            cwd=workdir,
            pass_fds=inherited_fds,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            shell=False,
            start_new_session=True,
        )

        if self._process_root is None:
            with subprocess.Popen(
                list(command), **options
            ) as process:
                yield process, None
            return

        try:
            reservation = reserve_process_start(
                self._process_root, build_id
            )
        except BaseException as exc:
            self._remember_signal_failure(build_id, exc)
            raise

        with ProcessStartGate() as gate:
            wrapped = gate.wrapped_command(list(command))

            options["pass_fds"] = (
                *inherited_fds, gate.child_fd
            )

            registration_state = [None]

            with self._bounded_process_context(
                build_id, wrapped, options,
                reservation, registration_state,
            ) as process:
                try:
                    gate.child_started()

                    registration = register_started_process(
                        self._process_root,
                        reservation,
                        process.pid,
                    )

                    registration_state[0] = registration

                    identity = ProcessIdentity(
                        pid=registration.pid,
                        parent_pid=reservation.owner_pid,
                        process_group=registration.process_group,
                        session_id=registration.session_id,
                        start_ticks=registration.start_ticks,
                        state="S",
                        boot_id=registration.boot_id,
                        pid_namespace=registration.pid_namespace,
                    )

                    with ProcessHandle(identity) as handle:
                        handle.probe_group()
                        with self._lock:
                            self._handles[build_id] = handle

                        try:
                            yield process, gate
                        finally:
                            with self._lock:
                                self._handles.pop(build_id, None)
                finally:
                    # Close before Popen waits for the child.
                    gate.close()

    def process_signal_failures(self):
        """Return a snapshot of unresolved signal failures."""
        with self._lock:
            return dict(self._signal_failures)

    def _remember_signal_failure(self, build_id, exc):
        with self._lock:
            self._signal_failures.setdefault(
                build_id,
                f"{type(exc).__name__}: {exc}",
            )

    def _signal_build_process(
        self, build_id, process, signum
    ):
        """Signal a tracked process without protected PID fallback."""

        with self._lock:
            if build_id in self._supervisors:
                raise ProcessHandleError(
                    "Legacy signalling forbidden for supervisor."
                )

            if self._processes.get(build_id) is not process:
                return False

            if self._process_root is not None:
                handle = self._handles.get(build_id)

                try:
                    if handle is None:
                        raise ProcessHandleError(
                            "Protected process handle unavailable."
                        )

                    if signum == signal.SIGKILL:
                        self._arm_termination_deadline(
                            build_id, process
                        )

                    return handle.send_group_signal(signum)

                except Exception as exc:
                    self._remember_signal_failure(
                        build_id, exc
                    )
                    raise

            try:
                os.killpg(process.pid, signum)
                return True
            except ProcessLookupError:
                return False

    def _protected_leader_exited(self, process):
        """Observe child termination without reaping its PID."""
        with self._lock:
            result = os.waitid(
                os.P_PID,
                process.pid,
                os.WEXITED | os.WNOHANG | os.WNOWAIT,
            )

            return (
                result is not None
                and result.si_pid == process.pid
            )

    def _finish_protected_group(self, build_id, process):
        """Terminate remaining group members before reaping."""
        with self._lock:
            self._signal_build_process(
                build_id, process, signal.SIGKILL
            )

    def _arm_termination_deadline(
        self, build_id, process
    ):
        # Never extend an existing termination deadline.
        with self._lock:
            if self._processes.get(build_id) is process:
                self._termination_deadlines.setdefault(
                    build_id,
                    (process, time.monotonic() + 2.0),
                )

    def _termination_deadline_exceeded(
        self, build_id, process
    ):
        with self._lock:
            entry = self._termination_deadlines.get(
                build_id
            )

            if entry is None:
                return False

            owner, deadline = entry

            if (
                owner is not process
                or self._processes.get(build_id) is not process
                or time.monotonic() < deadline
            ):
                return False

            if self._protected_leader_exited(process):
                return False

            self._remember_signal_failure(
                build_id,
                ProcessHandleError(
                    "Protected termination deadline exceeded."
                ),
            )
            return True

    def _protected_supervision_failed(self, build_id):
        with self._lock:
            return build_id in self._signal_failures

    def _protected_output_abort(self, build_id, process):
        return (
            self._protected_supervision_failed(build_id)
            or self._termination_deadline_exceeded(
                build_id, process
            )
        )

    def _collect_protected_output(self, build_id, process):
        try:
            collect_process_output(
                process,
                lambda line: self.monitor.append_output(
                    build_id, line
                ),
                lambda: self._protected_leader_exited(process),
                lambda: self._finish_protected_group(
                    build_id, process
                ),
                abort_requested=lambda: (
                    self._protected_output_abort(
                        build_id, process
                    )
                ),
            )
        except Exception as exc:
            self._remember_signal_failure(build_id, exc)
            raise

    def _reap_protected_process(self, build_id, process):
        """Prevent concurrent signalling after child reaping."""
        with self._lock:
            if not self._protected_leader_exited(process):
                raise ProcessHandleError(
                    "Protected child termination not confirmed."
                )

            self._processes.pop(build_id, None)

            try:
                if process.returncode is not None:
                    raise ProcessHandleError(
                        "Protected child already reaped."
                    )

                evidence = observe_child_exit(process.pid)

                if evidence.pid != process.pid:
                    raise ProcessHandleError(
                        "Protected child identity mismatch."
                    )

                reaped = reap_observed_child(evidence)
                returncode = reaped.returncode
                process.returncode = returncode

                confirmed = confirm_reaped_child(
                    evidence,
                    pid=process.pid,
                    wait_returncode=returncode,
                    process_returncode=process.returncode,
                )

                self._confirmed_child_exits[build_id] = (
                    process, confirmed
                )

                return returncode

            except BaseException as exc:
                self._remember_signal_failure(build_id, exc)
                raise

    def _escalate_termination(
        self,
        build_id: str,
        process: subprocess.Popen,
        grace_seconds: float = 2.0,
    ) -> None:
        """Escalate termination of a tracked build process."""
        time.sleep(grace_seconds)

        with self._lock:
            if self._processes.get(build_id) is not process:
                return

            if build_id not in self._cancelled:
                return

            try:
                self._signal_build_process(
                    build_id, process, signal.SIGKILL
                )
            except Exception as exc:
                self._remember_signal_failure(
                    build_id, exc
                )

    def _schedule_escalation(
        self,
        build_id: str,
        process: subprocess.Popen,
    ) -> None:
        threading.Thread(
            target=self._escalate_termination,
            args=(build_id, process),
            daemon=True,
        ).start()

    def _watch_timeout(
        self,
        build_id: str,
        process: subprocess.Popen,
        timeout_seconds: float,
        finished: threading.Event,
        timed_out: threading.Event,
    ) -> None:
        """Terminate a tracked build process at its deadline."""
        if finished.wait(timeout_seconds):
            return

        with self._lock:
            if self._processes.get(build_id) is not process:
                return
            timed_out.set()

            try:
                self._signal_build_process(
                    build_id, process, signal.SIGKILL
                )
            except Exception as exc:
                self._remember_signal_failure(
                    build_id, exc
                )

    def run_persistent_upx_verification(
        self,
        build_id,
        command,
        *,
        directory_fd,
        timeout_seconds=15.0,
        abort_requested=None,
    ):
        """Verify and archive only this runtime's UPX phase."""
        from .upx_persistent_supervision import (
            run_persistent_verification,
        )
        from .upx_supervision import UPXCleanupUnresolved

        with self._lock:
            if (
                not self._supervised
                or self._process_root is None
                or self._shutting_down
                or self._signal_failures
                or self._unresolved_children
                or self._starting
                or self._processes
                or self._handles
                or self._supervisors
                or self._upx_verifications != {build_id}
                or build_id not in self._session_release_ready
            ):
                raise ProcessSessionError(
                    "Persistent UPX admission denied."
                )

            report = inspect_process_recovery(
                self._process_root
            )

            if (
                report.status != "children_reaped"
                or report.invalid_names
                or report.recovery_allowed is not False
                or len(report.entries) != 1
                or report.entries[0].build_id != build_id
                or report.entries[0].status != "child_reaped"
                or report.entries[0].descendants_verified
                    is not False
            ):
                raise ProcessSessionError(
                    "Original build completion proof required."
                )

        phase_id = run_persistent_verification(
            command,
            process_root=self._process_root,
            workdir=f"/proc/self/fd/{directory_fd}",
            directory_fd=directory_fd,
            admission_lock=self._lock,
            timeout_seconds=timeout_seconds,
            abort_requested=abort_requested,
        )

        try:
            with self._lock:
                if (
                    self._shutting_down
                    or self._signal_failures
                    or self._unresolved_children
                    or build_id in self._cancelled
                    or self._upx_verifications != {build_id}
                    or build_id not in self._session_release_ready
                ):
                    raise ValueError(
                        "UPX verification release cancelled."
                    )

                report = inspect_process_recovery(
                    self._process_root
                )

                if (
                    phase_id == build_id
                    or report.status != "children_reaped"
                    or report.invalid_names
                    or report.recovery_allowed is not False
                    or len(report.entries) != 2
                    or {e.build_id for e in report.entries}
                        != {build_id, phase_id}
                    or any(
                        e.status != "child_reaped"
                        or e.descendants_verified is not False
                        for e in report.entries
                    )
                ):
                    raise ProcessSessionError(
                        "UPX phase completion evidence mismatch."
                    )

                release_completed_process(
                    self._process_root, phase_id
                )

                remaining = inspect_process_recovery(
                    self._process_root
                )

                if (
                    remaining.status != "children_reaped"
                    or remaining.invalid_names
                    or remaining.recovery_allowed is not False
                    or len(remaining.entries) != 1
                    or remaining.entries[0].build_id != build_id
                    or remaining.entries[0].status != "child_reaped"
                    or remaining.entries[0].descendants_verified
                        is not False
                ):
                    raise ProcessSessionError(
                        "Original build evidence changed."
                    )

        except BaseException as exc:
            raise UPXCleanupUnresolved(
                "Persistent UPX journal release unresolved."
            ) from exc

        return phase_id

    def begin_upx_verification(self, build_id):
        """Track post-build verification until process cleanup."""
        with self._lock:
            if self._shutting_down or self._signal_failures:
                raise RuntimeError("UPX verification admission closed.")

            if build_id in self._upx_verifications:
                raise RuntimeError("UPX verification already active.")

            if self.monitor.get_session(build_id)["status"] != "success":
                raise RuntimeError("Successful build required.")

            self._upx_verifications.add(build_id)

    def upx_abort_requested(self, build_id):
        with self._lock:
            return (
                self._shutting_down
                or build_id in self._cancelled
                or bool(self._signal_failures)
                or build_id not in self._upx_verifications
            )

    def finish_upx_verification(self, build_id):
        with self._lock:
            if build_id not in self._upx_verifications:
                raise RuntimeError("Unknown UPX verification.")

            aborted = (
                self._shutting_down
                or build_id in self._cancelled
                or bool(self._signal_failures)
            )

            self._upx_verifications.remove(build_id)
            self._cancelled.discard(build_id)
            return not aborted

    def cancel(self, build_id: str) -> bool:
        """Request termination of a tracked build process."""
        with self._lock:
            if build_id in self._upx_verifications:
                self._cancelled.add(build_id)
                return True

            if build_id in self._supervisors:
                return self._request_supervisor_stop(
                    build_id,
                    "shutdown" if self._shutting_down
                    else "cancelled",
                )

            process = self._processes.get(build_id)

            if process is None:
                if build_id in self._starting:
                    self._cancelled.add(build_id)
                    return True
                return False

            if (
                self._process_root is None
                and process.poll() is not None
            ):
                return False

            if self._process_root is not None:
                if build_id in self._cancelled:
                    return True

            if not self._signal_build_process(
                build_id, process, signal.SIGTERM
            ):
                if self._process_root is not None:
                    self._arm_termination_deadline(
                        build_id, process
                    )
                return False

            self._cancelled.add(build_id)

            try:
                self._schedule_escalation(
                    build_id, process
                )
            except BaseException as exc:
                if self._process_root is not None:
                    self._remember_signal_failure(
                        build_id, exc
                    )
                raise

            return True

    def shutdown(self, timeout_seconds: float = 5.0) -> int:
        """Cancel active builds and wait briefly for runner cleanup."""
        if not 0 < timeout_seconds < float("inf"):
            raise ValueError("Shutdown timeout must be positive and finite.")

        with self._lock:
            self._shutting_down = True
            build_ids = (
                set(self._processes)
                | set(self._starting)
                | set(self._supervisors)
                | set(self._upx_verifications)
            )

        for build_id in build_ids:
            try:
                self.cancel(build_id)
            except Exception as exc:
                self._remember_signal_failure(
                    build_id, exc
                )

        deadline = time.monotonic() + timeout_seconds

        while True:
            with self._lock:
                remaining = (
                    set(self._processes)
                    | set(self._starting)
                    | set(self._supervisors)
                    | set(self._signal_failures)
                    | set(self._unresolved_children)
                    | set(self._upx_verifications)
                )

            if not remaining:
                return 0

            if time.monotonic() >= deadline:
                return len(remaining)

            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

    def run_managed(
        self,
        build_id: str,
        command: Sequence[str],
        *,
        timeout_seconds: float | None = None,
    ) -> dict:
        """Execute a build only inside its assigned workspace."""
        from app.services.build_engine.workspace_manager import (
            BuildWorkspaceManager,
        )

        manager = BuildWorkspaceManager(self.monitor)

        with manager.open_workspace(build_id) as workspace_fd:
            return self._run_internal(
                build_id,
                command,
                f"/proc/self/fd/{workspace_fd}",
                timeout_seconds=timeout_seconds,
                _workspace_fd=workspace_fd,
            )

    def run(
        self,
        build_id: str,
        command: Sequence[str],
        cwd: Path | str,
        *,
        timeout_seconds: float | None = None,
    ) -> dict:
        """Execute an explicitly supplied command in a regular directory."""
        return self._run_internal(
            build_id,
            command,
            cwd,
            timeout_seconds=timeout_seconds,
        )

    def _run_internal(
        self,
        build_id,
        command,
        cwd,
        *,
        timeout_seconds=None,
        _workspace_fd=None,
    ):
        return self._run_internal_reserved(
            build_id,
            command,
            cwd,
            timeout_seconds=timeout_seconds,
            _workspace_fd=_workspace_fd,
        )

    def _run_internal_reserved(
        self,
        build_id: str,
        command: Sequence[str],
        cwd: Path | str,
        *,
        timeout_seconds: float | None = None,
        _workspace_fd: int | None = None,
    ) -> dict:
        if timeout_seconds is not None:
            if (
                isinstance(timeout_seconds, bool)
                or not isinstance(timeout_seconds, (int, float))
                or not 0 < timeout_seconds < float("inf")
            ):
                raise ValueError(
                    "Build timeout must be a finite positive number."
                )

        if not command or not all(
            isinstance(arg, str) and arg for arg in command
        ):
            raise ValueError("Command must contain non-empty string arguments.")

        if _workspace_fd is None:
            try:
                workdir = Path(cwd).expanduser().resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise ValueError(
                    f"Build working directory is not accessible: {cwd}"
                ) from exc

            if not workdir.is_dir():
                raise ValueError(
                    "Build working directory must be a directory."
                )
            inherited_fds = ()
        else:
            if (
                isinstance(_workspace_fd, bool)
                or not isinstance(_workspace_fd, int)
                or _workspace_fd < 0
            ):
                raise ValueError("Invalid workspace descriptor.")

            import stat

            try:
                descriptor_info = os.fstat(_workspace_fd)
            except OSError as exc:
                raise ValueError(
                    "Workspace descriptor is not accessible."
                ) from exc

            if not stat.S_ISDIR(descriptor_info.st_mode):
                raise ValueError(
                    "Workspace descriptor must reference a directory."
                )

            workdir = f"/proc/self/fd/{_workspace_fd}"
            inherited_fds = (_workspace_fd,)

        session = self.monitor.get_session(build_id)
        if session["status"] != "running":
            raise ValueError("Build session is not running.")

        with self._lock:
            if self._shutting_down:
                raise ValueError("Build runner is shutting down.")

            if self._signal_failures:
                raise ProcessHandleError(
                    "Unresolved process signal failures."
                )
            if build_id in self._starting or build_id in self._processes:
                raise ValueError("Build is already executing.")
            if self._supervised:
                if (
                    self._starting
                    or self._processes
                    or self._handles
                    or self._supervisors
                    or self._unresolved_children
                ):
                    raise ProcessSessionError(
                        "Another protected build is active."
                    )

                require_session_process_clear(
                    self._process_root
                )

            self._starting.add(build_id)

        process_started = False

        try:
            if self._supervised:
                from app.services.build_engine.supervised_execution import (
                    execute_supervised_build,
                )

                return execute_supervised_build(
                    self,
                    build_id,
                    command,
                    workdir,
                    inherited_fds,
                    timeout_seconds,
                )

            return self._execute_reserved_build(
                build_id,
                command,
                workdir,
                inherited_fds,
                timeout_seconds,
            )
        finally:
            with self._lock:
                self._starting.discard(build_id)

                if self._supervised:
                    self._cancelled.discard(build_id)

                self._termination_deadlines.pop(
                    build_id, None
                )
                self._confirmed_child_exits.pop(
                    build_id, None
                )

    def _execute_reserved_build(
        self,
        build_id,
        command,
        workdir,
        inherited_fds,
        timeout_seconds,
    ):
        process_started = False

        try:
            self.monitor.set_phase(build_id, "BUILD")

            with self._open_build_process(
                build_id,
                command,
                workdir,
                inherited_fds,
            ) as (process, gate):
                process_started = True
                finished = threading.Event()
                timed_out = threading.Event()
                try:
                    with self._lock:
                        self._processes[build_id] = process

                        if gate is not None:
                            if (
                                build_id in self._cancelled
                                or self._shutting_down
                                or self._signal_failures
                            ):
                                self._cancelled.add(build_id)
                                gate.close()
                            else:
                                gate.release()

                        elif build_id in self._cancelled:
                            if self._signal_build_process(
                                build_id, process, signal.SIGTERM
                            ):
                                self._schedule_escalation(build_id, process)


                    if timeout_seconds is not None:
                        threading.Thread(
                            target=self._watch_timeout,
                            args=(
                                build_id,
                                process,
                                timeout_seconds,
                                finished,
                                timed_out,
                            ),
                            daemon=True,
                        ).start()

                    assert process.stdout is not None

                    if gate is not None:
                        self._collect_protected_output(
                            build_id, process
                        )

                        returncode = self._reap_protected_process(
                            build_id, process
                        )
                    else:
                        for line in process.stdout:
                            self.monitor.append_output(build_id, line)

                        returncode = process.wait()
                except BaseException:
                    # Cleanup owns the locally started process even
                    # when insertion into the process registry failed.
                    if gate is not None:
                        gate.close()

                    with self._lock:
                        if self._process_root is not None:
                            handle = self._handles.get(build_id)

                            if handle is None:
                                exc = ProcessHandleError(
                                    "Protected cleanup handle unavailable."
                                )
                                self._remember_signal_failure(
                                    build_id, exc
                                )
                                raise exc

                            try:
                                if process.returncode is None:
                                    handle.send_group_signal(signal.SIGKILL)
                            except Exception as exc:
                                self._remember_signal_failure(
                                    build_id, exc
                                )
                                raise
                        else:
                            # Preserve legacy cleanup for the locally
                            # owned process, without registry lookup.
                            try:
                                os.killpg(process.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass

                    raise
                finally:
                    finished.set()
                    with self._lock:
                        self._processes.pop(build_id, None)

                if timed_out.is_set():
                    with self._lock:
                        self._cancelled.discard(build_id)
                    return self.monitor.finish(
                        build_id,
                        success=False,
                        message=f"Build timed out after {timeout_seconds} seconds.",
                    )

        except OSError as exc:
            if self._process_root is not None:
                self._remember_signal_failure(
                    build_id, exc
                )

            if process_started:
                with self._lock:
                    self._cancelled.discard(build_id)
                try:
                    self.monitor.finish(
                        build_id,
                        success=False,
                        message=f"Unexpected build execution error: {exc}",
                    )
                except Exception:
                    pass
                raise

            with self._lock:
                self._cancelled.discard(build_id)

            return self.monitor.finish(
                build_id,
                success=False,
                message=f"Build process could not start: {exc}",
            )
        except BaseException as exc:
            if self._process_root is not None:
                self._remember_signal_failure(
                    build_id, exc
                )

            with self._lock:
                self._cancelled.discard(build_id)

            try:
                self.monitor.finish(
                    build_id,
                    success=False,
                    message=f"Unexpected build execution error: {exc}",
                )
            except Exception:
                # Preserve the original execution error.
                pass
            raise
        with self._lock:
            cancelled = build_id in self._cancelled
            self._cancelled.discard(build_id)
            signal_failed = build_id in self._signal_failures

        if signal_failed:
            return self.monitor.finish(
                build_id,
                success=False,
                message="Process signalling failed; recovery required.",
            )

        return self.monitor.finish(
            build_id,
            success=returncode == 0 and not cancelled,
            cancelled=cancelled,
            message=(
                "Build cancelled by user."
                if cancelled
                else f"Build process exited with code {returncode}."
            ),
        )
