"""Disposable release exchange rehearsal.

Never modifies an existing installation.
"""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import stat
import tempfile

from installer.release_manifest import (
    parse_manifest,
    verify_manifest,
)

from updater.update_target_release import (
    verify_update_target,
    reverify_update_target,
)


class IsolatedReleaseExchangeError(ValueError):
    """Isolated exchange rehearsal failed."""


@dataclass(frozen=True)
class IsolatedReleaseExchangeResult:
    transaction_id: str
    previous_version: str
    current_version: str
    added_count: int
    replaced_count: int
    removed_count: int
    unchanged_count: int
    verified_files: int
    verified_bytes: int
    isolated_exchange_completed: bool = True
    target_manifest_verified: bool = True
    protected_test_data_preserved: bool = True
    protected_inventory_verified: bool = True
    retired_files_absent: bool = True
    unchanged_file_identity_verified: bool = True
    complete_program_inventory_verified: bool = True
    release_permissions_verified: bool = False
    production_exchange_performed: bool = False
    backup_reverified: bool = False
    rollback_verified: bool = False
    runtime_reserved: bool = False
    release_authentication_verified: bool = False
    network_performed: bool = False
    update_authorized: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise IsolatedReleaseExchangeError(message)


def _copy_verified(source, destination, entry):
    """Copy bounded content into a private disposable tree."""

    destination.parent.mkdir(
        parents=True, exist_ok=True
    )

    descriptor = os.open(
        source,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    digest = hashlib.sha256()
    total = 0

    with os.fdopen(descriptor, "rb") as reader:
        import stat

        before = os.fstat(reader.fileno())

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_nlink == 1
            and before.st_size == entry.size,
            "Unsafe rehearsal source file.",
        )

        with destination.open("xb") as writer:
            while chunk := reader.read(1024 * 1024):
                total += len(chunk)

                _require(
                    total <= entry.size,
                    "Rehearsal source size exceeded.",
                )

                digest.update(chunk)
                writer.write(chunk)

            writer.flush()
            os.fsync(writer.fileno())

        after = os.fstat(reader.fileno())

        _require(
            (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
            ) == (
                after.st_dev,
                after.st_ino,
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ),
            "Rehearsal source changed.",
        )

    _require(
        total == entry.size
        and digest.hexdigest() == entry.sha256,
        "Rehearsal file checksum mismatch.",
    )


MAX_INVENTORY_ENTRIES = 20000
MAX_INVENTORY_FILE_BYTES = 64 * 1024 * 1024
MAX_INVENTORY_BYTES = 512 * 1024 * 1024


def _entry_identity(info):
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


def _snapshot_protected_tree(root):
    """Inventory private synthetic rehearsal data."""

    entries = {}
    total_bytes = 0

    def visit(path):
        nonlocal total_bytes

        before = path.lstat()

        _require(
            len(entries) < MAX_INVENTORY_ENTRIES,
            "Protected inventory limit exceeded.",
        )

        relative = str(path.relative_to(root))

        if stat.S_ISDIR(before.st_mode):
            entries[relative] = (
                "directory",
                _entry_identity(before),
                None,
            )

            for child in sorted(path.iterdir()):
                visit(child)

        elif stat.S_ISREG(before.st_mode):
            _require(
                before.st_nlink == 1
                and before.st_size
                    <= MAX_INVENTORY_FILE_BYTES,
                "Unsafe protected fixture file.",
            )

            descriptor = os.open(
                path,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
            )

            digest = hashlib.sha256()
            size = 0

            with os.fdopen(descriptor, "rb") as stream:
                _require(
                    _entry_identity(
                        os.fstat(stream.fileno())
                    ) == _entry_identity(before),
                    "Protected file identity changed.",
                )

                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    total_bytes += len(chunk)

                    _require(
                        size <= before.st_size
                        and total_bytes
                            <= MAX_INVENTORY_BYTES,
                        "Protected inventory size exceeded.",
                    )

                    digest.update(chunk)

                _require(
                    size == before.st_size
                    and _entry_identity(
                        os.fstat(stream.fileno())
                    ) == _entry_identity(before),
                    "Protected file changed.",
                )

            entries[relative] = (
                "file",
                _entry_identity(before),
                digest.hexdigest(),
            )

        else:
            raise IsolatedReleaseExchangeError(
                "Unsafe protected inventory entry."
            )

        _require(
            _entry_identity(path.lstat())
                == _entry_identity(before),
            "Protected inventory changed.",
        )

    _require(
        root.is_absolute()
        and root.resolve(strict=True) == root
        and stat.S_ISDIR(root.lstat().st_mode),
        "Unsafe protected inventory root.",
    )

    visit(root)

    return entries


