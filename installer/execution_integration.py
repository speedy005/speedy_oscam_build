"""Protected entry point for offline installation execution."""

from dataclasses import dataclass
from pathlib import Path

from installer.installation_preflight import (
    InstallationPreflight,
    verify_installation_preflight,
)

from installer.offline_execution import (
    require_execution_authorization,
)

from installer.process_execution import (
    run_installer_process,
)

from installer.installation_postcheck import (
    InstallationPostcheck,
    verify_installation_postcheck,
)


class ExecutionIntegrationError(RuntimeError):
    """Unsafe or incomplete installation execution."""


@dataclass(frozen=True)
class ExecutionIntegrationResult:
    program_root: Path
    completed_phases: tuple[str, ...]
    postcheck: InstallationPostcheck
    execution_performed: bool = True
    installation_complete: bool = False
    startup_authorized: bool = False
    production_authorized: bool = False
    activation_script_digests: tuple | None = None



def verify_local_execution_prerequisites(
    preparation,
    preflight,
    *,
    expected_backend_sha256,
    confirmed=False,
):
    """Verify local prerequisites without granting execution authority."""
    from installer.transaction_integration import (
        verify_live_preparation,
        _require_live_runtime_reservation,
    )
    from installer.process_isolation import (
        verify_isolation_backend_identity,
    )

    if confirmed is not True:
        raise ExecutionIntegrationError(
            "Explicit local installation confirmation required."
        )

    if type(preflight) is not InstallationPreflight:
        raise ExecutionIntegrationError(
            "Exact installation preflight required."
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
        raise ExecutionIntegrationError(
            "Invalid local isolation backend digest."
        )

    if verify_live_preparation(preparation) is not preparation:
        raise ExecutionIntegrationError(
            "Original live preparation required."
        )

    if preparation.preflight is not preflight:
        raise ExecutionIntegrationError(
            "Original local preflight required."
        )

    for field in (
        "shared_environment_verified",
        "dependency_snapshot_verified",
        "combined_destinations_verified",
        "combined_entry_points_verified",
    ):
        if getattr(preflight, field) is not True:
            raise ExecutionIntegrationError(
                "Incomplete local prerequisite: " + field
            )

    for field in (
        "release_authentication_verified",
        "bootstrap_authorized",
        "installation_authorized",
        "network_authorized",
        "execution_performed",
    ):
        if getattr(preflight, field) is not False:
            raise ExecutionIntegrationError(
                "Unexpected local preflight state: " + field
            )

    if preflight.bootstrap_packages != ("pip",):
        raise ExecutionIntegrationError(
            "Unexpected local bootstrap inventory."
        )

    if (
        len(preflight.dependency_packages) != 14
        or len(set(preflight.dependency_packages)) != 14
        or preflight.dependency_lock_sha256 != (
            "5bdbf5a46b9b48065fdd98079df58c709"
            "02e84b0920f410b0786ed30b301d85e"
        )
    ):
        raise ExecutionIntegrationError(
            "Unexpected bundled dependency inventory."
        )

    binding = _require_live_runtime_reservation(
        preparation
    )

    verify_isolation_backend_identity(
        expected_backend_sha256
    )

    if verify_live_preparation(preparation) is not preparation:
        raise ExecutionIntegrationError(
            "Local preparation changed."
        )

    repeated = _require_live_runtime_reservation(
        preparation
    )

    if (
        repeated[0] != binding[0]
        or repeated[1] is not binding[1]
    ):
        raise ExecutionIntegrationError(
            "Local runtime reservation changed."
        )

    return None


def execute_verified_installation(
    preflight,
    bootstrap_session,
    dependency_session,
    wheels,
    *,
    confirmed=False,
    timeout=300,
    live_preparation=None,
    release_capability=None,
    release_transaction_control=None,
    local_backend_sha256=None,
):
    """Protected execution entry point.

    Production execution remains unavailable until
    the authorization provider can supply real evidence.

    The caller must retain the installation reservation
    and both private wheel snapshots throughout execution.
    """
    evidence_context_token = _LOCAL_RUNTIME_EVIDENCE_CONTEXT.set(None)
    try:

        if confirmed is not True:
            raise ExecutionIntegrationError(
                "Explicit installation confirmation required."
            )

        if not isinstance(preflight, InstallationPreflight):
            raise ExecutionIntegrationError(
                "Installation preflight required."
            )

        if type(timeout) is not int or not 1 <= timeout <= 1800:
            raise ExecutionIntegrationError(
                "Invalid installation timeout."
            )

        # Mandatory fail-closed authorization.
        def verify_live_checkpoint(candidate):
            _require_live_execution_preparation(
                live_preparation,
                preflight,
                bootstrap_session,
                dependency_session,
            )

            if candidate != preflight:
                raise ExecutionIntegrationError(
                    "Execution preflight binding changed."
                )

        verify_live_checkpoint(preflight)

        release_execution = _select_release_execution(
            release_capability,
            release_transaction_control,
        )

        if release_execution:
            if local_backend_sha256 is not None:
                raise ExecutionIntegrationError(
                    "Local backend binding not allowed for release execution."
                )
        else:
            if (
                type(local_backend_sha256) is not str
                or len(local_backend_sha256) != 64
                or local_backend_sha256 == "0" * 64
                or any(
                    char not in "0123456789abcdef"
                    for char in local_backend_sha256
                )
            ):
                raise ExecutionIntegrationError(
                    "Explicit local isolation backend digest required."
                )

            from installer.process_isolation import (
                verify_isolation_backend_identity,
            )

            verify_isolation_backend_identity(
                local_backend_sha256
            )

        if id(live_preparation) in _LIVE_EXECUTION_RESULTS:
            raise ExecutionIntegrationError(
                "Execution result already registered."
            )

        _claim_live_execution_attempt(live_preparation)

        activation_script_digests = None
        if not release_execution:
            activation_script_digests = (
                _capture_activation_script_digests(
                    preflight.program_root / '.venv'
                )
            )

        local_runtime_result = None

        if not release_execution:
            local_runtime_result = _collect_local_runtime_evidence(
                live_preparation,
                expected_backend_sha256=local_backend_sha256,
                timeout=timeout,
                confirmed=confirmed,
                extended_diagnostics=True,
            )
            _LOCAL_RUNTIME_EVIDENCE_CONTEXT.set(
                (live_preparation, local_runtime_result)
            )

            verify_live_checkpoint(preflight)

        def verify_execution_checkpoint(candidate):
            if not release_execution:
                verify_live_checkpoint(candidate)

                verify_local_execution_prerequisites(
                    live_preparation,
                    preflight,
                    expected_backend_sha256=local_backend_sha256,
                    confirmed=confirmed,
                )

                if _verify_bound_local_runtime_evidence(
                    live_preparation,
                    preflight,
                    bootstrap_session,
                    dependency_session,
                    local_runtime_result,
                    expected_backend_sha256=local_backend_sha256,
                    confirmed=confirmed,
                ) is not True:
                    raise ExecutionIntegrationError(
                        "Local runtime execution evidence rejected."
                    )

                verify_live_checkpoint(candidate)
                return

            verify_live_checkpoint(candidate)

            from installer.release_execution_evidence import (
                verify_release_execution_evidence,
            )

            verify_release_execution_evidence(
                live_preparation,
                release_capability,
                release_transaction_control,
            )

            from installer.release_preflight_evidence import (
                verify_release_preflight_evidence,
            )

            authenticated_preflight = (
                verify_release_preflight_evidence(
                    live_preparation,
                    release_capability,
                    release_transaction_control,
                    preflight=candidate,
                )
            )

            from installer.release_execution_policy import (
                verify_release_execution_prerequisites,
            )

            verify_release_execution_prerequisites(candidate)

            verify_live_checkpoint(candidate)

            verify_release_execution_evidence(
                live_preparation,
                release_capability,
                release_transaction_control,
            )

            repeated_preflight = (
                verify_release_preflight_evidence(
                    live_preparation,
                    release_capability,
                    release_transaction_control,
                    preflight=candidate,
                )
            )

            if repeated_preflight != authenticated_preflight:
                raise ExecutionIntegrationError(
                    "Authenticated preflight evidence changed."
                )

            raise ExecutionIntegrationError(
                "Production release execution capability unavailable."
            )

        verify_execution_checkpoint(preflight)

        # Never trust a previously supplied preflight alone.
        current = verify_installation_preflight(
            bootstrap_session,
            dependency_session,
        )

        if current != preflight:
            raise ExecutionIntegrationError(
                "Installation preflight changed."
            )

        verify_live_checkpoint(current)
        verify_execution_checkpoint(current)

        root = current.program_root

        if (
            not isinstance(root, Path)
            or not root.is_absolute()
            or root.resolve() != root
            or not root.is_dir()
        ):
            raise ExecutionIntegrationError(
                "Invalid installation program root."
            )

        bootstrap = current.bootstrap
        dependency_plan = dependency_session.plan

        phases = (
            (
                "offline_bootstrap",
                bootstrap.command,
                dict(bootstrap.bootstrap.execution_environment),
            ),
            (
                "offline_dependencies",
                dependency_plan.installation_command,
                dict(dependency_plan.execution_environment),
            ),
            (
                "dependency_check",
                dependency_plan.verification_command,
                dict(dependency_plan.execution_environment),
            ),
        )

        # Validate the entire command collection before
        # the first process can be invoked.
        interpreter = str(dependency_plan.interpreter)

        for phase, command, environment in phases:
            if (
                not isinstance(command, tuple)
                or not command
                or command[0] != interpreter
                or any(
                    not isinstance(argument, str)
                    or not argument
                    or "\x00" in argument
                    for argument in command
                )
                or environment.get("PIP_NO_INDEX") != "1"
                or environment.get("PIP_NO_CACHE_DIR") != "1"
            ):
                raise ExecutionIntegrationError(
                    "Unsafe installation command: " + phase
                )

        for phase, command, environment in phases[:2]:
            if (
                "--no-index" not in command
                or "--no-deps" not in command
            ):
                raise ExecutionIntegrationError(
                    "Offline installation flags missing."
                )

        if "--require-hashes" not in phases[1][1]:
            raise ExecutionIntegrationError(
                "Dependency hash enforcement missing."
            )

        completed = []

        from installer.transaction_integration import (
            _advance_live_execution_state,
        )

        persistent_started = False

        for phase, command, environment in phases:
            verify_live_checkpoint(current)
            verify_execution_checkpoint(current)

            if not persistent_started:
                _advance_live_execution_state(
                    live_preparation,
                    "execution_started",
                )

                persistent_started = True

                verify_live_checkpoint(current)
                verify_execution_checkpoint(current)

            if release_execution:
                result = _execute_bound_release_phase(
                    live_preparation,
                    release_capability,
                    release_transaction_control,
                    phase=phase,
                    timeout=timeout,
                )
            else:
                from installer.supervised_execution_adapter import (
                    execute_supervised_phase,
                )

                result = execute_supervised_phase(
                    live_preparation,
                    phase=phase,
                    expected_backend_sha256=local_backend_sha256,
                    timeout=timeout,
                    local_confirmed=confirmed,
                    local_runtime_result=local_runtime_result,
                )

            if (
                type(result.returncode) is not int
                or result.returncode != 0
            ):
                raise ExecutionIntegrationError(
                    "Installation process failed: " + phase
                )

            verify_live_checkpoint(current)
            verify_execution_checkpoint(current)

            completed.append(phase)

        verify_live_checkpoint(current)
        verify_execution_checkpoint(current)

        if not release_execution:
            if _capture_activation_script_digests(
                preflight.program_root / '.venv'
            ) != activation_script_digests:
                raise ExecutionIntegrationError(
                    'Activation scripts changed during installation.'
                )

        postcheck = verify_installation_postcheck(
            current,
            wheels,
        )

        if (
            not isinstance(postcheck, InstallationPostcheck)
            or postcheck.program_root != root
            or postcheck.dependency_lock_sha256
                != current.dependency_lock_sha256
            or postcheck.package_inventory_verified is not True
            or postcheck.unchanged_wheel_files_verified is not True
            or postcheck.site_packages_paths_verified is not True
        ):
            raise ExecutionIntegrationError(
                "Installation postcheck failed."
            )

        if not release_execution:
            postcheck = _bind_completed_phase_evidence(
                postcheck,
                tuple(completed),
            )

        completed.append("installation_postcheck")

        execution_result = ExecutionIntegrationResult(
            program_root=root,
            completed_phases=tuple(completed),
            postcheck=postcheck,
            activation_script_digests=activation_script_digests,
        )

        _validate_execution_postcheck_binding(
            execution_result,
            current,
            root,
        )

        verify_live_checkpoint(current)
        verify_execution_checkpoint(current)

        _register_live_execution_result(
            live_preparation,
            execution_result,
        )

        _advance_live_execution_state(
            live_preparation,
            "execution_verified",
        )

        verify_live_checkpoint(current)

        return execution_result

    finally:
        _LOCAL_RUNTIME_EVIDENCE_CONTEXT.reset(
            evidence_context_token
        )


def validate_execution_result_binding(
    result,
    preflight,
    layout,
):
    """Validate structural bindings without granting authority."""

    from app.core.installation_layout import InstallationLayout

    if type(layout) is not InstallationLayout:
        raise ExecutionIntegrationError(
            "Exact installation layout required."
        )

    return _validate_execution_postcheck_binding(
        result,
        preflight,
        layout.program_root,
    )


def _validate_execution_postcheck_binding(
    result,
    preflight,
    root,
):
    """Validate the result inside the execution entry point.

    This is not an independent proof of process execution.
    No authorization is granted by this check.
    """

    if type(result) is not ExecutionIntegrationResult:
        raise ExecutionIntegrationError(
            "Exact execution result required."
        )

    if type(preflight) is not InstallationPreflight:
        raise ExecutionIntegrationError(
            "Exact installation preflight required."
        )

    if (
        result.program_root != root
        or preflight.program_root != root
    ):
        raise ExecutionIntegrationError(
            "Execution program root mismatch."
        )

    if result.execution_performed is not True:
        raise ExecutionIntegrationError(
            "Execution result incomplete."
        )

    if result.completed_phases != (
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
        "installation_postcheck",
    ):
        raise ExecutionIntegrationError(
            "Execution phase sequence mismatch."
        )

    postcheck = result.postcheck

    if type(postcheck) is not InstallationPostcheck:
        raise ExecutionIntegrationError(
            "Exact installation postcheck required."
        )

    if (
        postcheck.program_root != root
        or postcheck.environment_root != root / ".venv"
    ):
        raise ExecutionIntegrationError(
            "Execution postcheck root mismatch."
        )

    digest = preflight.dependency_lock_sha256

    if (
        type(digest) is not str
        or len(digest) != 64
        or any(c not in "0123456789abcdef" for c in digest)
        or digest == "0" * 64
        or postcheck.dependency_lock_sha256 != digest
    ):
        raise ExecutionIntegrationError(
            "Execution dependency lock mismatch."
        )

    for field in (
        "package_inventory_verified",
        "unchanged_wheel_files_verified",
        "site_packages_paths_verified",
    ):
        if getattr(postcheck, field) is not True:
            raise ExecutionIntegrationError(
                "Incomplete execution postcheck: " + field
            )

    for item in (result, postcheck):
        for field in (
            "installation_complete",
            "startup_authorized",
            "production_authorized",
        ):
            if getattr(item, field) is not False:
                raise ExecutionIntegrationError(
                    "Unsupported execution authorization."
                )

    return result


def _private_snapshot_directory_identity(path):
    """Inspect a private snapshot directory without modifying it."""

    import os
    import stat

    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or path.resolve() != path
    ):
        raise ExecutionIntegrationError(
            "Noncanonical snapshot directory."
        )

    try:
        info = path.lstat()

        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise ExecutionIntegrationError(
                "Unsafe private snapshot directory."
            )

        flags = (
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC
        )

        fd = os.open(path, flags)

        def identity(value):
            return (
                value.st_dev,
                value.st_ino,
                value.st_uid,
                value.st_gid,
                value.st_mode,
                value.st_mtime_ns,
                value.st_ctime_ns,
            )

        try:
            expected = identity(info)

            if (
                identity(os.fstat(fd)) != expected
                or identity(path.lstat()) != expected
                or path.resolve() != path
            ):
                raise ExecutionIntegrationError(
                    "Snapshot directory changed."
                )

            return expected

        finally:
            os.close(fd)

    except OSError as exc:
        raise ExecutionIntegrationError(
            "Private snapshot directory unavailable."
        ) from exc


