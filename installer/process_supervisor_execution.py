"""Transaction-bound installer supervisor execution.

Production execution remains disabled.
No fallback to direct process execution is permitted.
"""

from contextlib import contextmanager
from pathlib import Path
import os
import stat
import uuid

from app.core.process_supervisor_start import (
    ProtectedSupervisorStart,
)

from installer import process_isolation

from installer.process_execution import (
    prepare_isolated_installer_process,
)

from installer.process_transaction_binding import (
    bind_installer_process_transaction,
    reserve_installer_process_journal,
    verify_exclusive_installer_process_journal,
    verify_installer_process_journal,
)

from installer.process_supervisor_guard import (
    verify_installer_supervisor_handle,
)


class InstallerSupervisorExecutionError(RuntimeError):
    """Protected installer supervisor unavailable."""


def _validate_handoff(command, descriptors, timeout):
    """Validate the descriptor-backed isolation handoff."""

    if (
        type(command) is not tuple
        or not command
        or command[0] != "/usr/bin/bwrap"
        or any(
            type(argument) is not str
            or not argument
            or "\x00" in argument
            for argument in command
        )
        or type(descriptors) is not tuple
        or len(descriptors) != 3
        or any(
            type(fd) is not int or fd < 3
            for fd in descriptors
        )
        or len(set(descriptors)) != 3
        or type(timeout) is not int
        or not 1 <= timeout <= 1800
    ):
        raise InstallerSupervisorExecutionError(
            "Invalid installer supervisor handoff."
        )

    for descriptor in descriptors:
        if (
            not stat.S_ISDIR(
                os.fstat(descriptor).st_mode
            )
            or os.get_inheritable(descriptor)
        ):
            raise InstallerSupervisorExecutionError(
                "Unsafe installer supervisor descriptor."
            )


def _verify_start_evidence(
    preparation,
    capability,
    reservation,
    supervisor,
):
    """Inspect the original supervisor before gate release.

    This helper never opens the gate.
    """

    root, owner = verify_installer_process_journal(
        preparation,
        capability,
        reservation,
    )

    registration = verify_installer_supervisor_handle(
        preparation,
        capability,
        reservation,
        supervisor,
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
    ):
        raise InstallerSupervisorExecutionError(
            "Installer supervisor binding changed."
        )

    return registration


def require_supervised_installer_execution():
    """Keep the incomplete execution lifecycle fail-closed."""

    process_isolation.require_production_isolation()

    raise InstallerSupervisorExecutionError(
        "Installer supervisor lifecycle unavailable."
    )