def _verify_program_inventory(
    program,
    manifest,
    *,
    managed_layout=None,
    expected_protected=None,
):
    """Verify release files without removing protected trees."""

    from app.core.installation_layout import (
        InstallationLayout,
        PRODUCTION_INSTALLATION_MARKER,
        inspect_protected_production_program_objects,
        require_production_release_path_clear,
    )

    from installer.release_manifest import validate_manifest

    marker_name = PRODUCTION_INSTALLATION_MARKER

    def verify_protected_checkpoint():

        if inspect_protected_production_program_objects(
            managed_layout
        ) != expected_protected:

            raise ValueError(
                "Protected installation inventory changed."
            )

    if managed_layout is not None:

        if type(managed_layout) is not InstallationLayout:
            raise ValueError("Verified installation layout required.")

        if managed_layout.program_root != program:
            raise ValueError("Managed program root mismatch.")

        if type(expected_protected) is not dict:
            raise ValueError("Protected inventory baseline required.")

        if set(expected_protected) != {marker_name}:
            raise ValueError("Incomplete protected inventory baseline.")

        expected_protected = dict(expected_protected)

        manifest = validate_manifest(manifest)

        for entry in manifest.files:
            require_production_release_path_clear(entry.path)

        verify_protected_checkpoint()

    elif expected_protected is not None:

        raise ValueError("Managed layout required.")


    expected = {
        item.path: item
        for item in manifest.files
    }

    expected_directories = set()

    for relative in expected:
        parts = relative.split("/")

        for depth in range(1, len(parts)):
            expected_directories.add(
                "/".join(parts[:depth])
            )

    seen = set()
    visited = 0
    total_bytes = 0

    def visit(directory):
        nonlocal visited, total_bytes

        before = directory.lstat()

        _require(
            stat.S_ISDIR(before.st_mode),
            "Unsafe program directory.",
        )

        for path in sorted(directory.iterdir()):
            visited += 1

            _require(
                visited <= MAX_INVENTORY_ENTRIES,
                "Program inventory limit exceeded.",
            )

            relative = path.relative_to(
                program
            ).as_posix()

            info = path.lstat()

            if (
                managed_layout is not None
                and relative == marker_name
            ):

                verify_protected_checkpoint()
                continue

            if relative in (".venv", "backups"):
                _require(
                    stat.S_ISDIR(info.st_mode),
                    "Unsafe protected program directory.",
                )
                continue

            if stat.S_ISDIR(info.st_mode):
                _require(
                    relative in expected_directories,
                    "Unexpected program directory.",
                )

                visit(path)
                continue

            _require(
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and relative in expected,
                "Unexpected or unsafe program file.",
            )

            entry = expected[relative]

            _require(
                info.st_size == entry.size
                and info.st_size
                    <= MAX_INVENTORY_FILE_BYTES,
                "Program file size mismatch.",
            )

            descriptor = os.open(
                path,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
            )

            digest = hashlib.sha256()
            size = 0

            with os.fdopen(descriptor, "rb") as stream:
                _require(
                    _entry_identity(
                        os.fstat(stream.fileno())
                    ) == _entry_identity(info),
                    "Program file identity changed.",
                )

                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    total_bytes += len(chunk)

                    _require(
                        size <= entry.size
                        and total_bytes
                            <= MAX_INVENTORY_BYTES,
                        "Program inventory size exceeded.",
                    )

                    digest.update(chunk)

                _require(
                    size == entry.size
                    and digest.hexdigest() == entry.sha256
                    and _entry_identity(
                        os.fstat(stream.fileno())
                    ) == _entry_identity(info),
                    "Program file integrity mismatch.",
                )

            _require(
                _entry_identity(path.lstat())
                    == _entry_identity(info),
                "Program file changed.",
            )

            seen.add(relative)

        _require(
            _entry_identity(directory.lstat())
                == _entry_identity(before),
            "Program directory changed.",
        )

    _require(
        program.is_absolute()
        and program.resolve(strict=True) == program,
        "Unsafe program inventory root.",
    )

    visit(program)

    _require(
        seen == set(expected),
        "Incomplete program inventory.",
    )

    if managed_layout is not None:
        verify_protected_checkpoint()

    return manifest