def _verify_private_snapshot_directory(path, expected):
    """Require the original private snapshot directory identity."""

    if (
        type(expected) is not tuple
        or len(expected) != 7
        or any(type(value) is not int for value in expected)
    ):
        raise ExecutionIntegrationError(
            "Invalid snapshot directory evidence."
        )

    if _private_snapshot_directory_identity(path) != expected:
        raise ExecutionIntegrationError(
            "Private snapshot directory identity changed."
        )

    return expected


def _snapshot_file_identity(path, expected_digest):
    """Verify a private snapshot file against its original digest."""

    import hashlib
    import hmac
    import os
    import stat

    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or path.resolve() != path
    ):
        raise ExecutionIntegrationError(
            "Noncanonical snapshot file."
        )

    if (
        type(expected_digest) is not str
        or len(expected_digest) != 64
        or expected_digest == "0" * 64
        or any(
            c not in "0123456789abcdef"
            for c in expected_digest
        )
    ):
        raise ExecutionIntegrationError(
            "Invalid snapshot digest."
        )

    def identity(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_uid,
            info.st_gid,
            info.st_mode,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    try:
        before = path.lstat()

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or before.st_nlink != 1
            or before.st_mode & 0o022
        ):
            raise ExecutionIntegrationError(
                "Unsafe snapshot file."
            )

        fd = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

        try:
            expected = identity(before)

            if identity(os.fstat(fd)) != expected:
                raise ExecutionIntegrationError(
                    "Snapshot file changed before reading."
                )

            digest = hashlib.sha256()
            total = 0

            while True:
                block = os.read(fd, 1024 * 1024)

                if not block:
                    break

                total += len(block)

                if total > before.st_size:
                    raise ExecutionIntegrationError(
                        "Snapshot file grew during reading."
                    )

                digest.update(block)

            if (
                total != before.st_size
                or identity(os.fstat(fd)) != expected
                or identity(path.lstat()) != expected
                or path.resolve() != path
            ):
                raise ExecutionIntegrationError(
                    "Snapshot file changed during reading."
                )

            if not hmac.compare_digest(
                digest.hexdigest(),
                expected_digest,
            ):
                raise ExecutionIntegrationError(
                    "Snapshot file digest mismatch."
                )

            return expected

        finally:
            os.close(fd)

    except OSError as exc:
        raise ExecutionIntegrationError(
            "Snapshot file unavailable."
        ) from exc


