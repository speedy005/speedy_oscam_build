"""Persistent update startup marker for isolated simulations."""

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path

from app.core.update_guard import (
    UPDATE_PENDING,
    require_update_clear,
)

from installer.download_storage import (
    _open_private_directory,
)

from installer.installation_session import (
    _session_lock,
)

from updater.update_preparation_storage import (
    _verify_directory,
)

from updater.update_recovery_journal import (
    encode_journal,
)

from updater.update_recovery_storage import (
    read_recovery_journal,
)


class UpdateStartupMarkerError(ValueError):
    """Unsafe or inconsistent update startup marker."""


@dataclass(frozen=True)
class UpdateStartupMarkerEvidence:
    transaction_id: str
    journal_sha256: str
    sandbox_root: Path
    marker_path: Path
    simulation_only: bool = True
    isolated_marker_created: bool = True
    production_marker_created: bool = False
    runtime_reserved: bool = False
    startup_authorized: bool = False
    recovery_authorized: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise UpdateStartupMarkerError(message)


def _validate_sandbox(root):
    _require(
        type(root) is type(Path())
        and root.is_absolute()
        and root.resolve(strict=True) == root
        and root.parent == Path("/tmp").resolve()
        and root.name.startswith(
            "speedy-update-marker-"
        ),
        "Private update marker sandbox required.",
    )

    descriptor = _open_private_directory(root)

    try:
        _verify_directory(root, descriptor)
    finally:
        os.close(descriptor)



def _write_durable_startup_marker(directory, raw):
    """Internal exclusive marker publication.

    Caller must validate scope and hold required locks.
    Never removes an existing or partially written marker.
    """
    descriptor = os.open(
        UPDATE_PENDING,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )

    # Once created, the marker is never removed
    # by this function, even on failure.
    try:
        os.fchmod(descriptor, 0o600)

        remaining = memoryview(raw)

        while remaining:
            written = os.write(
                descriptor, remaining
            )

            _require(
                written > 0,
                "Update marker write failed.",
            )

            remaining = remaining[written:]

        os.fsync(descriptor)
        created_stat = os.fstat(descriptor)

    finally:
        os.close(descriptor)

    os.fsync(directory)
    return created_stat


def create_isolated_startup_marker(
    sandbox_root,
    journal,
    *,
    simulate=False,
):
    """Create a durable marker only inside a test sandbox.

    Never remove an existing marker or authorize startup.
    """

    _require(
        simulate is True,
        "Explicit marker simulation required.",
    )

    try:
        _validate_sandbox(sandbox_root)

        raw = encode_journal(journal)

        _require(
            journal.state == "prepared"
            and journal.revision == 0,
            "Initial recovery journal required.",
        )

        with _session_lock(sandbox_root):
            directory = _open_private_directory(
                sandbox_root
            )

            try:
                _verify_directory(
                    sandbox_root, directory
                )

                current = read_recovery_journal(
                    sandbox_root
                )

                _require(
                    current is not None
                    and encode_journal(current) == raw,
                    "Matching persistent journal required.",
                )

                require_update_clear(directory)

                _write_durable_startup_marker(directory, raw)

                _verify_directory(
                    sandbox_root, directory
                )

                current = read_recovery_journal(
                    sandbox_root
                )

                _require(
                    current is not None
                    and encode_journal(current) == raw,
                    "Recovery journal changed.",
                )

                from app.core.update_guard import (
                    UpdateRecoveryRequired,
                )

                try:
                    require_update_clear(directory)
                except UpdateRecoveryRequired:
                    pass
                else:
                    raise UpdateStartupMarkerError(
                        "Persistent marker not detected."
                    )

                return UpdateStartupMarkerEvidence(
                    transaction_id=journal.transaction_id,
                    journal_sha256=hashlib.sha256(
                        raw
                    ).hexdigest(),
                    sandbox_root=sandbox_root,
                    marker_path=(
                        sandbox_root / UPDATE_PENDING
                    ),
                )

            finally:
                os.close(directory)

    except UpdateStartupMarkerError:
        raise

    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        raise UpdateStartupMarkerError(
            "Update startup marker creation failed."
        ) from exc


