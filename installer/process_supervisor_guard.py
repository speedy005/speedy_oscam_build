"""Read-only installer supervisor registration guard.

No process execution, journal release or production
authorization is granted by this module.
"""

from app.core.process_supervisor_start import (
    ProtectedSupervisorStart,
)

from app.core.process_registration import (
    load_registration,
)

from installer.process_transaction_binding import (
    verify_installer_process_journal,
)


class InstallerSupervisorGuardError(RuntimeError):
    """Original supervisor registration unavailable."""


def verify_installer_supervisor_registration(
    preparation,
    capability,
    reservation,
    supervisor,
):
    """Verify a registered but unreleased installer supervisor."""

    if type(supervisor) is not ProtectedSupervisorStart:
        raise InstallerSupervisorGuardError(
            "Exact protected supervisor required."
        )

    try:
        root, owner = verify_installer_process_journal(
            preparation,
            capability,
            reservation,
        )

        with supervisor._lock:

            registered = supervisor.registered
            process = supervisor.process
            handle = supervisor.handle

            if (
                supervisor.state != "registered"
                or registered is None
                or process is None
                or handle is None
                or handle.closed
                or process.returncode is not None
            ):
                raise InstallerSupervisorGuardError(
                    "Unreleased registered supervisor required."
                )

            registration = registered.registration

            if (
                registration.build_id != reservation.build_id
                or registration.token != reservation.token
                or type(registration.pid) is not int
                or registration.pid <= 0
                or type(process.pid) is not int
                or process.pid != registration.pid
            ):
                raise InstallerSupervisorGuardError(
                    "Supervisor registration identity mismatch."
                )

            if load_registration(
                root, reservation.build_id
            ) != registration:
                raise InstallerSupervisorGuardError(
                    "Persistent supervisor registration mismatch."
                )

            checked_root, checked_owner = (
                verify_installer_process_journal(
                    preparation,
                    capability,
                    reservation,
                )
            )

            if (
                checked_root != root
                or checked_owner is not owner
                or supervisor.state != "registered"
                or supervisor.registered is not registered
                or registered.registration is not registration
                or supervisor.process is not process
                or supervisor.handle is not handle
                or handle.closed
                or process.returncode is not None
                or process.pid != registration.pid
            ):
                raise InstallerSupervisorGuardError(
                    "Supervisor registration changed."
                )

            if load_registration(
                root, reservation.build_id
            ) != registration:
                raise InstallerSupervisorGuardError(
                    "Persistent registration changed."
                )

            return registration

    except InstallerSupervisorGuardError:
        raise

    except Exception as exc:
        raise InstallerSupervisorGuardError(
            "Installer supervisor verification failed."
        ) from exc


def verify_installer_supervisor_handle(
    preparation,
    capability,
    reservation,
    supervisor,
):
    """Verify original supervisor handle and live identity.

    This is read-only evidence validation. It does not
    release a start gate, send signals, reap processes,
    release journals or authorize production execution.
    """

    from app.core.process_handle import ProcessHandle

    from app.core.process_identity import (
        ProcessIdentity,
        read_process_identity,
        same_process,
    )

    if type(supervisor) is not ProtectedSupervisorStart:
        raise InstallerSupervisorGuardError(
            "Exact protected supervisor required."
        )

    try:
        with supervisor._lock:
            registration = (
                verify_installer_supervisor_registration(
                    preparation,
                    capability,
                    reservation,
                    supervisor,
                )
            )

            registered = supervisor.registered
            process = supervisor.process
            handle = supervisor.handle

            if type(handle) is not ProcessHandle:
                raise InstallerSupervisorGuardError(
                    "Exact process handle required."
                )

            with handle._lock:
                identity = registered.identity

                if (
                    type(identity) is not ProcessIdentity
                    or handle.identity is not identity
                    or type(identity.pid) is not int
                    or identity.pid != registration.pid
                    or identity.terminated
                    or not identity.session_leader
                    or handle.closed
                    or process.returncode is not None
                ):
                    raise InstallerSupervisorGuardError(
                        "Supervisor handle identity mismatch."
                    )

                descriptor = handle._descriptor

                if (
                    type(descriptor) is not int
                    or descriptor < 3
                ):
                    raise InstallerSupervisorGuardError(
                        "Invalid supervisor handle descriptor."
                    )

                kernel_identity = (
                    verify_installer_pidfd_identity(
                        descriptor,
                        identity.pid,
                    )
                )

                observed = read_process_identity(
                    identity.pid
                )

                if (
                    type(observed) is not ProcessIdentity
                    or observed.terminated
                    or not same_process(identity, observed)
                ):
                    raise InstallerSupervisorGuardError(
                        "Live supervisor identity mismatch."
                    )

                checked = (
                    verify_installer_supervisor_registration(
                        preparation,
                        capability,
                        reservation,
                        supervisor,
                    )
                )

                if (
                    checked is not registration
                    or supervisor.registered is not registered
                    or registered.identity is not identity
                    or supervisor.process is not process
                    or supervisor.handle is not handle
                    or handle.identity is not identity
                    or handle._descriptor != descriptor
                    or handle.closed
                    or process.returncode is not None
                ):
                    raise InstallerSupervisorGuardError(
                        "Supervisor handle evidence changed."
                    )

                observed = read_process_identity(
                    identity.pid
                )

                if (
                    type(observed) is not ProcessIdentity
                    or observed.terminated
                    or not same_process(identity, observed)
                ):
                    raise InstallerSupervisorGuardError(
                        "Supervisor identity changed."
                    )

                checked_kernel_identity = (
                    verify_installer_pidfd_identity(
                        descriptor,
                        identity.pid,
                    )
                )

                if (
                    checked_kernel_identity != kernel_identity
                    or supervisor.handle is not handle
                    or handle.identity is not identity
                    or handle._descriptor != descriptor
                    or handle.closed
                    or process.returncode is not None
                ):
                    raise InstallerSupervisorGuardError(
                        "Supervisor PIDFD evidence changed."
                    )

                return registration

    except InstallerSupervisorGuardError:
        raise

    except Exception as exc:
        raise InstallerSupervisorGuardError(
            "Supervisor handle verification failed."
        ) from exc