def _prune_retired_directories(program, previous, available):
    """Remove only empty directories retired by the manifest."""

    def directories(manifest):
        result = set()

        for entry in manifest.files:
            parts = entry.path.split("/")

            for depth in range(1, len(parts)):
                result.add("/".join(parts[:depth]))

        return result

    retired = directories(previous) - directories(available)

    for relative in sorted(
        retired,
        key=lambda item: (-item.count("/"), item),
    ):
        path = program / relative

        _require(
            stat.S_ISDIR(path.lstat().st_mode),
            "Unsafe retired program directory.",
        )

        path.rmdir()


def rehearse_release_exchange(
    plan,
    record,
    installed_document,
    available_document,
    release,
    previous_source,
    *,
    confirmed=False,
):
    """Exchange files exclusively in a newly created sandbox."""

    _require(
        confirmed is True,
        "Explicit rehearsal confirmation required.",
    )

    try:
        target = verify_update_target(
            plan,
            record,
            installed_document,
            available_document,
            release,
        )

        _require(
            isinstance(previous_source, Path)
            and previous_source.is_absolute()
            and previous_source.resolve(strict=True)
                == previous_source
            and previous_source.is_dir()
            and previous_source != Path("/"),
            "Invalid previous release source.",
        )

        for protected in (
            Path(record.program_root),
            Path(record.runtime_root),
            Path(record.archive_root),
            release.root,
        ):
            protected = protected.resolve()

            _require(
                previous_source != protected
                and previous_source not in protected.parents
                and protected not in previous_source.parents,
                "Previous source overlaps protected storage.",
            )

        previous = parse_manifest(installed_document)
        available = parse_manifest(available_document)

        verify_manifest(previous_source, previous)

        with tempfile.TemporaryDirectory(
            prefix="speedy-update-exchange-"
        ) as temporary:

            sandbox = Path(temporary).resolve()
            program = sandbox / "speedy_oscam_build"
            runtime = sandbox / "runtime"
            neighbor = sandbox / "patch-manager-fixture"

            for root in (program, runtime, neighbor):
                root.mkdir(mode=0o700)

            for entry in previous.files:
                _copy_verified(
                    previous_source / entry.path,
                    program / entry.path,
                    entry,
                )

            verify_manifest(program, previous)

            # Synthetic protected data only.
            protected_files = {
                program / ".venv" / "fixture": b"environment",
                program / "backups" / "fixture": b"backup",
                runtime / "settings.json": b"settings",
                runtime / "patches" / "custom.patch": b"patch",
                runtime / "profiles" / "default.json": b"profile",
                runtime / "binaries" / "oscam": b"binary",
                neighbor / "fixture.py": b"patch-manager",
            }

            protected_identity = {}

            for path, content in protected_files.items():
                path.parent.mkdir(
                    parents=True, exist_ok=True
                )
                path.write_bytes(content)

                info = path.stat()

                protected_identity[path] = (
                    info.st_dev,
                    info.st_ino,
                    info.st_mode,
                    info.st_mtime_ns,
                )

            protected_roots = (
                program / ".venv",
                program / "backups",
                runtime,
                neighbor,
            )

            protected_inventory = {
                root: _snapshot_protected_tree(root)
                for root in protected_roots
            }

            incoming = sandbox / "incoming"
            incoming.mkdir(mode=0o700)

            for operation in plan.operations:
                if operation.action in ("add", "replace"):
                    _copy_verified(
                        release.root / operation.path,
                        incoming / operation.path,
                        operation.incoming,
                    )

            reverify_update_target(
                target,
                plan,
                record,
                installed_document,
                available_document,
                release,
            )

            unchanged_identity = {}

            for operation in plan.operations:
                path = program / operation.path

                if operation.action == "keep":
                    info = path.stat()

                    unchanged_identity[path] = (
                        info.st_dev,
                        info.st_ino,
                        info.st_mtime_ns,
                    )

            # Exchange only manifest-owned paths.
            # No production paths are used as destinations.

            for operation in plan.operations:
                destination = program / operation.path

                if operation.action == "remove":
                    destination.unlink()

                elif operation.action == "replace":
                    os.replace(
                        incoming / operation.path,
                        destination,
                    )

                elif operation.action == "add":
                    destination.parent.mkdir(
                        parents=True, exist_ok=True
                    )

                    os.link(
                        incoming / operation.path,
                        destination,
                        follow_symlinks=False,
                    )

                    (incoming / operation.path).unlink()

                elif operation.action != "keep":
                    raise IsolatedReleaseExchangeError(
                        "Unknown rehearsal operation."
                    )

            for path, content in protected_files.items():
                info = path.stat()

                _require(
                    path.read_bytes() == content
                    and protected_identity[path] == (
                        info.st_dev,
                        info.st_ino,
                        info.st_mode,
                        info.st_mtime_ns,
                    ),
                    "Protected test data changed.",
                )

            for path, identity in unchanged_identity.items():
                info = path.stat()

                _require(
                    identity == (
                        info.st_dev,
                        info.st_ino,
                        info.st_mtime_ns,
                    ),
                    "Unchanged release file replaced.",
                )

            _prune_retired_directories(
                program, previous, available
            )

            # Verify the program with all protected
            # directories still present.
            actual = _verify_program_inventory(
                program, available
            )

            for root, expected in protected_inventory.items():
                _require(
                    _snapshot_protected_tree(root)
                        == expected,
                    "Protected directory inventory changed.",
                )

            for operation in plan.operations:
                if operation.action == "remove":
                    _require(
                        not os.path.lexists(
                            program / operation.path
                        ),
                        "Retired release file remains.",
                    )

            verify_manifest(previous_source, previous)

            reverify_update_target(
                target,
                plan,
                record,
                installed_document,
                available_document,
                release,
            )

            _require(
                _verify_program_inventory(
                    program, available
                ) == actual,
                "Final program inventory changed.",
            )

            for root, expected in protected_inventory.items():
                _require(
                    _snapshot_protected_tree(root)
                        == expected,
                    "Final protected inventory changed.",
                )

            result = IsolatedReleaseExchangeResult(
                transaction_id=record.transaction_id,
                previous_version=previous.version,
                current_version=actual.version,
                added_count=plan.added_count,
                replaced_count=plan.replaced_count,
                removed_count=plan.removed_count,
                unchanged_count=plan.unchanged_count,
                verified_files=len(actual.files),
                verified_bytes=sum(
                    item.size for item in actual.files
                ),
            )

        return result

    except IsolatedReleaseExchangeError:
        raise

    except (OSError, ValueError, TypeError) as exc:
        raise IsolatedReleaseExchangeError(
            "Isolated release exchange failed."
        ) from exc