def require_marker_release_authorization(evidence):
    """Production marker release remains unavailable."""

    raise UpdateStartupMarkerError(
        "Production update marker release unavailable."
    )


def _read_durable_startup_marker(directory, expected):
    """Verify marker bytes and stable file identity.

    This is evidence only. It does not authorize
    deployment, recovery or marker removal.
    """
    from updater.isolated_transaction_marker import (
        _read_marker,
    )

    if type(expected) is not bytes or not expected:
        raise UpdateStartupMarkerError(
            "Expected marker bytes required."
        )

    actual, identity = _read_marker(directory)

    if actual != expected:
        raise UpdateStartupMarkerError(
            "Startup marker content mismatch."
        )

    if _read_marker(directory) != (actual, identity):
        raise UpdateStartupMarkerError(
            "Startup marker identity changed."
        )

    return identity

def _remove_durable_startup_marker(
    directory,
    expected,
    expected_identity,
    checkpoint,
):
    """Remove a verified marker under caller-owned locks.

    Internal filesystem primitive only.
    Does not authorize startup or recovery completion.
    """

    import os

    from app.core.update_guard import (
        UPDATE_PENDING,
        require_update_clear,
    )

    if not callable(checkpoint):

        raise UpdateStartupMarkerError(
            "Marker removal checkpoint required."
        )

    checkpoint()

    identity = _read_durable_startup_marker(
        directory,
        expected,
    )

    if identity != expected_identity:

        raise UpdateStartupMarkerError(
            "Startup marker identity mismatch."
        )

    checkpoint()

    if _read_durable_startup_marker(
        directory,
        expected,
    ) != expected_identity:

        raise UpdateStartupMarkerError(
            "Startup marker changed before removal."
        )

    os.unlink(
        UPDATE_PENDING,
        dir_fd=directory,
    )

    try:

        os.fsync(directory)

        require_update_clear(directory)

    except BaseException as failure:

        # The marker has already been removed.
        # Restore the startup guard without overwriting
        # any marker created in the meantime.

        try:

            _write_durable_startup_marker(
                directory,
                expected,
            )

            _read_durable_startup_marker(
                directory,
                expected,
            )

            failure.add_note(
                "Startup marker restored after removal failure. "
                "A fresh recovery reservation is required."
            )

        except BaseException as restore_failure:

            failure.add_note(
                "Startup marker restoration could not be confirmed: "
                + repr(restore_failure)
            )

        raise

