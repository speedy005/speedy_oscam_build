"""Verified data transfer into isolated restore staging."""

from dataclasses import dataclass
from pathlib import Path

import hashlib
import os
import stat

from installer.backup_manifest import (
    prepare_backup_manifest,
)

from installer.restore_local_staging import (
    verify_isolated_restore_staging,
    _sync_directory,
)


CHUNK_SIZE = 1024 * 1024
DEFAULT_RESERVE = 16 * 1024 * 1024


class RestoreStagingTransferError(RuntimeError):
    """Unsafe or incomplete staging transfer."""


@dataclass(frozen=True)
class RestoreStagingTransferResult:
    manifest_sha256: str
    transferred_bytes: int
    transferred_files: int
    content_verified: bool = True
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreStagingTransferError(message)


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _check_space(staging, manifest, reserve):
    _require(
        type(reserve) is int and reserve >= 0,
        "Invalid storage reserve.",
    )

    requirements = {}

    for scope in (
        staging.program,
        staging.runtime,
    ):
        device = scope.incoming.stat().st_dev

        space = os.statvfs(scope.incoming)

        available = (
            space.f_bavail * space.f_frsize
        )

        required = sum(
            entry.size
            for entry in manifest.entries
            if entry.scope == scope.scope
            and entry.kind == "file"
        )

        previous = requirements.get(
            device, (0, available)
        )

        requirements[device] = (
            previous[0] + required,
            min(previous[1], available),
        )

    for required, available in requirements.values():
        _require(
            required + reserve <= available,
            "Insufficient staging storage.",
        )


def _copy_file(source, destination, entry):
    before = source.lstat()

    _require(
        stat.S_ISREG(before.st_mode)
        and before.st_size == entry.size,
        "Source file changed.",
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
        _require(
            _identity(os.fstat(reader.fileno()))
            == _identity(before),
            "Source file identity changed.",
        )

        output = os.open(
            destination,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
        )

        with os.fdopen(output, "wb") as writer:
            while True:
                chunk = reader.read(CHUNK_SIZE)

                if not chunk:
                    break

                total += len(chunk)

                _require(
                    total <= entry.size,
                    "Source file size exceeded.",
                )

                digest.update(chunk)
                writer.write(chunk)

            _require(
                total == entry.size
                and digest.hexdigest()
                == entry.sha256,
                "Transferred file digest mismatch.",
            )

            _require(
                _identity(os.fstat(reader.fileno()))
                == _identity(before)
                and _identity(source.lstat())
                == _identity(before),
                "Source file changed during transfer.",
            )

            os.fchmod(
                writer.fileno(), entry.mode
            )

            writer.flush()
            os.fsync(writer.fileno())

    _sync_directory(destination.parent)

    return total


def _validate_source(root, sandbox, staging):
    _require(
        isinstance(root, Path)
        and root.is_absolute()
        and root.resolve(strict=True) == root
        and root.is_dir()
        and sandbox in root.parents,
        "Isolated source directory required.",
    )

    protected = (
        staging.program.target,
        staging.runtime.target,
        staging.program.workspace,
        staging.runtime.workspace,
        staging.control,
    )

    for path in protected:
        _require(
            root != path
            and root not in path.parents
            and path not in root.parents,
            "Source overlaps protected directory.",
        )


def transfer_isolated_restore_staging(
    sandbox,
    staging,
    source_program,
    source_runtime,
    *,
    reserve_bytes=DEFAULT_RESERVE,
    progress=None,
):
    """Copy and verify prepared data without exchanging targets."""

    try:
        verify_isolated_restore_staging(
            sandbox, staging
        )

        _require(
            progress is None or callable(progress),
            "Invalid progress callback.",
        )

        for root in (
            source_program, source_runtime
        ):
            _validate_source(
                root, sandbox, staging
            )

        _require(
            source_program != source_runtime
            and source_program not in source_runtime.parents
            and source_runtime not in source_program.parents,
            "Overlapping source directories.",
        )

        for scope in (
            staging.program,
            staging.runtime,
        ):
            _require(
                not any(scope.incoming.iterdir())
                and not any(scope.rollback.iterdir()),
                "Existing staging data retained.",
            )

        manifest = prepare_backup_manifest(
            source_program, source_runtime
        )

        _require(
            not manifest.excluded,
            "Excluded source content rejected.",
        )

        _check_space(
            staging, manifest, reserve_bytes
        )

        sources = {
            "program": source_program,
            "runtime": source_runtime,
        }

        destinations = {
            "program": staging.program.incoming,
            "runtime": staging.runtime.incoming,
        }

        directories = []
        transferred_bytes = 0
        transferred_files = 0

        entries = sorted(
            manifest.entries,
            key=lambda entry: (
                len(Path(entry.relative_path).parts),
                entry.scope,
                entry.relative_path,
            ),
        )

        for index, entry in enumerate(entries, 1):
            verify_isolated_restore_staging(
                sandbox, staging
            )

            relative = Path(entry.relative_path)

            _require(
                not relative.is_absolute()
                and ".." not in relative.parts
                and bool(relative.parts),
                "Invalid transfer path.",
            )

            source = (
                sources[entry.scope] / relative
            )

            destination = (
                destinations[entry.scope] / relative
            )

            _require(
                source.parent.resolve(strict=True)
                == source.parent
                and destination.parent.resolve(
                    strict=True
                ) == destination.parent,
                "Symbolic transfer parent rejected.",
            )

            if entry.kind == "directory":
                destination.mkdir(mode=0o700)

                directories.append(
                    (destination, entry.mode)
                )

                _sync_directory(destination.parent)

            elif entry.kind == "file":
                transferred_bytes += _copy_file(
                    source, destination, entry
                )

                transferred_files += 1

            elif entry.kind == "symlink":
                _require(
                    source.is_symlink()
                    and os.readlink(source)
                    == entry.link_target,
                    "Source symbolic link changed.",
                )

                destination.symlink_to(
                    entry.link_target
                )

                _sync_directory(destination.parent)

            else:
                raise RestoreStagingTransferError(
                    "Unsupported transfer entry."
                )

            if progress is not None:
                progress(
                    "restore_staging_transfer",
                    index,
                    len(entries),
                )

        for directory, mode in reversed(directories):
            _require(
                directory.resolve(strict=True)
                == directory,
                "Staging directory changed.",
            )

            descriptor = os.open(
                directory,
                os.O_RDONLY
                | os.O_DIRECTORY
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
            )

            try:
                os.fchmod(descriptor, mode)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

        verify_isolated_restore_staging(
            sandbox, staging
        )

        _require(
            prepare_backup_manifest(
                source_program, source_runtime
            ) == manifest,
            "Source manifest changed.",
        )

        copied = prepare_backup_manifest(
            staging.program.incoming,
            staging.runtime.incoming,
        )

        _require(
            copied.document == manifest.document
            and copied.sha256 == manifest.sha256,
            "Staging manifest mismatch.",
        )

        _require(
            transferred_bytes == manifest.total_bytes
            and transferred_files == manifest.file_count,
            "Transfer accounting mismatch.",
        )

        return RestoreStagingTransferResult(
            manifest_sha256=manifest.sha256,
            transferred_bytes=transferred_bytes,
            transferred_files=transferred_files,
        )

    except RestoreStagingTransferError:
        raise

    except Exception as exc:
        raise RestoreStagingTransferError(
            "Staging transfer failed; "
            "existing evidence retained."
        ) from exc