def _verify_snapshot_file(
    path,
    expected_digest,
    expected_identity,
):
    """Require both original content and original file identity."""

    if (
        type(expected_identity) is not tuple
        or len(expected_identity) != 9
        or any(
            type(value) is not int
            for value in expected_identity
        )
    ):
        raise ExecutionIntegrationError(
            "Invalid snapshot file evidence."
        )

    actual = _snapshot_file_identity(
        path,
        expected_digest,
    )

    if actual != expected_identity:
        raise ExecutionIntegrationError(
            "Snapshot file identity changed."
        )

    return actual


def _execution_snapshot_inputs(bootstrap, dependency):
    """Derive expected files from the original prepared sessions."""

    from installer.bootstrap_session import (
        PreparedBootstrapSession,
    )
    from installer.installation_session import (
        PreparedInstallationSession,
    )
    from installer.installation_preflight import (
        _validate_sessions,
    )

    if (
        type(bootstrap) is not PreparedBootstrapSession
        or type(dependency) is not PreparedInstallationSession
    ):
        raise ExecutionIntegrationError(
            "Exact prepared snapshot sessions required."
        )

    _validate_sessions(bootstrap, dependency)

    bootstrap_hashes = {
        wheel.path.name: wheel.sha256
        for wheel in bootstrap.payload.inventory.wheels
    }

    dependency_hashes = {
        wheel.filename: wheel.sha256
        for wheel in dependency.plan.packages.storage.wheels
    }

    if (
        not bootstrap_hashes
        or not dependency_hashes
        or len(bootstrap_hashes)
            != len(bootstrap.payload.inventory.wheels)
        or len(dependency_hashes)
            != len(dependency.plan.packages.storage.wheels)
    ):
        raise ExecutionIntegrationError(
            "Invalid snapshot wheel inventory."
        )

    # Bind every private directory between the session
    # root and its snapshot files. A wheel directory may
    # also be the session root itself.

    directories = []

    def bind_directory(root, directory):

        for candidate in (root, directory):
            if (
                not isinstance(candidate, Path)
                or not candidate.is_absolute()
                or candidate.resolve() != candidate
            ):
                raise ExecutionIntegrationError(
                    "Noncanonical private snapshot layout."
                )

        if (
            directory != root
            and root not in directory.parents
        ):
            raise ExecutionIntegrationError(
                "Snapshot outside private session root."
            )

        chain = [directory]

        while chain[-1] != root:
            chain.append(chain[-1].parent)

        for candidate in reversed(chain):
            if candidate not in directories:
                directories.append(candidate)

    bind_directory(
        bootstrap.root,
        bootstrap.wheel_root,
    )

    bind_directory(
        dependency.root,
        dependency.wheel_root,
    )

    bind_directory(
        dependency.root,
        dependency.lock_path.parent,
    )

    directories = tuple(directories)

    files = []

    for root, hashes in (
        (bootstrap.wheel_root, bootstrap_hashes),
        (dependency.wheel_root, dependency_hashes),
    ):
        for name, digest in sorted(hashes.items()):
            if (
                type(name) is not str
                or Path(name).name != name
                or not name.endswith(".whl")
            ):
                raise ExecutionIntegrationError(
                    "Invalid snapshot wheel filename."
                )

            files.append((root / name, digest))

    files.append((
        dependency.lock_path,
        dependency.lock_sha256,
    ))

    if len({file for file, _ in files}) != len(files):
        raise ExecutionIntegrationError(
            "Overlapping snapshot files."
        )

    return directories, tuple(files)


def _verify_existing_snapshot_contents(
    bootstrap,
    dependency,
):
    """Reuse the existing semantic and cryptographic verifiers."""

    from installer.bootstrap_payload import (
        verify_bootstrap_snapshot,
    )
    from installer.installation_preflight import (
        _verify_dependency_snapshot,
    )

    hashes = {
        wheel.path.name: wheel.sha256
        for wheel in bootstrap.payload.inventory.wheels
    }

    payload = verify_bootstrap_snapshot(
        bootstrap.wheel_root,
        hashes,
    )

    if payload != bootstrap.payload:
        raise ExecutionIntegrationError(
            "Bootstrap payload changed."
        )

    packages = _verify_dependency_snapshot(dependency)

    if packages != dependency.plan.packages:
        raise ExecutionIntegrationError(
            "Dependency package snapshot changed."
        )


