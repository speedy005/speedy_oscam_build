"""Persistent, integrity-checked branding backups."""

from hashlib import sha256
from pathlib import Path
import json
import os
import re
import stat
import tempfile

from .settings import BuildInfoError
from .backup_bundle import BrandingBackupBundle


MAX_BACKUP_BYTES = 48 * 1024 * 1024


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise BuildInfoError("Duplicate JSON key")

        result[key] = value

    return result


def _open_directory(directory):
    path = Path(directory).absolute()

    if ".." in path.parts:
        raise BuildInfoError("Invalid backup directory")

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    fd = os.open("/", flags)

    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child

        return fd

    except BaseException:
        os.close(fd)
        raise


def serialize_bundle(bundle):
    if not isinstance(bundle, BrandingBackupBundle):
        raise BuildInfoError("Invalid backup bundle")

    data = json.dumps(
        bundle.to_dict(),
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")

    if len(data) > MAX_BACKUP_BYTES:
        raise BuildInfoError("Backup too large")

    return data


def bundle_id(bundle):
    return sha256(serialize_bundle(bundle)).hexdigest()


def _read_backup(directory_fd, filename):
    fd = os.open(
        filename,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory_fd,
    )

    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size > MAX_BACKUP_BYTES
        ):
            raise BuildInfoError("Invalid backup file")

        data = stream.read(MAX_BACKUP_BYTES + 1)
        after = os.fstat(stream.fileno())

        if (
            len(data) > MAX_BACKUP_BYTES
            or len(data) != before.st_size
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
        ):
            raise BuildInfoError("Backup changed during read")

    return data


def save_bundle(directory, bundle):
    data = serialize_bundle(bundle)
    backup_id = sha256(data).hexdigest()
    filename = backup_id + ".json"

    directory_fd = None
    temporary_name = None

    try:
        directory_fd = _open_directory(directory)

        try:
            existing = _read_backup(
                directory_fd, filename
            )
        except FileNotFoundError:
            existing = None

        if existing is not None:
            if existing != data:
                raise BuildInfoError(
                    "Existing backup is corrupted"
                )

            return backup_id

        import secrets

        temporary_name = (
            ".branding-" + secrets.token_hex(16) + ".tmp"
        )

        fd = os.open(
            temporary_name,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory_fd,
        )

        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

        try:
            os.link(
                temporary_name,
                filename,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
                follow_symlinks=False,
            )
        except FileExistsError:
            existing = _read_backup(
                directory_fd, filename
            )

            if existing != data:
                raise BuildInfoError(
                    "Conflicting backup file"
                )

        os.unlink(
            temporary_name,
            dir_fd=directory_fd,
        )
        temporary_name = None

        os.fsync(directory_fd)

        return backup_id

    except OSError as exc:
        raise BuildInfoError(
            f"Cannot save branding backup: {exc}"
        ) from exc

    finally:
        if directory_fd is not None:
            try:
                if temporary_name is not None:
                    os.unlink(
                        temporary_name,
                        dir_fd=directory_fd,
                    )
            finally:
                os.close(directory_fd)


def load_bundle(
    directory,
    backup_id,
    *,
    source_id,
    revision,
):
    if (
        not isinstance(backup_id, str)
        or re.fullmatch(r"[0-9a-f]{64}", backup_id) is None
    ):
        raise BuildInfoError("Invalid backup ID")

    directory_fd = None

    try:
        directory_fd = _open_directory(directory)

        data = _read_backup(
            directory_fd,
            backup_id + ".json",
        )

        if sha256(data).hexdigest() != backup_id:
            raise BuildInfoError("Backup integrity mismatch")

        decoded = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique_object,
        )

        bundle = BrandingBackupBundle.from_dict(decoded)
        bundle.verify_identity(source_id, revision)

        return bundle

    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BuildInfoError(
            f"Cannot load branding backup: {exc}"
        ) from exc

    finally:
        if directory_fd is not None:
            os.close(directory_fd)
