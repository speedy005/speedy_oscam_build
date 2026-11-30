"""Private disposable environment for integrated update rehearsals."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import os
import fcntl
import stat
import tempfile
import threading

from installer.download_storage import (
    _open_private_directory,
)

from updater.update_preparation_storage import (
    _verify_directory,
)


class IsolatedUpdateEnvironmentError(ValueError):
    """Invalid or inactive isolated update environment."""


@dataclass(frozen=True)
class IsolatedUpdateEnvironment:
    root: Path
    program_root: Path
    runtime_root: Path
    control_root: Path
    incoming_root: Path
    neighbor_root: Path
    simulation_only: bool = True
    production_authorized: bool = False
    startup_authorized: bool = False
    exchange_authorized: bool = False


_ACTIVE = {}
_LOCK = threading.RLock()

_LAYOUT = (
    ("program_root", "simulated_oscam_build"),
    ("runtime_root", "runtime"),
    ("control_root", "control"),
    ("incoming_root", "incoming"),
    ("neighbor_root", "patch-manager-fixture"),
)


def _require(condition, message):
    if not condition:
        raise IsolatedUpdateEnvironmentError(message)


def _identity(descriptor):
    info = os.fstat(descriptor)

    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "Unsafe isolated directory permissions.",
    )

    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_mode,
    )


def verify_isolated_environment(environment):
    """Verify live ownership and all directory identities."""

    try:
        _require(
            type(environment) is IsolatedUpdateEnvironment,
            "Isolated update environment required.",
        )

        with _LOCK:
            active = _ACTIVE.get(id(environment))

        _require(
            active is not None
            and active[0] is environment,
            "Inactive isolated update environment.",
        )

        _, pid, thread, descriptors, identities = active

        _require(
            pid == os.getpid()
            and thread == threading.get_ident(),
            "Foreign isolated environment owner.",
        )

        _require(
            environment.simulation_only is True
            and environment.production_authorized is False
            and environment.startup_authorized is False
            and environment.exchange_authorized is False,
            "Invalid isolated environment authorization.",
        )

        root = environment.root

        _require(
            isinstance(root, Path)
            and root.parent == Path("/tmp")
            and root.name.startswith(
                "speedy-update-transaction-"
            )
            and root.resolve(strict=True) == root,
            "Invalid isolated transaction root.",
        )

        paths = [root]

        for field, name in _LAYOUT:
            path = getattr(environment, field)

            _require(
                path == root / name,
                "Invalid isolated directory layout.",
            )

            paths.append(path)

        for path, descriptor, expected in zip(
            paths, descriptors, identities, strict=True
        ):
            _verify_directory(path, descriptor)

            _require(
                _identity(descriptor) == expected,
                "Isolated directory identity changed.",
            )

        _require(
            len(set(identities)) == len(identities),
            "Overlapping isolated directory identities.",
        )

        return environment

    except IsolatedUpdateEnvironmentError:
        raise

    except (OSError, ValueError, TypeError) as exc:
        raise IsolatedUpdateEnvironmentError(
            "Isolated environment verification failed."
        ) from exc


@contextmanager
def isolated_update_environment(*, simulate=False):
    """Create a fresh environment with no caller-supplied paths."""

    _require(
        simulate is True,
        "Explicit update simulation required.",
    )

    descriptors = []
    environment = None

    with tempfile.TemporaryDirectory(
        prefix="speedy-update-transaction-",
        dir="/tmp",
    ) as temporary:

        root = Path(temporary)

        try:
            root.chmod(0o700)

            paths = {}

            for field, name in _LAYOUT:
                path = root / name
                path.mkdir(mode=0o700)
                paths[field] = path

            environment = IsolatedUpdateEnvironment(
                root=root,
                **paths,
            )

            for path in (root, *paths.values()):
                descriptors.append(
                    _open_private_directory(path)
                )

            # Hold exclusive ownership until the environment
            # closes or its owning process terminates.
            fcntl.flock(
                descriptors[0],
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

            identities = tuple(
                _identity(descriptor)
                for descriptor in descriptors
            )

            with _LOCK:
                _ACTIVE[id(environment)] = (
                    environment,
                    os.getpid(),
                    threading.get_ident(),
                    tuple(descriptors),
                    identities,
                )

            verify_isolated_environment(environment)

            yield environment

            verify_isolated_environment(environment)

        finally:
            if environment is not None:
                with _LOCK:
                    _ACTIVE.pop(id(environment), None)

            for descriptor in reversed(descriptors):
                os.close(descriptor)


def require_environment_production_authorization(
    environment,
):
    """An isolated environment never authorizes production."""

    raise IsolatedUpdateEnvironmentError(
        "Production update environment unavailable."
    )


@contextmanager
def reopen_isolated_update_environment(
    root,
    *,
    simulate=False,
):
    """Reopen an interrupted private simulation environment."""

    from app.core.update_guard import UPDATE_PENDING

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    from updater.update_recovery_journal import (
        decode_journal,
        encode_journal,
    )

    from dataclasses import replace

    _require(
        simulate is True,
        "Explicit recovery simulation required.",
    )

    descriptors = []
    environment = None

    try:
        root = Path(root)

        _require(
            root.parent == Path("/tmp")
            and root.name.startswith(
                "speedy-update-transaction-"
            )
            and root.resolve(strict=True) == root,
            "Invalid recovery environment root.",
        )

        descriptors.append(
            _open_private_directory(root)
        )

        fcntl.flock(
            descriptors[0],
            fcntl.LOCK_EX | fcntl.LOCK_NB,
        )

        paths = {
            field: root / name
            for field, name in _LAYOUT
        }

        for path in paths.values():
            descriptors.append(
                _open_private_directory(path)
            )

        identities = tuple(
            _identity(descriptor)
            for descriptor in descriptors
        )

        environment = IsolatedUpdateEnvironment(
            root=root,
            **paths,
        )

        with _LOCK:
            _ACTIVE[id(environment)] = (
                environment,
                os.getpid(),
                threading.get_ident(),
                tuple(descriptors),
                identities,
            )

        verify_isolated_environment(environment)

        journal = read_recovery_journal(
            environment.control_root
        )

        _require(
            journal is not None
            and journal.state in (
                "startup_blocked",
                "exchange_started",
                "exchange_verified",
                "recovery_required",
                "rollback_started",
                "rollback_verified",
            "rolled_back",),
            "Interrupted recovery journal required.",
        )

        marker = environment.runtime_root / UPDATE_PENDING

        fd = os.open(
            marker,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK,
        )

        try:
            info = os.fstat(fd)

            _require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid()
                and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600
                and 0 < info.st_size <= 1048576,
                "Unsafe recovery startup marker.",
            )

            with os.fdopen(
                os.dup(fd), "rb"
            ) as stream:
                raw = stream.read(1048577)

            _require(
                len(raw) == info.st_size,
                "Recovery marker size changed.",
            )

            initial = decode_journal(raw)

            expected = replace(
                journal,
                state="prepared",
                revision=0,
                history=("prepared",),
            )

            _require(
                initial == expected
                and raw == encode_journal(expected),
                "Recovery marker binding mismatch.",
            )

        finally:
            os.close(fd)

        verify_isolated_environment(environment)

        _require(
            read_recovery_journal(
                environment.control_root
            ) == journal,
            "Recovery journal changed during takeover.",
        )

        yield environment

        verify_isolated_environment(environment)

    except IsolatedUpdateEnvironmentError:
        raise

    except (OSError, ValueError, TypeError) as exc:
        raise IsolatedUpdateEnvironmentError(
            "Recovery environment takeover failed."
        ) from exc

    finally:
        if environment is not None:
            with _LOCK:
                _ACTIVE.pop(id(environment), None)

        for descriptor in reversed(descriptors):
            os.close(descriptor)