def _capture_execution_snapshot_binding(
    bootstrap,
    dependency,
):
    """Capture the original private snapshot identities.

    This is preparation evidence, not execution authority.
    """

    try:
        directories, files = _execution_snapshot_inputs(
            bootstrap,
            dependency,
        )

        directory_evidence = tuple(
            (
                directory,
                _private_snapshot_directory_identity(
                    directory
                ),
            )
            for directory in directories
        )

        file_evidence = tuple(
            (
                file,
                digest,
                _snapshot_file_identity(file, digest),
            )
            for file, digest in files
        )

        evidence = (
            bootstrap,
            dependency,
            directory_evidence,
            file_evidence,
        )

        _verify_execution_snapshot_binding(
            bootstrap,
            dependency,
            evidence,
        )

        return evidence

    except ExecutionIntegrationError:
        raise

    except (ValueError, OSError) as exc:
        raise ExecutionIntegrationError(
            "Snapshot binding capture failed."
        ) from exc


def _verify_execution_snapshot_binding(
    bootstrap,
    dependency,
    evidence,
):
    """Reverify the original sessions without recapturing evidence."""

    if (
        type(evidence) is not tuple
        or len(evidence) != 4
        or evidence[0] is not bootstrap
        or evidence[1] is not dependency
        or type(evidence[2]) is not tuple
        or type(evidence[3]) is not tuple
    ):
        raise ExecutionIntegrationError(
            "Original snapshot binding required."
        )

    try:
        directories, files = _execution_snapshot_inputs(
            bootstrap,
            dependency,
        )

        directory_evidence = evidence[2]
        file_evidence = evidence[3]

        if (
            len(directory_evidence) != len(directories)
            or len(file_evidence) != len(files)
            or any(
                type(item) is not tuple or len(item) != 2
                for item in directory_evidence
            )
            or any(
                type(item) is not tuple or len(item) != 3
                for item in file_evidence
            )
        ):
            raise ExecutionIntegrationError(
                "Invalid snapshot binding structure."
            )

        if (
            tuple(item[0] for item in directory_evidence)
            != directories
            or tuple(
                (item[0], item[1])
                for item in file_evidence
            ) != files
        ):
            raise ExecutionIntegrationError(
                "Snapshot binding inputs changed."
            )

        def checkpoint():
            for directory, identity in directory_evidence:
                _verify_private_snapshot_directory(
                    directory,
                    identity,
                )

            for file, digest, identity in file_evidence:
                _verify_snapshot_file(
                    file,
                    digest,
                    identity,
                )

            for directory, identity in directory_evidence:
                _verify_private_snapshot_directory(
                    directory,
                    identity,
                )

        checkpoint()

        _verify_existing_snapshot_contents(
            bootstrap,
            dependency,
        )

        checkpoint()

        return evidence

    except ExecutionIntegrationError:
        raise

    except (ValueError, OSError) as exc:
        raise ExecutionIntegrationError(
            "Snapshot binding verification failed."
        ) from exc


def _verify_execution_runtime_reservation(
    runtime_root,
    reservation,
):
    """Require an active registered runtime reservation."""

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservation,
        SharedRuntimeReservationError,
    )

    if (
        not isinstance(runtime_root, Path)
        or not runtime_root.is_absolute()
        or runtime_root == Path("/")
        or runtime_root.resolve() != runtime_root
    ):
        raise ExecutionIntegrationError(
            "Canonical runtime root required."
        )

    if type(reservation) is not SharedRuntimeReservation:
        raise ExecutionIntegrationError(
            "Exact shared runtime reservation required."
        )

    try:
        reservation.verify(runtime_root)

    except SharedRuntimeReservationError as exc:
        raise ExecutionIntegrationError(
            "Active runtime reservation required."
        ) from exc


def _capture_reserved_execution_binding(
    bootstrap,
    dependency,
    runtime_root,
    reservation,
):
    """Bind private snapshots to an existing runtime reservation.

    This evidence does not authorize installation execution.
    """

    _verify_execution_runtime_reservation(
        runtime_root,
        reservation,
    )

    snapshots = _capture_execution_snapshot_binding(
        bootstrap,
        dependency,
    )

    _verify_execution_runtime_reservation(
        runtime_root,
        reservation,
    )

    evidence = (
        runtime_root,
        reservation,
        snapshots,
    )

    return _verify_reserved_execution_binding(
        bootstrap,
        dependency,
        runtime_root,
        reservation,
        evidence,
    )


def _verify_reserved_execution_binding(
    bootstrap,
    dependency,
    runtime_root,
    reservation,
    evidence,
):
    """Verify the original reservation and original snapshots."""

    if (
        type(evidence) is not tuple
        or len(evidence) != 3
        or evidence[0] != runtime_root
        or evidence[1] is not reservation
    ):
        raise ExecutionIntegrationError(
            "Original reserved execution binding required."
        )

    _verify_execution_runtime_reservation(
        runtime_root,
        reservation,
    )

    _verify_live_interpreter_integrity(bootstrap)

    snapshots = _verify_execution_snapshot_binding(
        bootstrap,
        dependency,
        evidence[2],
    )

    if snapshots is not evidence[2]:
        raise ExecutionIntegrationError(
            "Original snapshot evidence required."
        )

    _verify_execution_runtime_reservation(
        runtime_root,
        reservation,
    )

    _verify_live_interpreter_integrity(bootstrap)

    return evidence


from contextlib import contextmanager as _execution_contextmanager


@_execution_contextmanager
def _protected_installation_preparation(
    control_root,
    runtime_root,
    bootstrap,
    dependency,
    *,
    confirmed=False,
):
    """Hold one preparation transaction and runtime reservation.

    This context verifies preparation evidence only.
    It does not authorize installation processes.
    """

    import os
    import threading

    from installer.installation_transaction import (
        InstallationTransactionError,
        preparation_transaction,
    )

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
        shared_runtime_reservation,
    )

    if confirmed is not True:
        raise ExecutionIntegrationError(
            "Explicit preparation confirmation required."
        )

    for root in (control_root, runtime_root):
        if (
            not isinstance(root, Path)
            or not root.is_absolute()
            or root == Path("/")
            or root.resolve() != root
            or not root.is_dir()
        ):
            raise ExecutionIntegrationError(
                "Canonical preparation directory required."
            )

    if (
        control_root == runtime_root
        or control_root in runtime_root.parents
        or runtime_root in control_root.parents
    ):
        raise ExecutionIntegrationError(
            "Overlapping preparation directories."
        )

    owner = (os.getpid(), threading.get_ident())
    active = False

    try:
        with preparation_transaction(
            control_root,
            "install",
        ) as transaction:

            with shared_runtime_reservation(
                runtime_root
            ) as reservation:

                preflight = verify_installation_preflight(
                    bootstrap,
                    dependency,
                )

                if (
                    type(preflight) is not InstallationPreflight
                    or preflight.shared_environment_verified
                        is not True
                    or preflight.dependency_snapshot_verified
                        is not True
                    or preflight.combined_destinations_verified
                        is not True
                    or preflight.execution_performed
                        is not False
                ):
                    raise ExecutionIntegrationError(
                        "Verified preparation required."
                    )

                program_root = preflight.program_root

                if (
                    not isinstance(program_root, Path)
                    or not program_root.is_absolute()
                    or program_root.resolve() != program_root
                    or not program_root.is_dir()
                ):
                    raise ExecutionIntegrationError(
                        "Canonical program root required."
                    )

                for root in (control_root, runtime_root):
                    if (
                        root == program_root
                        or root in program_root.parents
                        or program_root in root.parents
                    ):
                        raise ExecutionIntegrationError(
                            "Overlapping program directory."
                        )

                program_info = program_root.lstat()

                program_identity = (
                    program_info.st_dev,
                    program_info.st_ino,
                    program_info.st_uid,
                    program_info.st_gid,
                    program_info.st_mode,
                )

                expected = transaction.transition(
                    "preflight_verified"
                )

                transaction.verify_identity(
                    control_root,
                    expected,
                )

                binding = _capture_reserved_execution_binding(
                    bootstrap,
                    dependency,
                    runtime_root,
                    reservation,
                )

                def verify():
                    if (
                        active is not True
                        or owner != (
                            os.getpid(),
                            threading.get_ident(),
                        )
                    ):
                        raise ExecutionIntegrationError(
                            "Original live preparation context required."
                        )

                    def checkpoint():
                        transaction.verify_identity(
                            control_root,
                            expected,
                        )

                        info = program_root.lstat()

                        if (
                            program_root.resolve() != program_root
                            or (
                                info.st_dev,
                                info.st_ino,
                                info.st_uid,
                                info.st_gid,
                                info.st_mode,
                            ) != program_identity
                        ):
                            raise ExecutionIntegrationError(
                                "Program directory identity changed."
                            )

                    try:
                        checkpoint()

                        result = _verify_reserved_execution_binding(
                            bootstrap,
                            dependency,
                            runtime_root,
                            reservation,
                            binding,
                        )

                        if result is not binding:
                            raise ExecutionIntegrationError(
                                "Original reserved binding required."
                            )

                        checkpoint()

                        return preflight

                    except (
                        InstallationTransactionError,
                        SharedRuntimeReservationError,
                        OSError,
                    ) as exc:
                        raise ExecutionIntegrationError(
                            "Protected preparation verification failed."
                        ) from exc

                active = True

                try:
                    verify()

                    yield preflight, verify

                    verify()

                    final = verify_installation_preflight(
                        bootstrap,
                        dependency,
                    )

                    if final != preflight:
                        raise ExecutionIntegrationError(
                            "Preparation changed before completion."
                        )

                    verify()

                    transaction.transition(
                        "preparation_complete"
                    )

                finally:
                    active = False

    except (
        InstallationTransactionError,
        SharedRuntimeReservationError,
        OSError,
    ) as exc:
        raise ExecutionIntegrationError(
            "Protected installation preparation failed."
        ) from exc