def require_production_exchange(result):
    """Rehearsal evidence cannot authorize production."""

    raise IsolatedReleaseExchangeError(
        "Production release exchange unavailable."
    )

def _verify_managed_program_inventory(
    layout,
    manifest,
    *,
    expected_protected,
):
    """Verify managed release and protected installation evidence."""

    from app.core.installation_layout import InstallationLayout

    if type(layout) is not InstallationLayout:
        raise ValueError("Verified installation layout required.")

    return _verify_program_inventory(
        layout.program_root,
        manifest,
        managed_layout=layout,
        expected_protected=expected_protected,
    )

def _capture_transaction_marker(layout, *, confirmed=False):
    """Capture protected installation evidence before a transaction."""

    from app.core.installation_layout import (
        InstallationLayout,
        PRODUCTION_INSTALLATION_MARKER,
        inspect_protected_production_program_objects,
    )

    if confirmed is not True:
        raise ValueError("Explicit marker capture confirmation required.")

    if type(layout) is not InstallationLayout:
        raise ValueError("Verified installation layout required.")

    protected = inspect_protected_production_program_objects(
        layout
    )

    if set(protected) != {PRODUCTION_INSTALLATION_MARKER}:
        raise ValueError("Incomplete protected transaction inventory.")

    identity = protected[PRODUCTION_INSTALLATION_MARKER]

    if type(identity) is not tuple or len(identity) != 9:
        raise ValueError("Invalid protected marker identity.")

    evidence = (
        layout.program_root,
        layout.runtime_root,
        identity,
    )

    _verify_transaction_marker_identity(layout, evidence)

    return evidence


