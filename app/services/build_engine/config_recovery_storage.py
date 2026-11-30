"""Persistent configuration recovery records."""

import json
import os
import stat

from contextlib import contextmanager

from .config_backup import (
    HEX32,
    HEX64,
    validate_id,
    open_backup_directory,
    verify_backup_directory,
)

from .config_editor import ConfigEditorError


MAX_RECORD_BYTES = 8192

RECORD_FIELDS = {
    "schema_version",
    "build_id",
    "backup_id",
    "original_sha256",
    "rules_sha256",
    "recipe_sha256",
    "candidate_sha256",
    "recovery_required",
}


def validate_recovery_record(record):
    if not isinstance(record, dict):
        raise ConfigEditorError("Invalid recovery record.")

    if set(record) != RECORD_FIELDS:
        raise ConfigEditorError("Invalid recovery fields.")

    if (
        type(record["schema_version"]) is not int
        or record["schema_version"] != 1
    ):
        raise ConfigEditorError("Unsupported recovery schema.")

    if record["recovery_required"] is not True:
        raise ConfigEditorError("Invalid recovery state.")

    validate_id(record["build_id"], HEX32)

    for key in (
        "backup_id",
        "original_sha256",
        "rules_sha256",
        "recipe_sha256",
        "candidate_sha256",
    ):
        validate_id(record[key], HEX64)

    if (
        record["original_sha256"]
        == record["candidate_sha256"]
    ):
        raise ConfigEditorError(
            "Recovery requires a configuration change."
        )

    return dict(record)


def make_recovery_record(
    build_id,
    *,
    backup_id,
    original_sha256,
    rules_sha256,
    recipe_sha256,
    candidate_sha256,
):
    return validate_recovery_record({
        "schema_version": 1,
        "build_id": build_id,
        "backup_id": backup_id,
        "original_sha256": original_sha256,
        "rules_sha256": rules_sha256,
        "recipe_sha256": recipe_sha256,
        "candidate_sha256": candidate_sha256,
        "recovery_required": True,
    })


def unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ConfigEditorError(
                "Duplicate recovery field."
            )

        result[key] = value

    return result