def _require_live_execution_preparation(
    preparation,
    preflight,
    bootstrap_session,
    dependency_session,
):
    """Require original controller-owned live execution evidence.

    This is an additional verification requirement.
    It cannot grant production execution authorization.
    """

    from installer.transaction_integration import (
        TransactionIntegrationError,
        verify_live_preparation,
    )

    try:
        actual = verify_live_preparation(preparation)

        if (
            actual is not preparation
            or actual.preflight is not preflight
            or actual.bootstrap_session is not bootstrap_session
            or actual.dependency_session is not dependency_session
        ):
            raise ExecutionIntegrationError(
                "Original execution preparation binding required."
            )

    except TransactionIntegrationError as exc:
        raise ExecutionIntegrationError(
            "Live execution preparation unavailable."
        ) from exc

    return actual


# Process-local execution provenance.
# This registry is not persistent installation authorization.

_LIVE_EXECUTION_RESULTS = {}


def _register_live_execution_result(preparation, result):
    """Bind an execution result to its original live preparation."""

    _require_live_execution_preparation(
        preparation,
        preparation.preflight,
        preparation.bootstrap_session,
        preparation.dependency_session,
    )

    _validate_execution_postcheck_binding(
        result,
        preparation.preflight,
        preparation.preflight.program_root,
    )

    key = id(preparation)

    if key in _LIVE_EXECUTION_RESULTS:
        raise ExecutionIntegrationError(
            "Execution result already registered."
        )

    _LIVE_EXECUTION_RESULTS[key] = (
        preparation,
        result,
    )


def require_live_execution_result(preparation, result):
    """Require the original registered result and active preparation."""

    from installer.transaction_integration import (
        VerifiedPreparation,
    )

    if type(preparation) is not VerifiedPreparation:
        raise ExecutionIntegrationError(
            "Original execution preparation required."
        )

    if type(result) is not ExecutionIntegrationResult:
        raise ExecutionIntegrationError(
            "Exact execution result required."
        )

    _require_live_execution_preparation(
        preparation,
        preparation.preflight,
        preparation.bootstrap_session,
        preparation.dependency_session,
    )

    key = id(preparation)
    entry = _LIVE_EXECUTION_RESULTS.get(key)

    if (
        entry is None
        or entry[0] is not preparation
        or entry[1] is not result
    ):
        raise ExecutionIntegrationError(
            "Original registered execution result required."
        )

    _validate_execution_postcheck_binding(
        result,
        preparation.preflight,
        preparation.preflight.program_root,
    )

    if _LIVE_EXECUTION_RESULTS.get(key) is not entry:
        raise ExecutionIntegrationError(
            "Execution result registration changed."
        )

    return result


def _discard_live_execution_result(preparation):
    """Remove only the entry belonging to the original preparation."""

    key = id(preparation)
    entry = _LIVE_EXECUTION_RESULTS.get(key)

    if entry is not None and entry[0] is preparation:
        del _LIVE_EXECUTION_RESULTS[key]


# One execution attempt per original live preparation.
# Failed attempts remain claimed until controller cleanup.

_LIVE_EXECUTION_ATTEMPTS = {}


def _claim_live_execution_attempt(preparation):
    from installer.transaction_integration import (
        VerifiedPreparation,
    )

    if type(preparation) is not VerifiedPreparation:
        raise ExecutionIntegrationError(
            "Original execution preparation required."
        )

    key = id(preparation)

    if key in _LIVE_EXECUTION_ATTEMPTS:
        raise ExecutionIntegrationError(
            "Execution attempt already claimed."
        )

    _LIVE_EXECUTION_ATTEMPTS[key] = preparation


def _discard_live_execution_attempt(preparation):
    key = id(preparation)

    if _LIVE_EXECUTION_ATTEMPTS.get(key) is preparation:
        del _LIVE_EXECUTION_ATTEMPTS[key]


def _require_execution_attempt_complete(preparation):
    """Reject incomplete execution before preparation completion."""

    _require_live_execution_preparation(
        preparation,
        preparation.preflight,
        preparation.bootstrap_session,
        preparation.dependency_session,
    )

    key = id(preparation)

    attempt = _LIVE_EXECUTION_ATTEMPTS.get(key)
    entry = _LIVE_EXECUTION_RESULTS.get(key)

    if attempt is None:
        if entry is not None:
            raise ExecutionIntegrationError(
                "Execution result without claimed attempt."
            )

        return

    if attempt is not preparation:
        raise ExecutionIntegrationError(
            "Original execution attempt required."
        )

    if (
        entry is None
        or entry[0] is not preparation
    ):
        raise ExecutionIntegrationError(
            "Incomplete execution attempt prevents completion."
        )

    require_live_execution_result(
        preparation,
        entry[1],
    )