def run_supervised_installer_process(
    preparation,
    *,
    phase,
    expected_backend_sha256,
    timeout=300,
    release_phase_token=None,
    local_confirmed=False,
    extended_diagnostics=False,
    local_runtime_result=None,
):
    """Execute one transaction-bound supervised installer phase.

    Production authorization remains mandatory.
    Failed or uncertain execution preserves recovery evidence.
    No fallback to direct process execution is permitted.
    """

    from app.core.process_supervisor_output import (
        collect_supervisor_output,
    )

    from app.core.process_supervisor_emergency import (
        collect_emergency_supervisor,
    )

    from app.core.process_supervisor_persistence import (
        finalize_and_persist_supervisor,
    )

    from app.core.process_release import (
        release_completed_process,
    )

    from installer.process_release_guard import (
        verify_exclusive_installer_completion,
    )

    from installer.process_execution import (
        ProcessExecutionResult,
    )

    from installer.process_transaction_binding import (
        verify_installer_process_binding,
    )

    from installer.process_log import (
        open_bound_installer_process_log,
    )

    if type(extended_diagnostics) is not bool:
        raise InstallerSupervisorExecutionError(
            "Invalid extended diagnostic selection."
        )

    if extended_diagnostics and phase != "runtime_scheme_probe":
        raise InstallerSupervisorExecutionError(
            "Extended diagnostics require runtime probe."
        )

    if local_runtime_result is not None and (
        release_phase_token is not None
        or phase == "runtime_scheme_probe"
    ):
        raise InstallerSupervisorExecutionError(
            "Unexpected local runtime evidence."
        )

    # This gate must precede every persistent modification
    # and every attempt to create a process.
    if type(phase) is str and phase == "runtime_scheme_probe":
        if release_phase_token is not None:
            raise InstallerSupervisorExecutionError(
                "Runtime diagnostics cannot use release phase binding."
            )

        if (
            type(expected_backend_sha256) is not str
            or len(expected_backend_sha256) != 64
            or expected_backend_sha256 == "0" * 64
            or any(
                char not in "0123456789abcdef"
                for char in expected_backend_sha256
            )
        ):
            raise InstallerSupervisorExecutionError(
                "Invalid diagnostic isolation backend digest."
            )

        if type(timeout) is not int or not 1 <= timeout <= 1800:
            raise InstallerSupervisorExecutionError(
                "Invalid diagnostic timeout."
            )

        from installer.transaction_integration import (
            VerifiedPreparation,
            verify_live_preparation,
        )

        if (
            type(preparation) is not VerifiedPreparation
            or verify_live_preparation(preparation) is not preparation
        ):
            raise InstallerSupervisorExecutionError(
                "Original live diagnostic preparation required."
            )

        process_isolation.verify_isolation_backend_identity(
            expected_backend_sha256
        )

    else:
        if release_phase_token is None:
            from installer.execution_integration import (
                verify_local_execution_prerequisites,
            )

            verify_local_execution_prerequisites(
                preparation,
                preparation.preflight,
                expected_backend_sha256=expected_backend_sha256,
                confirmed=local_confirmed,
            )

            if local_runtime_result is None:
                raise InstallerSupervisorExecutionError(
                    "Original local runtime evidence required."
                )

            if _verify_local_supervisor_evidence(
                preparation,
                local_runtime_result,
                phase=phase,
                expected_backend_sha256=expected_backend_sha256,
                confirmed=local_confirmed,
            ) is not True:
                raise InstallerSupervisorExecutionError(
                    "Local supervisor evidence rejected."
                )

        else:
            require_supervised_installer_execution()

    def verify_release_phase():
        if release_phase_token is None:
            return

        from installer.release_phase_binding import (
            verify_release_phase_binding,
        )

        verify_release_phase_binding(
            preparation,
            release_phase_token,
            phase=phase,
            expected_backend_sha256=expected_backend_sha256,
            timeout=timeout,
        )

    verify_release_phase()

    with bind_installer_process_transaction(
        preparation
    ) as capability:

        root, owner = verify_installer_process_binding(
            preparation,
            capability,
        )

        with _prepare_diagnostic_supervisor_handoff(
            preparation,
            phase=phase,
            expected_backend_sha256=expected_backend_sha256,
            timeout=timeout,
            **({'extended_diagnostics': True}
               if extended_diagnostics else {}),
        ) as prepared:

            command, descriptors, verified_timeout = prepared

            _validate_phase_supervisor_handoff(phase,
                command,
                descriptors,
                verified_timeout,
            )

            if (
                type(timeout) is not int
                or verified_timeout != timeout
            ):
                raise InstallerSupervisorExecutionError(
                    "Installer supervisor timeout mismatch."
                )

            supervisor = ProtectedSupervisorStart()

            build_id = uuid.uuid4().hex

            verify_release_phase()

            reservation = reserve_installer_process_journal(
                preparation,
                capability,
                build_id,
            )

            verify_exclusive_installer_process_journal(
                preparation,
                capability,
                reservation,
            )

            log = None
            capture = None

            try:
                log = open_bound_installer_process_log(
                    preparation,
                    capability,
                    reservation,
                    phase,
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
                ):
                    raise InstallerSupervisorExecutionError(
                        "Installer journal ownership changed."
                    )

                process_isolation.verify_isolation_backend_identity(
                    expected_backend_sha256
                )

                _validate_phase_supervisor_handoff(phase,
                    command,
                    descriptors,
                    verified_timeout,
                )

                started = supervisor.prepare(
                    root,
                    reservation,
                    command,
                    workdir=Path("/"),
                    child_fds=descriptors,
                    process_environment={
                        "PATH": "/usr/bin:/bin",
                        "LANG": "C",
                        "LC_ALL": "C",
                    },
                    timeout_seconds=verified_timeout,
                )

                if started is not supervisor:
                    raise InstallerSupervisorExecutionError(
                        "Original supervisor required."
                    )

                with supervisor._lock:
                    registration = _verify_start_evidence(
                        preparation,
                        capability,
                        reservation,
                        supervisor,
                    )

                    if (
                        supervisor.registered.registration
                        is not registration
                    ):
                        raise InstallerSupervisorExecutionError(
                            "Supervisor registration changed."
                        )

                    log.append("registered")

                    checked_registration = (
                        _verify_start_evidence(
                            preparation,
                            capability,
                            reservation,
                            supervisor,
                        )
                    )

                    if checked_registration is not registration:
                        raise InstallerSupervisorExecutionError(
                            "Supervisor registration changed."
                        )

                    supervisor.release()

                log.append("released")

                capture = None
                if phase == "runtime_scheme_probe":
                    from installer.runtime_scheme_capture import (
                        RuntimeSchemeCapture,
                    )
                    capture = (
                        RuntimeSchemeCapture(extended=True)
                        if extended_diagnostics
                        else RuntimeSchemeCapture()
                    )

                    from time import monotonic

                    probe_deadline = (
                        monotonic() + verified_timeout
                    )

                    def probe_timeout_requested():
                        return monotonic() >= probe_deadline

                output_received = False

                def discard_output(_line):
                    nonlocal output_received

                    if not output_received:
                        log.append("output_received")
                        output_received = True

                    # Never persist raw process output.
                    return None

                def receive_probe_output(chunk):
                    capture.append(chunk)
                    discard_output(None)

                try:
                    if capture is None:
                        collect_supervisor_output(
                            supervisor,
                            discard_output,
                        )
                    else:
                        collect_supervisor_output(
                            supervisor,
                            receive_probe_output,
                            raw_output=True,
                            abort_requested=probe_timeout_requested,
                        )

                        if probe_timeout_requested():
                            raise InstallerSupervisorExecutionError(
                                "Runtime probe output timed out."
                            )
                except BaseException:
                    if capture is not None:
                        capture.abort()
                    raise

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
                ):
                    raise InstallerSupervisorExecutionError(
                        "Installer completion ownership changed."
                    )

                persisted = finalize_and_persist_supervisor(
                    root,
                    reservation,
                    supervisor,
                )

                completion = (
                    verify_exclusive_installer_completion(
                        preparation,
                        capability,
                        reservation,
                        persisted,
                    )
                )

                if (
                    completion.pid != registration.pid
                    or type(completion.returncode) is not int
                    or completion.returncode != 0
                ):
                    raise InstallerSupervisorExecutionError(
                        "Installer completion identity mismatch."
                    )

                runtime_evidence = None
                runtime_digest = None
                diagnostic_result = None

                if capture is not None:
                    from installer.transaction_integration import (
                        verify_live_completed_preparation,
                    )
                    from installer.bootstrap_target import (
                        validate_bootstrap_targets,
                    )

                    if verify_live_completed_preparation(
                        preparation,
                        capability,
                        reservation,
                        persisted,
                    ) is not preparation:
                        raise InstallerSupervisorExecutionError(
                            "Original runtime preparation required."
                        )

                    probe_root, probe_owner = (
                        verify_installer_process_journal(
                            preparation,
                            capability,
                            reservation,
                        )
                    )

                    if probe_root != root or probe_owner is not owner:
                        raise InstallerSupervisorExecutionError(
                            "Runtime probe ownership changed."
                        )

                    targets = preparation.preflight.bootstrap.targets

                    environment = preparation.bootstrap_session.environment

                    checked_targets = validate_bootstrap_targets(
                        environment.environment_root,
                        environment.python_version,
                    )

                    if checked_targets != targets:
                        raise InstallerSupervisorExecutionError(
                            "Runtime probe targets changed."
                        )

                    isolation_payload = None
                    isolation_digest = None

                    captured = capture.finish(targets)

                    if extended_diagnostics:
                        (
                            runtime_evidence,
                            runtime_digest,
                            isolation_payload,
                            isolation_digest,
                        ) = captured
                    else:
                        runtime_evidence, runtime_digest = captured

                    if (
                        runtime_evidence.evidence_only is not True
                        or runtime_evidence.runtime_scheme_verified is not False
                        or runtime_evidence.installation_authorized is not False
                        or runtime_evidence.execution_authorized is not False
                        or runtime_evidence.network_authorized is not False
                    ):
                        raise InstallerSupervisorExecutionError(
                            "Invalid diagnostic runtime evidence."
                        )

                log.append("completion_verified")

                if capture is not None:
                    if (
                        type(runtime_digest) is not str
                        or len(runtime_digest) != 64
                        or any(
                            char not in "0123456789abcdef"
                            for char in runtime_digest
                        )
                    ):
                        raise InstallerSupervisorExecutionError(
                            "Invalid runtime probe digest."
                        )

                    if verify_live_completed_preparation(
                        preparation,
                        capability,
                        reservation,
                        persisted,
                    ) is not preparation:
                        raise InstallerSupervisorExecutionError(
                            "Runtime probe preparation changed."
                        )

                    from installer.runtime_scheme_result import (
                        prepare_runtime_scheme_result,
                    )

                    diagnostic_result = (
                        prepare_runtime_scheme_result(
                            runtime_evidence,
                            runtime_digest,
                            targets,
                        )
                    )

                    if (
                        type(diagnostic_result)
                        is not ProcessExecutionResult
                        or type(diagnostic_result.returncode)
                        is not int
                        or diagnostic_result.returncode != 0
                        or diagnostic_result.runtime_scheme_evidence
                        is not runtime_evidence
                        or diagnostic_result.runtime_scheme_sha256
                        != runtime_digest
                    ):
                        raise InstallerSupervisorExecutionError(
                            "Invalid prepared diagnostic result."
                        )


                if extended_diagnostics:
                    import hashlib
                    from dataclasses import replace

                    if (
                        type(isolation_payload) is not bytes
                        or not isolation_payload
                        or hashlib.sha256(
                            isolation_payload
                        ).hexdigest() != isolation_digest
                    ):
                        raise InstallerSupervisorExecutionError(
                            "Isolation observation digest mismatch."
                        )

                    diagnostic_result = replace(
                        diagnostic_result,
                        isolation_observations=isolation_payload,
                        isolation_observations_sha256=isolation_digest,
                    )

                # Resource cleanup must succeed before
                # persistent process evidence is archived.
                supervisor.close()

                log.append("resources_closed")

                verified_completion = (
                    verify_exclusive_installer_completion(
                        preparation,
                        capability,
                        reservation,
                        persisted,
                    )
                )

                if verified_completion != completion:
                    raise InstallerSupervisorExecutionError(
                        "Installer completion evidence changed."
                    )

                log.append("archive_pending")
                log.close()
                log = None

                expected_records = (
                    reservation,
                    registration,
                    completion,
                )

                release_completed_process(
                    root,
                    reservation.build_id,
                    expected_records=expected_records,
                )

                owner.verify(root)

                verify_release_phase()

                if diagnostic_result is not None:
                    return diagnostic_result

                return ProcessExecutionResult(
                    returncode=0
                )

            except BaseException as exc:
                if capture is not None:
                    capture.abort()

                if log is not None:
                    try:
                        log.append("failed")

                    except BaseException as log_error:
                        exc.add_note(
                            "Installer failure logging failed: "
                            + type(log_error).__name__
                        )

                    try:
                        log.close()

                    except BaseException as log_error:
                        exc.add_note(
                            "Installer log cleanup failed: "
                            + type(log_error).__name__
                        )

                # Never release a failed or uncertain journal.
                # Only collect the directly owned supervisor.
                try:
                    process = supervisor.process

                    if (
                        process is not None
                        and process.returncode is None
                    ):
                        collect_emergency_supervisor(
                            supervisor
                        )

                except BaseException as cleanup_error:
                    exc.add_note(
                        "Emergency supervisor collection failed: "
                        + type(cleanup_error).__name__
                    )

                try:
                    supervisor.close()

                except BaseException as cleanup_error:
                    exc.add_note(
                        "Supervisor resource cleanup failed: "
                        + type(cleanup_error).__name__
                    )

                raise


