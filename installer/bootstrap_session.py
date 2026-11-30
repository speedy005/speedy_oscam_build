"""Protected offline bootstrap preparation without execution."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import hashlib
import hmac
import os
import stat
import tempfile

from installer.bootstrap_security import (
    BootstrapSecurityError,
    VerifiedBootstrapEnvironment,
    verify_bootstrap_environment,
)

from installer.bootstrap_payload import (
    BootstrapPayloadError,
    VerifiedBootstrapPayload,
    inspect_bootstrap_inventory,
    verify_bootstrap_snapshot,
)

from installer.download_storage import (
    DownloadStorageError,
    _open_private_directory,
)

from installer.installation_session import (
    InstallationSessionError,
    _session_lock,
)


CHUNK_SIZE = 128 * 1024


class BootstrapSessionError(ValueError):
    """Unsafe or unavailable bootstrap session."""


@dataclass(frozen=True)
class PreparedBootstrapSession:
    root: Path
    wheel_root: Path
    environment: VerifiedBootstrapEnvironment
    payload: VerifiedBootstrapPayload
    source_ownership_verified: bool
    snapshot_verified: bool = True
    authenticity_verified: bool = False
    bootstrap_authorized: bool = False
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


def _copy_wheel(wheel, destination, system_owned):
    descriptor = os.open(
        wheel.path,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())

        owner = (
            0 if system_owned else os.geteuid()
        )

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != owner
            or before.st_nlink != 1
            or before.st_mode & 0o7022
            or before.st_size != wheel.size
        ):
            raise BootstrapSessionError(
                "Unsafe bootstrap source wheel."
            )

        if (
            not system_owned
            and stat.S_IMODE(before.st_mode) != 0o600
        ):
            raise BootstrapSessionError(
                "Unsafe private bootstrap source."
            )

        output = os.open(
            destination / wheel.path.name,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
        )

        digest = hashlib.sha256()
        received = 0

        with os.fdopen(output, "wb") as target:
            while True:
                chunk = stream.read(CHUNK_SIZE)

                if not chunk:
                    break

                received += len(chunk)

                if received > wheel.size:
                    raise BootstrapSessionError(
                        "Bootstrap wheel size exceeded."
                    )

                digest.update(chunk)
                target.write(chunk)

            target.flush()
            os.fsync(target.fileno())

        after = os.fstat(stream.fileno())
        current = wheel.path.lstat()

        if (
            _identity(before) != _identity(after)
            or _identity(after) != _identity(current)
            or received != wheel.size
            or not hmac.compare_digest(
                digest.hexdigest(),
                wheel.sha256,
            )
        ):
            raise BootstrapSessionError(
                "Bootstrap source wheel changed."
            )


def _validate_paths(*paths):
    for path in paths:
        if (
            not isinstance(path, Path)
            or not path.is_absolute()
            or path == Path("/")
            or ".." in path.parts
        ):
            raise BootstrapSessionError(
                "Invalid bootstrap session path."
            )

    for index, first in enumerate(paths):
        for second in paths[index + 1:]:
            if (
                first == second
                or first in second.parents
                or second in first.parents
            ):
                raise BootstrapSessionError(
                    "Bootstrap directories overlap."
                )


def _sync_directory(path):
    descriptor = _open_private_directory(path)

    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def prepare_bootstrap_session(
    program_root,
    source_root,
    control_root,
    *,
    system_owned=True,
    progress=None,
):
    """Prepare a private, verified bootstrap wheel snapshot.

    No bootstrap command is executed or authorized.
    Measured source hashes are not authenticity evidence.
    """

    _validate_paths(
        program_root,
        source_root,
        control_root,
    )

    if type(system_owned) is not bool:
        raise BootstrapSessionError(
            "Invalid ownership policy."
        )

    if progress is not None and not callable(progress):
        raise BootstrapSessionError(
            "Invalid progress callback."
        )

    def emit(stage, current=None, total=None):
        if progress is not None:
            progress(stage, current, total)

    try:
        with _session_lock(control_root):
            emit("bootstrap_environment_verification")

            environment = verify_bootstrap_environment(
                program_root
            )

            emit("bootstrap_inventory_verification")

            inventory = inspect_bootstrap_inventory(
                source_root,
                system_owned=system_owned,
            )

            expected = {
                wheel.path.name: wheel.sha256
                for wheel in inventory.wheels
            }

            with tempfile.TemporaryDirectory(
                prefix="bootstrap-",
                dir=control_root,
            ) as temporary:
                root = Path(temporary)
                wheels = root / "wheelhouse"

                wheels.mkdir(mode=0o700)

                total = len(inventory.wheels)

                emit("bootstrap_snapshot", 0, total)

                for index, wheel in enumerate(
                    inventory.wheels,
                    start=1,
                ):
                    _copy_wheel(
                        wheel,
                        wheels,
                        system_owned,
                    )

                    emit(
                        "bootstrap_snapshot",
                        index,
                        total,
                    )

                _sync_directory(wheels)
                _sync_directory(root)
                _sync_directory(control_root)

                emit("bootstrap_payload_verification")

                payload = verify_bootstrap_snapshot(
                    wheels,
                    expected,
                )

                emit("bootstrap_final_verification")

                if inspect_bootstrap_inventory(
                    source_root,
                    system_owned=system_owned,
                ) != inventory:
                    raise BootstrapSessionError(
                        "Bootstrap source inventory changed."
                    )

                if verify_bootstrap_environment(
                    program_root
                ) != environment:
                    raise BootstrapSessionError(
                        "Bootstrap environment changed."
                    )

                if verify_bootstrap_snapshot(
                    wheels,
                    expected,
                ) != payload:
                    raise BootstrapSessionError(
                        "Bootstrap snapshot changed."
                    )

                result = PreparedBootstrapSession(
                    root=root,
                    wheel_root=wheels,
                    environment=environment,
                    payload=payload,
                    source_ownership_verified=(
                        inventory.system_ownership_verified
                    ),
                )

                yield result

    except BootstrapSessionError:
        raise

    except (
        BootstrapSecurityError,
        BootstrapPayloadError,
        DownloadStorageError,
        InstallationSessionError,
        OSError,
    ) as exc:
        raise BootstrapSessionError(
            "Bootstrap session preparation failed."
        ) from exc