def _verify_completed_execution(preparation):
    """Recheck installed contents while original snapshots remain live."""

    from installer.wheel_storage import (
        VerifiedWheel,
        parse_wheel_filename,
    )

    import hashlib

    _require_execution_attempt_complete(preparation)

    key = id(preparation)

    entry = _LIVE_EXECUTION_RESULTS.get(key)

    if (
        entry is None
        or entry[0] is not preparation
        or _LIVE_EXECUTION_ATTEMPTS.get(key) is not preparation
    ):
        raise ExecutionIntegrationError(
            "Completed execution registration required."
        )

    result = require_live_execution_result(
        preparation,
        entry[1],
    )

    bootstrap = preparation.bootstrap_session
    dependencies = preparation.dependency_session

    sources = tuple(
        (
            bootstrap.wheel_root / item.path.name,
            item.sha256,
        )
        for item in bootstrap.payload.inventory.wheels
    ) + tuple(
        (
            dependencies.wheel_root / item.filename,
            item.sha256,
        )
        for item in dependencies.plan.packages.storage.wheels
    )

    if not sources or len(sources) > 512:
        raise ExecutionIntegrationError(
            "Invalid final execution wheel collection."
        )

    wheels = []

    for path, expected_digest in sources:

        actual_digest = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()

        if actual_digest != expected_digest:
            raise ExecutionIntegrationError(
                "Final execution wheel digest mismatch."
            )

        wheels.append(
            (
                path,
                VerifiedWheel(
                    filename=path.name,
                    identity=parse_wheel_filename(path.name),
                    size=path.stat().st_size,
                    sha256=actual_digest,
                ),
            )
        )

    wheels = tuple(wheels)

    expected_identities = {
        (item.filename, item.sha256)
        for item in preparation.preflight.inventory.wheels
    }

    actual_identities = {
        (wheel.filename, wheel.sha256)
        for path, wheel in wheels
    }

    if (
        actual_identities != expected_identities
        or len(wheels) != len(expected_identities)
    ):
        raise ExecutionIntegrationError(
            "Final execution wheel inventory mismatch."
        )

    require_live_execution_result(
        preparation,
        result,
    )

    _verify_completed_activation_scripts(
        preparation,
        result,
    )

    final = verify_installation_postcheck(
        preparation.preflight,
        wheels,
    )

    if result.activation_script_digests is not None:
        final = _bind_completed_phase_evidence(
            final,
            result.completed_phases[:-1],
        )

    if (
        type(final) is not InstallationPostcheck
        or final != result.postcheck
    ):
        raise ExecutionIntegrationError(
            "Installed environment changed before completion."
        )

    require_live_execution_result(
        preparation,
        result,
    )

    if _LIVE_EXECUTION_RESULTS.get(key) is not entry:
        raise ExecutionIntegrationError(
            "Final execution registration changed."
        )

    return result