def _verify_transaction_marker_identity(layout, evidence):
    """Verify the original marker without refreshing its baseline."""

    from app.core.installation_layout import (
        InstallationLayout,
        PRODUCTION_INSTALLATION_MARKER,
        inspect_protected_production_program_objects,
    )

    if type(layout) is not InstallationLayout:
        raise ValueError("Verified installation layout required.")

    if type(evidence) is not tuple or len(evidence) != 3:
        raise ValueError("Protected transaction evidence required.")

    program, runtime, identity = evidence

    if (
        program != layout.program_root
        or runtime != layout.runtime_root
    ):
        raise ValueError("Protected transaction layout changed.")

    if (
        type(identity) is not tuple
        or len(identity) != 9
        or any(type(value) is not int for value in identity)
    ):
        raise ValueError("Invalid protected transaction identity.")

    expected = {
        PRODUCTION_INSTALLATION_MARKER: identity,
    }

    if inspect_protected_production_program_objects(
        layout
    ) != expected:
        raise ValueError("Protected transaction marker changed.")

    return evidence


def _verify_transaction_managed_inventory(
    layout,
    manifest,
    evidence,
):
    """Verify a release against the original transaction marker."""

    from app.core.installation_layout import (
        PRODUCTION_INSTALLATION_MARKER,
    )

    _verify_transaction_marker_identity(
        layout,
        evidence,
    )

    actual = _verify_managed_program_inventory(
        layout,
        manifest,
        expected_protected={
            PRODUCTION_INSTALLATION_MARKER: evidence[2],
        },
    )

    _verify_transaction_marker_identity(
        layout,
        evidence,
    )

    return actual


def _require_transaction_operation_paths_clear(
    layout,
    evidence,
    operations,
):
    """Reject operation paths overlapping protected installation objects."""

    from app.core.installation_layout import (
        require_production_release_path_clear,
    )

    _verify_transaction_marker_identity(
        layout,
        evidence,
    )

    for operation in operations:

        _verify_transaction_marker_identity(
            layout,
            evidence,
        )

        require_production_release_path_clear(
            operation.path
        )

    _verify_transaction_marker_identity(
        layout,
        evidence,
    )
