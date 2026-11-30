"""Protected preparation of a non-executable installation session."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import fcntl
import hashlib
import hmac
import os
import stat
import tempfile

from installer.download_storage import (
    DownloadStorageError,
    _open_private_directory,
)

from installer.offline_installation import (
    OfflineInstallationError,
    OfflineInstallationPlan,
    plan_offline_installation,
)

from installer.wheel_storage import (
    MAX_WHEEL_BYTES,
)


from installer.package_verification import PackageVerificationError
from installer.python_dependencies import DependencyPlanningError
from installer.python_environment import PythonEnvironmentError


CHUNK_SIZE = 128 * 1024
SESSION_LOCK = ".installation-session.lock"


class InstallationSessionError(ValueError):
    """Unsafe or unavailable installation session."""


@dataclass(frozen=True)
class PreparedInstallationSession:
    root: Path
    wheel_root: Path
    lock_path: Path
    plan: OfflineInstallationPlan
    lock_sha256: str
    lock_materialized: bool = True
    wheel_snapshot_verified: bool = True
    installation_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _private_file(info):
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and info.st_nlink == 1
        and stat.S_IMODE(info.st_mode) == 0o600
    )


@contextmanager
def _session_lock(root):
    directory = _open_private_directory(root)
    descriptor = None

    try:
        descriptor = os.open(
            SESSION_LOCK,
            os.O_RDWR
            | os.O_CREAT
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory,
        )

        info = os.fstat(descriptor)

        if not _private_file(info) or info.st_size:
            raise InstallationSessionError(
                "Unsafe installation session lock."
            )

        try:
            fcntl.flock(
                descriptor,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

        except BlockingIOError as exc:
            raise InstallationSessionError(
                "Installation session already active."
            ) from exc

        current = os.stat(
            SESSION_LOCK,
            dir_fd=directory,
            follow_symlinks=False,
        )

        if _identity(info) != _identity(current):
            raise InstallationSessionError(
                "Installation session lock changed."
            )

        yield

    finally:
        if descriptor is not None:
            os.close(descriptor)

        os.close(directory)


def _copy_wheel(source_directory, destination, wheel):
    if (
        Path(wheel.filename).name != wheel.filename
        or not 0 < wheel.size <= MAX_WHEEL_BYTES
    ):
        raise InstallationSessionError(
            "Invalid wheel snapshot identity."
        )

    descriptor = os.open(
        wheel.filename,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=source_directory,
    )

    with os.fdopen(descriptor, "rb") as source:
        before = os.fstat(source.fileno())

        if (
            not _private_file(before)
            or before.st_size != wheel.size
        ):
            raise InstallationSessionError(
                "Unsafe source wheel."
            )

        target = destination / wheel.filename

        output = os.open(
            target,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
        )

        digest = hashlib.sha256()
        received = 0

        with os.fdopen(output, "wb") as stream:
            while True:
                chunk = source.read(CHUNK_SIZE)

                if not chunk:
                    break

                received += len(chunk)

                if received > wheel.size:
                    raise InstallationSessionError(
                        "Wheel snapshot size exceeded."
                    )

                digest.update(chunk)
                stream.write(chunk)

            stream.flush()
            os.fsync(stream.fileno())

        after = os.fstat(source.fileno())

        current = os.stat(
            wheel.filename,
            dir_fd=source_directory,
            follow_symlinks=False,
        )

        if (
            _identity(before) != _identity(after)
            or _identity(after) != _identity(current)
            or received != wheel.size
            or not hmac.compare_digest(
                digest.hexdigest(),
                wheel.sha256,
            )
        ):
            raise InstallationSessionError(
                "Wheel changed during snapshot."
            )


def _verify_lock(path, content, expected_digest):
    descriptor = os.open(
        path,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())

        if (
            not _private_file(before)
            or before.st_size != len(content)
        ):
            raise InstallationSessionError(
                "Unsafe materialized lock."
            )

        raw = stream.read(len(content) + 1)

        after = os.fstat(stream.fileno())
        current = path.lstat()

        if (
            _identity(before) != _identity(after)
            or _identity(after) != _identity(current)
            or raw != content
            or not hmac.compare_digest(
                hashlib.sha256(raw).hexdigest(),
                expected_digest,
            )
        ):
            raise InstallationSessionError(
                "Materialized lock verification failed."
            )


def _materialize_lock(path, content, expected_digest):
    if not hmac.compare_digest(
        hashlib.sha256(content).hexdigest(),
        expected_digest,
    ):
        raise InstallationSessionError(
            "Invalid planned lock digest."
        )

    descriptor = os.open(
        path,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
        0o600,
    )

    with os.fdopen(descriptor, "wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())

    _verify_lock(
        path,
        content,
        expected_digest,
    )


def _sync_directory(path):
    descriptor = _open_private_directory(path)

    try:
        os.fsync(descriptor)

    finally:
        os.close(descriptor)


@contextmanager
def prepare_installation_session(
    program_root,
    wheel_root,
    control_root,
    lock_document,
    *,
    progress=None,
):
    """Prepare and verify private installation inputs.

    No installation command is executed or authorized.
    """

    if progress is not None and not callable(progress):
        raise InstallationSessionError(
            "Invalid progress callback."
        )

    def emit(stage, current=None, total=None):
        if progress is not None:
            progress(stage, current, total)

    try:
        # Validate all paths before creating session files.
        original = plan_offline_installation(
            program_root,
            wheel_root,
            control_root,
            lock_document,
            progress=progress,
        )

        with _session_lock(control_root):
            # Repeat verification under the session lock.
            original = plan_offline_installation(
                program_root,
                wheel_root,
                control_root,
                lock_document,
            )

            with tempfile.TemporaryDirectory(
                prefix="session-",
                dir=control_root,
            ) as temporary:
                root = Path(temporary)

                wheels = root / "wheelhouse"
                documents = root / "documents"

                wheels.mkdir(mode=0o700)
                documents.mkdir(mode=0o700)

                emit("wheel_snapshot", 0, len(
                    original.packages.storage.wheels
                ))

                source = _open_private_directory(
                    wheel_root
                )

                try:
                    expected = {
                        wheel.filename
                        for wheel in original.packages.storage.wheels
                    }

                    if set(os.listdir(source)) != expected:
                        raise InstallationSessionError(
                            "Source wheel set changed."
                        )

                    total = len(
                        original.packages.storage.wheels
                    )

                    for index, wheel in enumerate(
                        original.packages.storage.wheels,
                        start=1,
                    ):
                        _copy_wheel(
                            source,
                            wheels,
                            wheel,
                        )

                        emit(
                            "wheel_snapshot",
                            index,
                            total,
                        )

                    if set(os.listdir(source)) != expected:
                        raise InstallationSessionError(
                            "Source wheel set changed."
                        )

                finally:
                    os.close(source)

                _sync_directory(wheels)

                emit("snapshot_verification")

                prepared = plan_offline_installation(
                    program_root,
                    wheels,
                    documents,
                    lock_document,
                )

                if (
                    prepared.lock_sha256
                        != original.lock_sha256
                    or prepared.lock_content
                        != original.lock_content
                    or prepared.packages.graph
                        != original.packages.graph
                    or prepared.packages.records
                        != original.packages.records
                    or prepared.packages.storage.wheels
                        != original.packages.storage.wheels
                    or prepared.interpreter
                        != original.interpreter
                ):
                    raise InstallationSessionError(
                        "Installation snapshot identity mismatch."
                    )

                emit("lock_materialization")

                _materialize_lock(
                    prepared.lock_path,
                    prepared.lock_content,
                    prepared.lock_sha256,
                )

                _sync_directory(documents)
                _sync_directory(root)
                _sync_directory(control_root)

                emit("session_final_verification")

                # Revalidate the snapshot after progress callbacks.
                from installer.package_verification import (
                    verify_package_set,
                )

                from installer.python_dependencies import (
                    read_requirements,
                )

                requirements = read_requirements(
                    program_root / "requirements.txt"
                )

                final = verify_package_set(
                    wheels,
                    requirements,
                    lock_document,
                )

                if final != prepared.packages:
                    raise InstallationSessionError(
                        "Prepared package set changed."
                    )

                _verify_lock(
                    prepared.lock_path,
                    prepared.lock_content,
                    prepared.lock_sha256,
                )

                from installer.python_environment_verification import (
                    verify_python_environment,
                )

                environment = verify_python_environment(
                    program_root
                )

                if (
                    environment.interpreter
                        != prepared.interpreter
                    or environment.version
                        != prepared.packages.python_version
                ):
                    raise InstallationSessionError(
                        "Target environment changed."
                    )

                yield PreparedInstallationSession(
                    root=root,
                    wheel_root=wheels,
                    lock_path=prepared.lock_path,
                    plan=prepared,
                    lock_sha256=prepared.lock_sha256,
                )

    except InstallationSessionError:
        raise

    except (
        OfflineInstallationError,
        DownloadStorageError,
        PackageVerificationError,
        DependencyPlanningError,
        PythonEnvironmentError,
        OSError,
    ) as exc:
        raise InstallationSessionError(
            "Installation session preparation failed."
        ) from exc
