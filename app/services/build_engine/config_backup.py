"""Standalone, content-addressed configuration backups."""

import hashlib
import json
import os
import re
import stat
from contextlib import contextmanager
from uuid import uuid4

from pathlib import Path

from .config_editor import (
    ConfigEditorError,
    MAX_CONFIG_BYTES,
    validate_content,
)

from .config_workspace import (
    configuration_access,
    identity,
)


MAX_BACKUP_BYTES = 16 * MAX_CONFIG_BYTES

HEX32 = re.compile(r"[0-9a-f]{32}")
HEX64 = re.compile(r"[0-9a-f]{64}")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate_id(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ConfigEditorError("Invalid backup identifier.")


def canonical(data):
    return json.dumps(
        data,
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")


@contextmanager
def open_backup_directory(root, create=False):
    root = Path(root).absolute()

    if ".." in root.parts or root == Path("/"):
        raise ConfigEditorError("Invalid backup directory.")

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    fd = os.open("/", flags)

    try:
        for part in root.parts[1:]:
            if create:
                try:
                    os.mkdir(
                        part,
                        mode=0o700,
                        dir_fd=fd,
                    )
                except FileExistsError:
                    pass

            try:
                next_fd = os.open(
                    part,
                    flags,
                    dir_fd=fd,
                )
            except NotADirectoryError as exc:
                raise ConfigEditorError(
                    "Unsafe backup directory."
                ) from exc

            os.close(fd)
            fd = next_fd

        yield fd

    finally:
        os.close(fd)


def make_backup(build_id, content, script):
    validate_id(build_id, HEX32)

    header_bytes = validate_content(content)
    script_bytes = validate_content(script)

    return {
        "schema_version": 1,
        "build_id": build_id,
        "config_h": content,
        "config_sh": script,
        "config_h_sha256": digest(header_bytes),
        "config_sh_sha256": digest(script_bytes),
    }


def verify_backup(data, backup_id):
    validate_id(backup_id, HEX64)

    if not isinstance(data, dict):
        raise ConfigEditorError("Invalid backup format.")

    expected_keys = {
        "schema_version",
        "build_id",
        "config_h",
        "config_sh",
        "config_h_sha256",
        "config_sh_sha256",
    }

    if set(data) != expected_keys:
        raise ConfigEditorError("Invalid backup fields.")

    if (
        type(data["schema_version"]) is not int
        or data["schema_version"] != 1
    ):
        raise ConfigEditorError(
            "Unsupported backup version."
        )

    expected = make_backup(
        data["build_id"],
        data["config_h"],
        data["config_sh"],
    )

    if expected != data:
        raise ConfigEditorError(
            "Backup checksum mismatch."
        )

    if digest(canonical(expected)) != backup_id:
        raise ConfigEditorError(
            "Backup identity mismatch."
        )

    return expected


def verify_backup_directory(root, directory_fd):
    original = os.fstat(directory_fd)

    with open_backup_directory(root) as current_fd:
        current = os.fstat(current_fd)

        if (
            original.st_dev,
            original.st_ino,
        ) != (
            current.st_dev,
            current.st_ino,
        ):
            raise ConfigEditorError(
                "Backup directory changed during operation."
            )


def load_backup_at(directory_fd, backup_id):
    validate_id(backup_id, HEX64)

    name = f"{backup_id}.json"

    fd = os.open(
        name,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory_fd,
    )

    try:
        before = os.fstat(fd)

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
        ):
            raise ConfigEditorError(
                "Unsafe backup file."
            )

        if before.st_size > MAX_BACKUP_BYTES:
            raise ConfigEditorError(
                "Backup exceeds size limit."
            )

        stream = os.fdopen(fd, "rb")

    except BaseException:
        os.close(fd)
        raise

    with stream:
        raw = stream.read(MAX_BACKUP_BYTES + 1)
        after = os.fstat(stream.fileno())

        current = os.stat(
            name,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )

        if (
            len(raw) > MAX_BACKUP_BYTES
            or len(raw) != before.st_size
            or identity(before) != identity(after)
            or identity(before) != identity(current)
        ):
            raise ConfigEditorError(
                "Backup changed during read."
            )

    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise ConfigEditorError(
            "Invalid backup JSON."
        ) from exc

    return verify_backup(data, backup_id)


def load_config_backup(root, backup_id):
    validate_id(backup_id, HEX64)

    with open_backup_directory(root) as directory_fd:
        return load_backup_at(
            directory_fd,
            backup_id,
        )


def save_config_backup(root, build_id, content, script):
    data = make_backup(build_id, content, script)

    raw = canonical(data)
    backup_id = digest(raw)

    if len(raw) > MAX_BACKUP_BYTES:
        raise ConfigEditorError(
            "Backup exceeds size limit."
        )

    target = f"{backup_id}.json"
    reused = False

    with open_backup_directory(
        root,
        create=True,
    ) as directory_fd:

        temporary = (
            ".config-backup-"
            + uuid4().hex
            + ".tmp"
        )

        fd = os.open(
            temporary,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory_fd,
        )

        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())

            try:
                os.link(
                    temporary,
                    target,
                    src_dir_fd=directory_fd,
                    dst_dir_fd=directory_fd,
                    follow_symlinks=False,
                )
            except FileExistsError:
                reused = True

        finally:
            os.unlink(
                temporary,
                dir_fd=directory_fd,
            )

        stored = load_backup_at(
            directory_fd,
            backup_id,
        )

        if stored != data:
            raise ConfigEditorError(
                "Stored backup verification failed."
            )

        os.fsync(directory_fd)

        verify_backup_directory(
            root,
            directory_fd,
        )

    return {
        "backup_id": backup_id,
        "build_id": build_id,
        "config_h_sha256": data["config_h_sha256"],
        "config_sh_sha256": data["config_sh_sha256"],
        "reused": reused,
        "verified": True,
        "workspace_modified": False,
    }


def backup_build_configuration(
    build_id,
    *,
    backup_dir,
    **access,
):
    with configuration_access(
        build_id,
        **access,
    ) as files:
        content, script = files

        return save_config_backup(
            backup_dir,
            build_id,
            content,
            script,
        )