def _read_durable_release_marker(directory, expected):
    """Verify release marker content and stable identity."""

    import os
    import stat

    from app.core.update_guard import (
        UPDATE_RELEASE_PENDING,
    )

    if type(expected) is not bytes or not expected:

        raise UpdateStartupMarkerError(
            "Expected release marker bytes required."
        )

    def identity(info):

        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    def read_once():

        descriptor = os.open(
            UPDATE_RELEASE_PENDING,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

        try:

            before = os.fstat(descriptor)

            if not (
                stat.S_ISREG(before.st_mode)
                and before.st_uid == os.geteuid()
                and stat.S_IMODE(before.st_mode) == 0o600
                and before.st_nlink == 1
                and before.st_size == len(expected)
            ):

                raise UpdateStartupMarkerError(
                    "Unsafe release marker."
                )

            raw = bytearray()

            while chunk := os.read(descriptor, 4096):

                raw.extend(chunk)

                if len(raw) > len(expected):

                    raise UpdateStartupMarkerError(
                        "Release marker size exceeded."
                    )

            after = os.fstat(descriptor)

            named = os.stat(
                UPDATE_RELEASE_PENDING,
                dir_fd=directory,
                follow_symlinks=False,
            )

            if not (
                bytes(raw) == expected
                and identity(before) == identity(after)
                and identity(before) == identity(named)
            ):

                raise UpdateStartupMarkerError(
                    "Release marker binding changed."
                )

            return identity(before)

        finally:

            os.close(descriptor)

    first = read_once()

    if read_once() != first:

        raise UpdateStartupMarkerError(
            "Release marker identity changed."
        )

    return first


def _write_durable_release_marker(
    directory,
    expected,
    update_marker_identity,
    checkpoint,
):
    """Create a transaction-bound release interlock.

    Internal primitive. Caller must retain runtime ownership.
    Does not authorize production updates or startup.
    """

    import os

    from app.core.update_guard import (
        UPDATE_RELEASE_PENDING,
    )

    if not callable(checkpoint):

        raise UpdateStartupMarkerError(
            "Release marker checkpoint required."
        )

    checkpoint()

    if _read_durable_startup_marker(
        directory,
        expected,
    ) != update_marker_identity:

        raise UpdateStartupMarkerError(
            "Original update marker identity mismatch."
        )

    checkpoint()

    descriptor = os.open(
        UPDATE_RELEASE_PENDING,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )

    try:

        os.fchmod(descriptor, 0o600)

        remaining = memoryview(expected)

        while remaining:

            written = os.write(
                descriptor,
                remaining,
            )

            if written <= 0:

                raise UpdateStartupMarkerError(
                    "Incomplete release marker write."
                )

            remaining = remaining[written:]

        os.fsync(descriptor)

    finally:

        os.close(descriptor)

    os.fsync(directory)

    release_identity = _read_durable_release_marker(
        directory,
        expected,
    )

    checkpoint()

    if _read_durable_startup_marker(
        directory,
        expected,
    ) != update_marker_identity:

        raise UpdateStartupMarkerError(
            "Original update marker changed."
        )

    if _read_durable_release_marker(
        directory,
        expected,
    ) != release_identity:

        raise UpdateStartupMarkerError(
            "Release marker changed after creation."
        )

    return release_identity

def _remove_durable_bound_markers(
    directory,
    expected,
    update_identity,
    release_identity,
    checkpoint,
    terminal_checkpoint,
):
    """Remove both bound markers after terminal verification.

    Internal primitive requiring continuous runtime ownership.
    Does not independently authorize production startup.
    """

    from app.core.update_guard import (
        require_update_markers_clear,
    )

    from app.core.update_guard import (
        UPDATE_PENDING,
        UPDATE_RELEASE_PENDING,
        require_update_clear,
    )

    if not (
        callable(checkpoint)
        and callable(terminal_checkpoint)
    ):

        raise UpdateStartupMarkerError(
            "Both release checkpoints required."
        )

    def verify_both():

        checkpoint()

        if _read_durable_startup_marker(
            directory,
            expected,
        ) != update_identity:

            raise UpdateStartupMarkerError(
                "Update marker identity changed."
            )

        if _read_durable_release_marker(
            directory,
            expected,
        ) != release_identity:

            raise UpdateStartupMarkerError(
                "Release marker identity changed."
            )

    def require_original_absent():

        try:

            os.stat(
                UPDATE_PENDING,
                dir_fd=directory,
                follow_symlinks=False,
            )

        except FileNotFoundError:

            return

        raise UpdateStartupMarkerError(
            "Original update marker still present."
        )

    def verify_remaining():

        terminal_checkpoint()

        require_original_absent()

        if _read_durable_release_marker(
            directory,
            expected,
        ) != release_identity:

            raise UpdateStartupMarkerError(
                "Remaining release marker changed."
            )

    verify_both()

    terminal_checkpoint()

    verify_both()

    os.unlink(
        UPDATE_PENDING,
        dir_fd=directory,
    )

    os.fsync(directory)

    verify_remaining()

    verify_remaining()

    os.unlink(
        UPDATE_RELEASE_PENDING,
        dir_fd=directory,
    )

    try:

        os.fsync(directory)

        terminal_checkpoint()

        require_update_markers_clear(directory)

    except BaseException as failure:

        try:

            _write_durable_startup_marker(
                directory,
                expected,
            )

            _read_durable_startup_marker(
                directory,
                expected,
            )

            failure.add_note(
                "Startup protection restored. "
                "Fresh recovery reservation required."
            )

        except BaseException as restore_failure:

            failure.add_note(
                "Startup protection restoration unconfirmed: "
                + repr(restore_failure)
            )

        raise

def _restore_interrupted_release_interlock(
    directory,
    expected,
    release_identity,
    terminal_checkpoint,
):
    """Restore the original marker during interrupted release.

    Internal primitive requiring continuous runtime ownership
    and independently verified terminal transaction evidence.
    Does not authorize startup or production execution.
    """

    from app.core.update_guard import (
        UPDATE_PENDING,
    )

    if not callable(terminal_checkpoint):

        raise UpdateStartupMarkerError(
            "Terminal recovery checkpoint required."
        )

    def require_original_absent():

        try:

            os.stat(
                UPDATE_PENDING,
                dir_fd=directory,
                follow_symlinks=False,
            )

        except FileNotFoundError:

            return

        raise UpdateStartupMarkerError(
            "Original update marker already exists."
        )

    def verify_release():

        if _read_durable_release_marker(
            directory,
            expected,
        ) != release_identity:

            raise UpdateStartupMarkerError(
                "Interrupted release marker identity changed."
            )

    terminal_checkpoint()

    verify_release()

    require_original_absent()

    terminal_checkpoint()

    verify_release()

    require_original_absent()

    _write_durable_startup_marker(
        directory,
        expected,
    )

    update_identity = _read_durable_startup_marker(
        directory,
        expected,
    )

    verify_release()

    terminal_checkpoint()

    verify_release()

    if _read_durable_startup_marker(
        directory,
        expected,
    ) != update_identity:

        raise UpdateStartupMarkerError(
            "Restored update marker identity changed."
        )

    return update_identity, release_identity

STARTUP_RECEIPT = ".speedy-update-startup-receipt"


def _read_durable_startup_receipt(
    directory,
    expected,
):
    """Read and verify exact persistent receipt evidence."""

    import stat

    if type(expected) is not bytes or not expected:
        raise UpdateStartupMarkerError(
            "Expected receipt bytes required."
        )

    def identity(info):

        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    def read_once():

        fd = os.open(
            STARTUP_RECEIPT,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

        try:

            before = os.fstat(fd)

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.geteuid()
                or stat.S_IMODE(before.st_mode) != 0o600
                or before.st_nlink != 1
                or before.st_size != len(expected)
            ):

                raise UpdateStartupMarkerError(
                    "Unsafe startup receipt."
                )

            chunks = []

            remaining = len(expected) + 1

            while remaining:

                chunk = os.read(
                    fd,
                    min(remaining, 65536),
                )

                if not chunk:
                    break

                chunks.append(chunk)

                remaining -= len(chunk)

            actual = b"".join(chunks)

            after = os.fstat(fd)

            named = os.stat(
                STARTUP_RECEIPT,
                dir_fd=directory,
                follow_symlinks=False,
            )

            if (
                identity(before) != identity(after)
                or identity(after) != identity(named)
                or actual != expected
            ):

                raise UpdateStartupMarkerError(
                    "Startup receipt changed or mismatched."
                )

            return identity(after)

        finally:

            os.close(fd)

    first = read_once()

    if read_once() != first:

        raise UpdateStartupMarkerError(
            "Startup receipt identity changed."
        )

    return first


def _write_durable_startup_receipt(
    directory,
    expected,
    checkpoint,
):
    """Exclusively publish durable receipt evidence.

    Internal primitive only. Does not authorize startup.
    """

    if type(expected) is not bytes or not expected:

        raise UpdateStartupMarkerError(
            "Expected receipt bytes required."
        )

    if not callable(checkpoint):

        raise UpdateStartupMarkerError(
            "Receipt verification checkpoint required."
        )

    checkpoint()

    fd = os.open(
        STARTUP_RECEIPT,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )

    try:

        os.fchmod(fd, 0o600)

        remaining = memoryview(expected)

        while remaining:

            written = os.write(
                fd,
                remaining,
            )

            if written <= 0:

                raise OSError(
                    "Incomplete startup receipt write."
                )

            remaining = remaining[written:]

        os.fsync(fd)

        written_identity = os.fstat(fd)

    finally:

        os.close(fd)

    os.fsync(directory)

    identity = _read_durable_startup_receipt(
        directory,
        expected,
    )

    if identity[:2] != (
        written_identity.st_dev,
        written_identity.st_ino,
    ):

        raise UpdateStartupMarkerError(
            "Published startup receipt replaced."
        )

    checkpoint()

    if _read_durable_startup_receipt(
        directory,
        expected,
    ) != identity:

        raise UpdateStartupMarkerError(
            "Published startup receipt changed."
        )

    return identity

from app.core.update_guard import (
    UPDATE_TRANSACTION_ANCHOR,
)


def _read_durable_transaction_anchor(
    directory,
    expected,
):
    """Read and verify exact persistent transaction anchor evidence."""

    import stat

    if type(expected) is not bytes or not expected:
        raise UpdateStartupMarkerError(
            "Expected transaction anchor bytes required."
        )

    def identity(info):

        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    def read_once():

        fd = os.open(
            UPDATE_TRANSACTION_ANCHOR,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

        try:

            before = os.fstat(fd)

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.geteuid()
                or stat.S_IMODE(before.st_mode) != 0o600
                or before.st_nlink != 1
                or before.st_size != len(expected)
            ):

                raise UpdateStartupMarkerError(
                    "Unsafe transaction anchor."
                )

            chunks = []

            remaining = len(expected) + 1

            while remaining:

                chunk = os.read(
                    fd,
                    min(remaining, 65536),
                )

                if not chunk:
                    break

                chunks.append(chunk)

                remaining -= len(chunk)

            actual = b"".join(chunks)

            after = os.fstat(fd)

            named = os.stat(
                UPDATE_TRANSACTION_ANCHOR,
                dir_fd=directory,
                follow_symlinks=False,
            )

            if (
                identity(before) != identity(after)
                or identity(after) != identity(named)
                or actual != expected
            ):

                raise UpdateStartupMarkerError(
                    "Transaction anchor changed or mismatched."
                )

            return identity(after)

        finally:

            os.close(fd)

    first = read_once()

    if read_once() != first:

        raise UpdateStartupMarkerError(
            "Transaction anchor identity changed."
        )

    return first


def _write_durable_transaction_anchor(
    directory,
    expected,
    checkpoint,
):
    """Exclusively publish durable transaction anchor evidence.

    Internal primitive only. Does not authorize startup.
    """

    if type(expected) is not bytes or not expected:

        raise UpdateStartupMarkerError(
            "Expected transaction anchor bytes required."
        )

    if not callable(checkpoint):

        raise UpdateStartupMarkerError(
            "Transaction anchor verification checkpoint required."
        )

    checkpoint()

    fd = os.open(
        UPDATE_TRANSACTION_ANCHOR,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )

    try:

        os.fchmod(fd, 0o600)

        remaining = memoryview(expected)

        while remaining:

            written = os.write(
                fd,
                remaining,
            )

            if written <= 0:

                raise OSError(
                    "Incomplete transaction anchor write."
                )

            remaining = remaining[written:]

        os.fsync(fd)

        written_identity = os.fstat(fd)

    finally:

        os.close(fd)

    os.fsync(directory)

    identity = _read_durable_transaction_anchor(
        directory,
        expected,
    )

    if identity[:2] != (
        written_identity.st_dev,
        written_identity.st_ino,
    ):

        raise UpdateStartupMarkerError(
            "Published transaction anchor replaced."
        )

    checkpoint()

    if _read_durable_transaction_anchor(
        directory,
        expected,
    ) != identity:

        raise UpdateStartupMarkerError(
            "Published transaction anchor changed."
        )

    return identity


TERMINAL_AUTHORIZATION = ".speedy-update-terminal-authorization"


def _read_durable_terminal_authorization(
    directory,
    expected,
):
    """Read and verify exact persistent receipt evidence."""

    import stat

    if type(expected) is not bytes or not expected:
        raise UpdateStartupMarkerError(
            "Expected receipt bytes required."
        )

    def identity(info):

        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    def read_once():

        fd = os.open(
            TERMINAL_AUTHORIZATION,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

        try:

            before = os.fstat(fd)

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.geteuid()
                or stat.S_IMODE(before.st_mode) != 0o600
                or before.st_nlink != 1
                or before.st_size != len(expected)
            ):

                raise UpdateStartupMarkerError(
                    "Unsafe terminal authorization."
                )

            chunks = []

            remaining = len(expected) + 1

            while remaining:

                chunk = os.read(
                    fd,
                    min(remaining, 65536),
                )

                if not chunk:
                    break

                chunks.append(chunk)

                remaining -= len(chunk)

            actual = b"".join(chunks)

            after = os.fstat(fd)

            named = os.stat(
                TERMINAL_AUTHORIZATION,
                dir_fd=directory,
                follow_symlinks=False,
            )

            if (
                identity(before) != identity(after)
                or identity(after) != identity(named)
                or actual != expected
            ):

                raise UpdateStartupMarkerError(
                    "Terminal authorization changed or mismatched."
                )

            return identity(after)

        finally:

            os.close(fd)

    first = read_once()

    if read_once() != first:

        raise UpdateStartupMarkerError(
            "Terminal authorization identity changed."
        )

    return first


def _write_durable_terminal_authorization(
    directory,
    expected,
    checkpoint,
):
    """Exclusively publish durable receipt evidence.

    Internal primitive only. Does not authorize startup.
    """

    if type(expected) is not bytes or not expected:

        raise UpdateStartupMarkerError(
            "Expected receipt bytes required."
        )

    if not callable(checkpoint):

        raise UpdateStartupMarkerError(
            "Receipt verification checkpoint required."
        )

    checkpoint()

    fd = os.open(
        TERMINAL_AUTHORIZATION,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )

    try:

        os.fchmod(fd, 0o600)

        remaining = memoryview(expected)

        while remaining:

            written = os.write(
                fd,
                remaining,
            )

            if written <= 0:

                raise OSError(
                    "Incomplete terminal authorization write."
                )

            remaining = remaining[written:]

        os.fsync(fd)

        written_identity = os.fstat(fd)

    finally:

        os.close(fd)

    os.fsync(directory)

    identity = _read_durable_terminal_authorization(
        directory,
        expected,
    )

    if identity[:2] != (
        written_identity.st_dev,
        written_identity.st_ino,
    ):

        raise UpdateStartupMarkerError(
            "Published terminal authorization replaced."
        )

    checkpoint()

    if _read_durable_terminal_authorization(
        directory,
        expected,
    ) != identity:

        raise UpdateStartupMarkerError(
            "Published terminal authorization changed."
        )

    return identity


def _resume_durable_terminal_authorization(
    directory,
    expected,
    checkpoint,
):
    """Publish or revalidate an existing authorization candidate.

    Never overwrite or remove existing authorization evidence.
    """

    import os
    import stat

    if type(expected) is not bytes or not expected:
        raise ValueError("Authorization bytes required.")

    if not callable(checkpoint):
        raise ValueError("Authorization checkpoint required.")

    checkpoint()

    try:
        os.stat(
            TERMINAL_AUTHORIZATION,
            dir_fd=directory,
            follow_symlinks=False,
        )
    except FileNotFoundError:
        return _write_durable_terminal_authorization(
            directory,
            expected,
            checkpoint,
        )

    identity = _read_durable_terminal_authorization(
        directory,
        expected,
    )

    checkpoint()

    fd = os.open(
        TERMINAL_AUTHORIZATION,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory,
    )

    try:
        info = os.fstat(fd)

        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError(
                "Authorization is not a regular file."
            )

        if (info.st_dev, info.st_ino) != identity[:2]:
            raise RuntimeError(
                "Authorization identity changed."
            )

        if _read_durable_terminal_authorization(
            directory,
            expected,
        ) != identity:
            raise RuntimeError(
                "Authorization evidence changed."
            )

        os.fsync(fd)

        os.fsync(directory)

        checkpoint()

        if _read_durable_terminal_authorization(
            directory,
            expected,
        ) != identity:
            raise RuntimeError(
                "Authorization changed during synchronization."
            )

    finally:
        os.close(fd)

    checkpoint()

    if _read_durable_terminal_authorization(
        directory,
        expected,
    ) != identity:
        raise RuntimeError(
            "Final authorization identity mismatch."
        )

    return identity