def read_record_at(directory_fd, build_id):
    validate_id(build_id, HEX32)

    name = f"{build_id}.json"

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
            or before.st_size > MAX_RECORD_BYTES
        ):
            raise ConfigEditorError(
                "Unsafe recovery record."
            )

        data = bytearray()

        while len(data) <= MAX_RECORD_BYTES:
            chunk = os.read(
                fd,
                MAX_RECORD_BYTES + 1 - len(data),
            )

            if not chunk:
                break

            data.extend(chunk)

        after = os.fstat(fd)

        current = os.stat(
            name,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )

        def identity(info):
            return (
                info.st_dev,
                info.st_ino,
                info.st_mode,
                info.st_nlink,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        if (
            len(data) > MAX_RECORD_BYTES
            or len(data) != before.st_size
            or identity(before) != identity(after)
            or identity(before) != identity(current)
        ):
            raise ConfigEditorError(
                "Recovery record changed during read."
            )

        try:
            record = json.loads(
                data,
                object_pairs_hook=unique_object,
            )
        except (ValueError, UnicodeError) as exc:
            raise ConfigEditorError(
                "Invalid recovery record encoding."
            ) from exc

        record = validate_recovery_record(record)

        if record["build_id"] != build_id:
            raise ConfigEditorError(
                "Recovery build identity mismatch."
            )

        return record

    finally:
        os.close(fd)


def load_recovery_record(root, build_id):
    validate_id(build_id, HEX32)

    with open_backup_directory(root) as directory_fd:
        name = f"{build_id}.json"

        try:
            os.stat(
                name,
                dir_fd=directory_fd,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            try:
                verify_backup_directory(root, directory_fd)
            except FileNotFoundError as exc:
                raise ConfigEditorError(
                    "Recovery directory disappeared."
                ) from exc

            raise

        try:
            record = read_record_at(directory_fd, build_id)
            verify_backup_directory(root, directory_fd)
        except FileNotFoundError as exc:
            raise ConfigEditorError(
                "Recovery record disappeared during read."
            ) from exc

        return record


def save_recovery_record(root, record):
    """Caller must hold the corresponding workspace lock."""

    record = validate_recovery_record(record)

    data = json.dumps(
        record,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    if len(data) > MAX_RECORD_BYTES:
        raise ConfigEditorError("Recovery record too large.")

    name = f"{record['build_id']}.json"

    with open_backup_directory(
        root, create=True
    ) as directory_fd:

        fd = os.open(
            name,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory_fd,
        )

        try:
            remaining = memoryview(data)

            while remaining:
                written = os.write(fd, remaining)

                if written <= 0:
                    raise OSError("Recovery write failed.")

                remaining = remaining[written:]

            os.fsync(fd)

        finally:
            os.close(fd)

        os.fsync(directory_fd)

        verified = read_record_at(
            directory_fd,
            record["build_id"],
        )

        if verified != record:
            raise ConfigEditorError(
                "Recovery verification failed."
            )

        verify_backup_directory(root, directory_fd)

        return verified


def recovery_status(root, build_id):
    """Fail closed when recovery storage cannot be verified."""

    validate_id(build_id, HEX32)

    try:
        record = load_recovery_record(root, build_id)

    except FileNotFoundError:
        return {
            "build_id": build_id,
            "status": "clear",
            "recovery_required": False,
            "record": None,
        }

    except (OSError, ValueError):
        return {
            "build_id": build_id,
            "status": "unavailable",
            "recovery_required": True,
            "record": None,
        }

    return {
        "build_id": build_id,
        "status": "pending",
        "recovery_required": True,
        "record": record,
    }


def require_recovery_clear(root, build_id):
    status = recovery_status(root, build_id)

    if status["recovery_required"]:
        raise ConfigEditorError(
            "Configuration recovery required."
        )

    return status


def complete_recovery_record(
    root,
    expected_record,
    *,
    actual_sha256,
    actual_rules_sha256,
    actual_recipe_sha256,
):
    """Finalize a verified transaction under the workspace lock.

    Actual checksums must originate from a fresh server-side
    workspace inspection, never directly from client input.
    """

    expected = validate_recovery_record(expected_record)

    for value in (
        actual_sha256,
        actual_rules_sha256,
        actual_recipe_sha256,
    ):
        validate_id(value, HEX64)

    if actual_rules_sha256 != expected["rules_sha256"]:
        raise ConfigEditorError(
            "Configuration rules changed."
        )

    if actual_recipe_sha256 != expected["recipe_sha256"]:
        raise ConfigEditorError(
            "Toolchain recipe changed."
        )

    if actual_sha256 == expected["candidate_sha256"]:
        outcome = "candidate_verified"

    elif actual_sha256 == expected["original_sha256"]:
        outcome = "original_verified"

    else:
        raise ConfigEditorError(
            "Unknown configuration state. Recovery required."
        )

    build_id = expected["build_id"]
    name = f"{build_id}.json"

    with open_backup_directory(root) as directory_fd:
        current = read_record_at(directory_fd, build_id)

        if current != expected:
            raise ConfigEditorError(
                "Recovery record changed."
            )

        verify_backup_directory(root, directory_fd)

        os.unlink(name, dir_fd=directory_fd)

        try:
            os.fsync(directory_fd)
            verify_backup_directory(root, directory_fd)

        except (OSError, ValueError) as exc:
            try:
                save_recovery_record(root, expected)
            except (OSError, ValueError):
                pass

            raise ConfigEditorError(
                "Recovery completion could not be verified."
            ) from exc

    return {
        "build_id": build_id,
        "successful": True,
        "outcome": outcome,
        "recovery_required": False,
        "workspace_modified": False,
    }