def verify_installer_pidfd_identity(
    descriptor,
    expected_pid,
):
    """Read-only kernel PIDFD identity verification.

    The caller must retain exclusive ownership of the
    descriptor throughout verification.

    No signals, process creation, descriptor closure,
    journal release or production authorization.
    """

    import os
    import select
    from pathlib import Path

    if (
        type(descriptor) is not int
        or descriptor < 3
    ):
        raise InstallerSupervisorGuardError(
            "Invalid PIDFD descriptor."
        )

    if (
        type(expected_pid) is not int
        or expected_pid <= 0
    ):
        raise InstallerSupervisorGuardError(
            "Invalid expected PIDFD process."
        )

    link = f"/proc/self/fd/{descriptor}"
    info = Path(
        f"/proc/self/fdinfo/{descriptor}"
    )

    def observe():
        if os.readlink(link) != "anon_inode:[pidfd]":
            raise InstallerSupervisorGuardError(
                "Descriptor is not a PIDFD."
            )

        if os.get_inheritable(descriptor):
            raise InstallerSupervisorGuardError(
                "Inheritable PIDFD refused."
            )

        fields = {}

        with info.open(
            "r", encoding="ascii"
        ) as stream:
            content = stream.read(16385)

        if len(content) > 16384:
            raise InstallerSupervisorGuardError(
                "PIDFD information too large."
            )

        for line in content.splitlines():
            key, separator, value = line.partition(":")

            if not separator or key in fields:
                raise InstallerSupervisorGuardError(
                    "Invalid PIDFD information."
                )

            fields[key] = value.strip()

        if (
            "Pid" not in fields
            or "NSpid" not in fields
        ):
            raise InstallerSupervisorGuardError(
                "PIDFD identity unavailable."
            )

        pid = int(fields["Pid"])

        namespace_pids = tuple(
            int(value)
            for value in fields["NSpid"].split()
        )

        if (
            pid != expected_pid
            or not namespace_pids
            or namespace_pids[0] != expected_pid
            or any(
                value <= 0
                for value in namespace_pids
            )
        ):
            raise InstallerSupervisorGuardError(
                "Kernel PIDFD identity mismatch."
            )

        poller = select.poll()

        poller.register(
            descriptor,
            select.POLLIN
            | select.POLLHUP
            | select.POLLERR
            | select.POLLNVAL,
        )

        if poller.poll(0):
            raise InstallerSupervisorGuardError(
                "PIDFD process unavailable."
            )

        return pid, namespace_pids

    try:
        first = observe()
        second = observe()

        if first != second:
            raise InstallerSupervisorGuardError(
                "Kernel PIDFD identity changed."
            )

        return first

    except InstallerSupervisorGuardError:
        raise

    except Exception as exc:
        raise InstallerSupervisorGuardError(
            "Kernel PIDFD verification failed."
        ) from exc
