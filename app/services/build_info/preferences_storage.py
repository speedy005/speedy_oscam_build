"""Atomic storage of build information preferences."""

import json
import os
import secrets
import stat

from .settings import BuildInfoError
from .preferences import BrandingPreferences
from .backup_storage import _open_directory, _unique_object


PREFERENCES_FILE = "preferences.json"
MAX_PREFERENCES_BYTES = 64 * 1024


def _validate_file(info):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_size > MAX_PREFERENCES_BYTES
    ):
        raise BuildInfoError("Unsafe preferences file")


def load_preferences(directory):
    directory_fd = None

    try:
        directory_fd = _open_directory(directory)

        try:
            fd = os.open(
                PREFERENCES_FILE,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
                dir_fd=directory_fd,
            )
        except FileNotFoundError:
            return BrandingPreferences()

        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            _validate_file(before)

            data = stream.read(
                MAX_PREFERENCES_BYTES + 1
            )

            after = os.fstat(stream.fileno())

            if (
                len(data) > MAX_PREFERENCES_BYTES
                or len(data) != before.st_size
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
            ):
                raise BuildInfoError(
                    "Preferences changed during read"
                )

        decoded = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique_object,
        )

        return BrandingPreferences.from_dict(decoded)

    except (
        OSError,
        UnicodeError,
        json.JSONDecodeError,
        RecursionError,
    ) as exc:
        raise BuildInfoError(
            f"Cannot load preferences: {exc}"
        ) from exc

    finally:
        if directory_fd is not None:
            os.close(directory_fd)


def save_preferences(directory, preferences):
    if not isinstance(
        preferences, BrandingPreferences
    ):
        raise BuildInfoError("Invalid preferences")

    data = (
        json.dumps(
            preferences.to_dict(),
            indent=2,
            ensure_ascii=True,
            sort_keys=True,
        ) + "\n"
    ).encode("utf-8")

    if len(data) > MAX_PREFERENCES_BYTES:
        raise BuildInfoError("Preferences too large")

    directory_fd = None
    temporary_name = None

    try:
        directory_fd = _open_directory(directory)

        try:
            existing = os.stat(
                PREFERENCES_FILE,
                dir_fd=directory_fd,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            existing = None

        if existing is not None:
            _validate_file(existing)

        candidate = (
            ".preferences-"
            + secrets.token_hex(16)
            + ".tmp"
        )

        fd = os.open(
            candidate,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
            dir_fd=directory_fd,
        )

        temporary_name = candidate

        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

        os.replace(
            temporary_name,
            PREFERENCES_FILE,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
        )

        temporary_name = None

        os.fsync(directory_fd)

    except OSError as exc:
        raise BuildInfoError(
            f"Cannot save preferences: {exc}"
        ) from exc

    finally:
        if directory_fd is not None:
            try:
                if temporary_name is not None:
                    try:
                        os.unlink(
                            temporary_name,
                            dir_fd=directory_fd,
                        )
                    except FileNotFoundError:
                        pass
            finally:
                os.close(directory_fd)