def _verify_live_interpreter_integrity(bootstrap):
    """Revalidate the original interpreter without executing it."""

    from installer.bootstrap_session import (
        PreparedBootstrapSession,
    )

    from installer.bootstrap_security import (
        VerifiedBootstrapEnvironment,
        BootstrapSecurityError,
        measure_base_interpreter,
    )

    from installer.python_environment_verification import (
        verify_python_environment,
    )

    from pathlib import Path
    import stat

    if type(bootstrap) is not PreparedBootstrapSession:
        raise ExecutionIntegrationError(
            "Exact bootstrap session required."
        )

    original = bootstrap.environment

    if type(original) is not VerifiedBootstrapEnvironment:
        raise ExecutionIntegrationError(
            "Exact bootstrap environment required."
        )

    expected_digest = original.interpreter_sha256

    if (
        original.interpreter_integrity_measured is not True
        or type(expected_digest) is not str
        or len(expected_digest) != 64
        or any(
            char not in "0123456789abcdef"
            for char in expected_digest
        )
        or expected_digest == "0" * 64
    ):
        raise ExecutionIntegrationError(
            "Original interpreter digest required."
        )

    program = original.program_root
    root = original.environment_root
    interpreter = original.interpreter
    base = original.base_python

    if (
        not isinstance(program, Path)
        or not isinstance(root, Path)
        or not isinstance(interpreter, Path)
        or not isinstance(base, Path)
        or not program.is_absolute()
        or program == Path("/")
        or root != program / ".venv"
        or interpreter != root / "bin" / "python"
        or not base.is_absolute()
    ):
        raise ExecutionIntegrationError(
            "Original interpreter path binding required."
        )

    def checkpoint():

        if (
            program.resolve(strict=True) != program
            or root.resolve(strict=True) != root
            or interpreter.parent.resolve(strict=True)
                != interpreter.parent
            or base.resolve(strict=True) != base
        ):
            raise ExecutionIntegrationError(
                "Live interpreter path changed."
            )

        info = interpreter.lstat()

        if (
            not stat.S_ISLNK(info.st_mode)
            or info.st_nlink != 1
            or interpreter.resolve(strict=True) != base
        ):
            raise ExecutionIntegrationError(
                "Live interpreter link changed."
            )

        environment = verify_python_environment(
            program
        )

        if (
            environment.structure_verified is not True
            or environment.environment_root != root
            or environment.interpreter != interpreter
            or environment.base_python != base
            or environment.version != original.python_version
        ):
            raise ExecutionIntegrationError(
                "Live interpreter environment changed."
            )

        return (
            info.st_dev,
            info.st_ino,
            info.st_uid,
            info.st_gid,
            info.st_mode,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    try:

        before = checkpoint()

        if measure_base_interpreter(base) != expected_digest:
            raise ExecutionIntegrationError(
                "Live interpreter SHA256 mismatch."
            )

        if checkpoint() != before:
            raise ExecutionIntegrationError(
                "Live interpreter changed during verification."
            )

    except ExecutionIntegrationError:
        raise

    except (
        BootstrapSecurityError,
        OSError,
        RuntimeError,
        ValueError,
    ) as exc:

        raise ExecutionIntegrationError(
            "Live interpreter verification failed."
        ) from exc

    return expected_digest



def _select_release_execution(
    capability,
    transaction_control,
):
    """Select a complete release binding without granting authority."""

    if capability is None and transaction_control is None:
        return False

    if capability is None or transaction_control is None:
        raise ExecutionIntegrationError(
            "Complete release execution binding required."
        )

    return True


def _execute_bound_release_phase(
    preparation,
    capability,
    transaction_control,
    *,
    phase,
    timeout,
):
    """Forward exclusively to the protected release supervisor."""

    from installer.release_supervisor_adapter import (
        execute_release_supervised_phase,
    )
    from installer.process_execution import (
        ProcessExecutionResult,
    )

    if not _select_release_execution(
        capability,
        transaction_control,
    ):
        raise ExecutionIntegrationError(
            "Original release execution binding required."
        )

    result = execute_release_supervised_phase(
        preparation,
        capability,
        transaction_control,
        phase=phase,
        timeout=timeout,
    )

    if (
        type(result) is not ProcessExecutionResult
        or type(result.returncode) is not int
        or result.returncode != 0
    ):
        raise ExecutionIntegrationError(
            "Successful release execution required."
        )

    return result


def _verify_completed_reserved_execution_binding(
    bootstrap,
    dependency,
    runtime_root,
    reservation,
    evidence,
    *,
    preparation,
    capability,
    process_reservation,
    persisted,
):
    """Verify preparation evidence during an exclusive completion.

    Evidence only. No execution, publication, recovery,
    maintenance or journal removal is authorized.
    """

    from installer.shared_runtime_reservation import (
        _verify_installer_reservation_identity,
    )
    from installer.process_transaction_binding import (
        verify_installer_process_journal,
    )
    from installer.process_release_guard import (
        verify_exclusive_installer_completion,
    )

    if (
        type(evidence) is not tuple
        or len(evidence) != 3
        or evidence[0] != runtime_root
        or evidence[1] is not reservation
    ):
        raise ExecutionIntegrationError(
            "Original reserved execution binding required."
        )

    def verify_completion():
        root, owner = verify_installer_process_journal(
            preparation,
            capability,
            process_reservation,
        )

        if root != runtime_root or owner is not reservation:
            raise ExecutionIntegrationError(
                "Original installer reservation required."
            )

        completion = verify_exclusive_installer_completion(
            preparation,
            capability,
            process_reservation,
            persisted,
        )

        _verify_installer_reservation_identity(
            reservation,
            runtime_root,
        )

        return completion

    before = verify_completion()

    _verify_live_interpreter_integrity(bootstrap)

    snapshots = _verify_execution_snapshot_binding(
        bootstrap,
        dependency,
        evidence[2],
    )

    if snapshots is not evidence[2]:
        raise ExecutionIntegrationError(
            "Original snapshot evidence required."
        )

    _verify_installer_reservation_identity(
        reservation,
        runtime_root,
    )

    _verify_live_interpreter_integrity(bootstrap)

    after = verify_completion()

    if after != before:
        raise ExecutionIntegrationError(
            "Installer completion evidence changed."
        )

    return evidence


def _collect_local_runtime_evidence(
    preparation,
    *,
    expected_backend_sha256,
    timeout=300,
    confirmed=False,
    extended_diagnostics=False,
):
    """Collect runtime evidence inside the original transaction.

    Evidence only. No installation authority is granted.
    """
    from installer.process_supervisor_execution import (
        run_supervised_installer_process,
    )
    from installer.process_execution import (
        ProcessExecutionResult,
    )
    from installer.runtime_scheme_result import (
        prepare_runtime_scheme_result,
    )

    if type(extended_diagnostics) is not bool:
        raise ExecutionIntegrationError(
            "Invalid extended diagnostic selection."
        )

    preflight = preparation.preflight

    verify_local_execution_prerequisites(
        preparation,
        preflight,
        expected_backend_sha256=expected_backend_sha256,
        confirmed=confirmed,
    )

    if type(timeout) is not int or not 1 <= timeout <= 1800:
        raise ExecutionIntegrationError(
            "Invalid local runtime probe timeout."
        )

    host_namespaces = None

    if extended_diagnostics:
        import os

        host_namespaces = {
            name: os.readlink("/proc/self/ns/" + name)
            for name in (
                "user", "net", "pid", "mnt", "ipc", "uts"
            )
        }

    result = run_supervised_installer_process(
        preparation,
        phase="runtime_scheme_probe",
        expected_backend_sha256=expected_backend_sha256,
        timeout=timeout,
        **({'extended_diagnostics': True}
           if extended_diagnostics else {}),
    )

    if (
        type(result) is not ProcessExecutionResult
        or type(result.returncode) is not int
        or result.returncode != 0
        or result.runtime_scheme_evidence is None
    ):
        raise ExecutionIntegrationError(
            "Successful local runtime evidence required."
        )

    checked = prepare_runtime_scheme_result(
        result.runtime_scheme_evidence,
        result.runtime_scheme_sha256,
        preflight.bootstrap.targets,
    )

    if extended_diagnostics:
        import hashlib
        from dataclasses import replace

        payload = result.isolation_observations
        digest = result.isolation_observations_sha256

        if (
            type(payload) is not bytes
            or not 0 < len(payload) <= 262144
            or type(digest) is not str
            or hashlib.sha256(payload).hexdigest() != digest
        ):
            raise ExecutionIntegrationError(
                "Invalid isolation observation binding."
            )

        _evaluate_local_isolation_observations(
            payload,
            digest,
            host_namespaces=host_namespaces,
            environment_root=(
                result.runtime_scheme_evidence.environment_root
            ),
            package_directories=(
                preparation.bootstrap_session.root,
                preparation.dependency_session.root,
            ),
        )

        checked = replace(
            checked,
            isolation_observations=payload,
            isolation_observations_sha256=digest,
        )

    if checked != result:
        raise ExecutionIntegrationError(
            "Local runtime evidence mismatch."
        )

    verify_local_execution_prerequisites(
        preparation,
        preflight,
        expected_backend_sha256=expected_backend_sha256,
        confirmed=confirmed,
    )

    return result


def _evaluate_local_isolation_observations(
    payload,
    digest,
    *,
    host_namespaces,
    environment_root,
    package_directories,
):
    """Evaluate live observations without granting authority."""
    import hashlib
    import json
    from pathlib import PurePosixPath

    def require(condition, message):
        if not condition:
            raise ExecutionIntegrationError(message)

    require(
        type(payload) is bytes
        and 0 < len(payload) <= 262144
        and type(digest) is str
        and hashlib.sha256(payload).hexdigest() == digest,
        "Invalid isolation observation binding.",
    )

    observations = json.loads(payload)

    require(
        observations["evidence_only"] is True
        and all(
            observations[name] is False
            for name in (
                "filesystem_isolation_verified",
                "network_isolation_verified",
                "installation_authorized",
            )
        ),
        "Unexpected isolation authorization.",
    )

    names = {"user", "net", "pid", "mnt", "ipc", "uts"}

    require(
        set(host_namespaces) == names
        and set(observations["namespaces"]) == names,
        "Incomplete namespace observations.",
    )

    require(
        all(
            host_namespaces[name]
            != observations["namespaces"][name]
            for name in names
        ),
        "Namespace separation required.",
    )

    require(
        observations["network_interfaces"] == ["lo"],
        "Unexpected network interface.",
    )

    environment = str(environment_root)

    require(
        PurePosixPath(environment).is_absolute()
        and PurePosixPath(environment).name == ".venv",
        "Invalid environment root.",
    )

    require(
        type(package_directories) is tuple
        and len(package_directories) == 2,
        "Exact package directories required.",
    )

    package_paths = {
        str(directory)
        for directory in package_directories
    }

    require(
        len(package_paths) == 2
        and environment not in package_paths
        and all(
            PurePosixPath(name).is_absolute()
            and str(PurePosixPath(name)) == name
            and ".." not in PurePosixPath(name).parts
            and name != "/"
            for name in package_paths
        ),
        "Invalid package mount paths.",
    )

    mounts = {}

    for target, options, filesystem, superoptions in (
        observations["mounts"]
    ):
        require(
            type(target) is str
            and PurePosixPath(target).is_absolute()
            and str(PurePosixPath(target)) == target
            and ".." not in PurePosixPath(target).parts
            and chr(92) not in target,
            "Invalid mount target.",
        )

        require(
            target not in mounts,
            "Duplicate mount observation.",
        )

        require(
            not target.startswith("/mnt/")
            and target != "/mnt",
            "Unexpected Windows mount.",
        )

        require(
            ("ro" in options) != ("rw" in options),
            "Invalid mount access mode.",
        )

        mounts[target] = (set(options), filesystem)

    expected_types = {
        "/": "tmpfs",
        "/tmp": "tmpfs",
        "/dev": "tmpfs",
        "/proc": "proc",
        "/dev/pts": "devpts",
        "/tmp/speedy-supervisor.pyz": "tmpfs",
    }

    for target, filesystem in expected_types.items():
        require(
            target in mounts
            and mounts[target][1] == filesystem,
            "Unexpected isolation filesystem.",
        )

    require(
        environment in mounts
        and "rw" in mounts[environment][0],
        "Writable environment mount required.",
    )

    for target in (
        "/usr",
        "/tmp/speedy-supervisor.pyz",
    ):
        require(
            target in mounts
            and "ro" in mounts[target][0],
            "Read-only system mount required.",
        )

    certificate_target = "/etc/ssl/certs/ca-certificates.crt"

    require(
        certificate_target in mounts
        and {"ro", "nosuid", "nodev"}
            <= mounts[certificate_target][0],
        "Exact read-only certificate mount required.",
    )

    devices = {
        "/dev/null",
        "/dev/zero",
        "/dev/full",
        "/dev/random",
        "/dev/urandom",
        "/dev/tty",
    }

    for target in package_paths:
        require(
            target in mounts
            and {"ro", "nosuid", "nodev"}
                <= mounts[target][0],
            "Exact read-only package mount required.",
        )

    require(
        {"rw", "nosuid", "nodev"}
            <= mounts[environment][0],
        "Unsafe environment mount.",
    )

    require(
        devices <= mounts.keys(),
        "Incomplete isolated device mounts.",
    )

    for target, (options, filesystem) in mounts.items():
        if target == environment:
            continue

        if target in package_paths:
            continue

        if target in expected_types:
            mode = (
                "ro"
                if target == "/tmp/speedy-supervisor.pyz"
                else "rw"
            )

            require(
                mode in options and "nosuid" in options,
                "Unexpected isolation mount access.",
            )
            continue

        if target in devices:
            require(
                filesystem == "devtmpfs",
                "Unexpected device filesystem.",
            )
            continue

        if target == certificate_target:
            require(
                {"ro", "nosuid", "nodev"} <= options,
                "Unsafe certificate mount.",
            )
            continue

        if target == "/usr" or target.startswith("/usr/"):
            require(
                {"ro", "nosuid", "nodev"} <= options,
                "Unsafe system mount.",
            )
            continue

        raise ExecutionIntegrationError(
            "Unexpected host mount: " + target
        )

    return True


def _verify_bound_local_runtime_evidence(
    live_preparation,
    candidate,
    bootstrap_session,
    dependency_session,
    local_runtime_result,
    *,
    expected_backend_sha256,
    confirmed=False,
):
    """Revalidate local evidence without granting production authority."""

    _require_original_local_runtime_evidence(
        live_preparation,
        local_runtime_result,
    )
    if confirmed is not True:
        raise ExecutionIntegrationError(
            "Explicit local execution confirmation required."
        )

    _require_live_execution_preparation(
        live_preparation,
        candidate,
        bootstrap_session,
        dependency_session,
    )

    verify_local_execution_prerequisites(
        live_preparation,
        candidate,
        expected_backend_sha256=expected_backend_sha256,
        confirmed=confirmed,
    )

    from installer.offline_execution import (
        OfflineExecutionError,
    )

    if (
        local_runtime_result is None
        or local_runtime_result.returncode != 0
        or local_runtime_result.runtime_scheme_evidence is None
        or local_runtime_result.runtime_scheme_evidence
            .destination_paths_match is not True
        or type(
            local_runtime_result.isolation_observations
        ) is not bytes
        or not local_runtime_result.isolation_observations
        or type(
            local_runtime_result.isolation_observations_sha256
        ) is not str
    ):
        raise OfflineExecutionError(
            "Successful bound local runtime evidence required."
        )

    # Evaluate the original transaction-bound observations
    # instead of requiring authorization from static preflight.
    import os

    host_namespaces = {
        name: os.readlink("/proc/self/ns/" + name)
        for name in (
            "user", "net", "pid", "mnt", "ipc", "uts"
        )
    }

    if (
        local_runtime_result.runtime_scheme_evidence
            .environment_root
        != candidate.program_root / ".venv"
    ):
        raise OfflineExecutionError(
            "Local runtime environment mismatch."
        )

    if _evaluate_local_isolation_observations(
        local_runtime_result.isolation_observations,
        local_runtime_result.isolation_observations_sha256,
        host_namespaces=host_namespaces,
        environment_root=(
            candidate.program_root / ".venv"
        ),
        package_directories=(
            bootstrap_session.root,
            dependency_session.root,
        ),
    ) is not True:
        raise OfflineExecutionError(
            "Local isolation observations rejected."
        )

    _require_live_execution_preparation(
        live_preparation,
        candidate,
        bootstrap_session,
        dependency_session,
    )

    return True


from contextvars import ContextVar as _EvidenceContextVar

_LOCAL_RUNTIME_EVIDENCE_CONTEXT = _EvidenceContextVar(
    "speedy_local_runtime_evidence",
    default=None,
)


def _require_original_local_runtime_evidence(
    preparation,
    runtime_result,
):
    """Require the original result in the active execution context."""
    binding = _LOCAL_RUNTIME_EVIDENCE_CONTEXT.get()

    if (
        binding is None
        or binding[0] is not preparation
        or binding[1] is not runtime_result
        or runtime_result is None
    ):
        raise ExecutionIntegrationError(
            "Original active local runtime evidence required."
        )

    return True


def _require_local_completion_evidence(
    preparation,
    result,
    *,
    confirmed=False,
):
    """Require original live execution and complete local evidence."""
    from installer.installation_receipt import (
        require_complete_postcheck_evidence,
    )

    if confirmed is not True:
        raise ExecutionIntegrationError(
            "Explicit local completion confirmation required."
        )

    if require_live_execution_result(
        preparation,
        result,
    ) is not result:
        raise ExecutionIntegrationError(
            "Original local execution result required."
        )

    if type(result.activation_script_digests) is not tuple:
        raise ExecutionIntegrationError(
            "Local activation script evidence required."
        )

    _verify_completed_activation_scripts(
        preparation,
        result,
    )

    if _verify_completed_execution(
        preparation
    ) is not result:
        raise ExecutionIntegrationError(
            "Local execution completion mismatch."
        )

    postcheck = require_complete_postcheck_evidence(
        result.postcheck,
        local_installation=True,
    )

    if postcheck is not result.postcheck:
        raise ExecutionIntegrationError(
            "Original local postcheck required."
        )

    if require_live_execution_result(
        preparation,
        result,
    ) is not result:
        raise ExecutionIntegrationError(
            "Local execution registration changed."
        )

    return postcheck


def _capture_activation_script_digests(root):
    """Measure existing activation scripts without executing them."""
    import hashlib
    import os
    import stat

    binary = root / "bin"

    if (
        not root.is_absolute()
        or root.resolve() != root
        or binary.resolve() != binary
        or not binary.is_dir()
    ):
        raise ExecutionIntegrationError(
            "Unsafe activation script directory."
        )

    records = []

    for name in (
        "activate",
        "activate.csh",
        "activate.fish",
        "Activate.ps1",
    ):
        path = binary / name

        try:
            info = path.lstat()
        except FileNotFoundError:
            continue

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
            or not 0 < info.st_size <= 1024 * 1024
        ):
            raise ExecutionIntegrationError(
                "Unsafe activation script."
            )

        descriptor = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

        def identity(item):
            return (
                item.st_dev,
                item.st_ino,
                item.st_mode,
                item.st_uid,
                item.st_nlink,
                item.st_size,
                item.st_mtime_ns,
                item.st_ctime_ns,
            )

        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())

            if identity(before) != identity(info):
                raise ExecutionIntegrationError(
                    "Activation script identity changed."
                )

            content = stream.read(1024 * 1024 + 1)

            if (
                len(content) != before.st_size
                or identity(before)
                    != identity(os.fstat(stream.fileno()))
                or identity(before)
                    != identity(path.lstat())
            ):
                raise ExecutionIntegrationError(
                    "Activation script changed during measurement."
                )

        records.append((
            name,
            hashlib.sha256(content).hexdigest(),
            stat.S_IMODE(info.st_mode),
        ))

    return tuple(records)