@contextmanager
def _prepare_diagnostic_supervisor_handoff(
    preparation,
    *,
    phase,
    expected_backend_sha256,
    timeout=300,
    extended_diagnostics=False,
):
    """Extend only the existing transaction-bound runtime diagnosis."""
    from installer.process_execution import (
        _prepare_nested_supervisor_handoff,
    )

    with prepare_isolated_installer_process(
        preparation,
        phase=phase,
        expected_backend_sha256=expected_backend_sha256,
        timeout=timeout,
        **({'extended_diagnostics': True}
           if extended_diagnostics else {}),
    ) as prepared:

        command, descriptors, verified_timeout = prepared

        _validate_handoff(
            command,
            descriptors,
            verified_timeout,
        )

        if phase not in (
            "runtime_scheme_probe",
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
        ):
            raise InstallerSupervisorExecutionError(
                "Unsupported supervised installer phase."
            )

        with _prepare_nested_supervisor_handoff(
            command,
            descriptors,
            verified_timeout,
        ) as nested:

            updated, combined, limit, digest = nested

            _validate_diagnostic_supervisor_handoff(
                updated,
                combined,
                limit,
            )

            yield updated, combined, limit


def _validate_diagnostic_supervisor_handoff(
    command,
    descriptors,
    timeout,
):
    """Preserve directory checks and verify the sealed archive."""
    import fcntl

    if (
        type(descriptors) is not tuple
        or len(descriptors) != 4
        or any(type(fd) is not int for fd in descriptors)
        or len(set(descriptors)) != 4
        or type(command) is not tuple
        or command.count("--") != 1
    ):
        raise InstallerSupervisorExecutionError(
            "Invalid diagnostic supervisor handoff."
        )

    _validate_handoff(
        command,
        descriptors[:3],
        timeout,
    )

    fd = descriptors[3]

    if (
        fd <= 2
        or os.get_inheritable(fd)
        or not stat.S_ISREG(os.fstat(fd).st_mode)
        or not 0 < os.fstat(fd).st_size <= 8 * 1024 * 1024
    ):
        raise InstallerSupervisorExecutionError(
            "Invalid diagnostic archive descriptor."
        )

    seals = (
        fcntl.F_SEAL_WRITE
        | fcntl.F_SEAL_GROW
        | fcntl.F_SEAL_SHRINK
        | fcntl.F_SEAL_SEAL
    )

    if fcntl.fcntl(fd, fcntl.F_GET_SEALS) != seals:
        raise InstallerSupervisorExecutionError(
            "Diagnostic archive is not sealed."
        )

    boundary = command.index("--")
    options = command[:boundary]

    if (
        options.count("--as-pid-1") != 1
        or options.count("--ro-bind-data") != 1
    ):
        raise InstallerSupervisorExecutionError(
            "Invalid diagnostic archive mount."
        )

    index = options.index("--ro-bind-data")

    if options[index:index + 3] != (
        "--ro-bind-data",
        str(fd),
        "/tmp/speedy-supervisor.pyz",
    ):
        raise InstallerSupervisorExecutionError(
            "Diagnostic archive mount mismatch."
        )

    if command[boundary + 1:boundary + 7] != (
        "/usr/bin/python3",
        "-B",
        "-I",
        "-S",
        "/tmp/speedy-supervisor.pyz",
        str(timeout),
    ):
        raise InstallerSupervisorExecutionError(
            "Diagnostic launcher mismatch."
        )


def _validate_phase_supervisor_handoff(
    phase,
    command,
    descriptors,
    timeout,
):
    if phase in (
        "runtime_scheme_probe",
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    ):
        _validate_diagnostic_supervisor_handoff(
            command,
            descriptors,
            timeout,
        )
    else:
        _validate_handoff(
            command,
            descriptors,
            timeout,
        )


def _verify_local_supervisor_evidence(
    preparation,
    runtime_result,
    *,
    phase,
    expected_backend_sha256,
    confirmed=False,
):
    """Validate transaction-bound evidence without granting execution."""
    if confirmed is not True:
        raise ValueError(
            "Explicit local execution confirmation required."
        )

    if phase not in (
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    ):
        raise ValueError(
            "Unsupported local installation phase."
        )

    from installer.execution_integration import (
        _verify_bound_local_runtime_evidence,
    )

    if _verify_bound_local_runtime_evidence(
        preparation,
        preparation.preflight,
        preparation.bootstrap_session,
        preparation.dependency_session,
        runtime_result,
        expected_backend_sha256=expected_backend_sha256,
        confirmed=confirmed,
    ) is not True:
        raise ValueError(
            "Local supervisor evidence rejected."
        )

    return True