def _verify_completed_activation_scripts(preparation, result):
    """Recheck activation scripts against recorded execution baseline."""

    expected = result.activation_script_digests

    if expected is None:
        return

    if type(expected) is not tuple:
        raise ExecutionIntegrationError(
            "Invalid activation script evidence."
        )

    actual = _capture_activation_script_digests(
        preparation.preflight.program_root / ".venv"
    )

    if actual != expected:
        raise ExecutionIntegrationError(
            "Activation scripts changed before completion."
        )


def _bind_completed_phase_evidence(postcheck, phases):
    """Bind successful phase sequence to verified postcheck.

    Internal evidence transformation only.
    Does not independently authenticate process execution.
    """
    from dataclasses import replace

    if type(postcheck) is not InstallationPostcheck:
        raise ExecutionIntegrationError(
            "Exact installation postcheck required."
        )

    if type(phases) is not tuple or phases != (
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    ):
        raise ExecutionIntegrationError(
            "Incomplete installation phase sequence."
        )

    for field in (
        "package_inventory_verified",
        "unchanged_wheel_files_verified",
        "site_packages_paths_verified",
        "complete_inventory_verified",
        "generated_scripts_verified",
    ):
        if getattr(postcheck, field) is not True:
            raise ExecutionIntegrationError(
                "Incomplete execution evidence: " + field
            )

    for field in (
        "execution_verified",
        "release_authentication_verified",
        "installation_complete",
        "startup_authorized",
        "production_authorized",
    ):
        if getattr(postcheck, field) is not False:
            raise ExecutionIntegrationError(
                "Unexpected execution evidence: " + field
            )

    return replace(
        postcheck,
        execution_verified=True,
    )
