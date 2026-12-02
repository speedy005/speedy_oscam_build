"""Store private, manually replayable build commands."""

import fcntl
import os
import re
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path

from .nitro_buildcmd import render_build_command


_BUILD_ID = re.compile(r"[0-9a-f]{32}\Z")
_COMMAND_NAME = re.compile(r"[0-9a-f]{32}\.cmd\Z")
_LAST = "lastbuild.cmd"
_LOCK = ".buildcmd.lock"

_DIRECTORY_FLAGS = (
    os.O_RDONLY
    | os.O_DIRECTORY
    | os.O_NOFOLLOW
    | os.O_CLOEXEC
)


def _require_private_directory(fd):
    info = os.fstat(fd)

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("Unsafe build command directory.")


@contextmanager
def _open_storage(directory, *, create):
    if (
        not isinstance(directory, Path)
        or not directory.is_absolute()
        or directory == Path("/")
        or ".." in directory.parts
    ):
        raise ValueError("Invalid build command directory.")

    fd = os.open("/", _DIRECTORY_FLAGS)

    try:
        for index, component in enumerate(directory.parts[1:]):
            final = index == len(directory.parts) - 2

            if final and create:
                try:
                    os.mkdir(component, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass

            child = os.open(
                component,
                _DIRECTORY_FLAGS,
                dir_fd=fd,
            )

            os.close(fd)
            fd = child

        _require_private_directory(fd)
        yield fd

    finally:
        os.close(fd)


@contextmanager
def _locked_storage(fd):
    lock_fd = os.open(
        _LOCK,
        os.O_RDWR
        | os.O_CREAT
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        0o600,
        dir_fd=fd,
    )

    try:
        info = os.fstat(lock_fd)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("Unsafe build command lock.")

        fcntl.flock(lock_fd, fcntl.LOCK_EX)

        named = os.stat(
            _LOCK,
            dir_fd=fd,
            follow_symlinks=False,
        )

        if (named.st_dev, named.st_ino) != (
            info.st_dev, info.st_ino
        ):
            raise ValueError("Build command lock changed.")

        yield

    finally:
        os.close(lock_fd)


def _validate_last(fd):
    try:
        info = os.stat(
            _LAST,
            dir_fd=fd,
            follow_symlinks=False,
        )
    except FileNotFoundError:
        return None

    if (
        not stat.S_ISLNK(info.st_mode)
        or info.st_uid != os.geteuid()
    ):
        raise ValueError("Foreign lastbuild.cmd entry.")

    target = os.readlink(_LAST, dir_fd=fd)

    if not _COMMAND_NAME.fullmatch(target):
        raise ValueError("Unsafe lastbuild.cmd target.")

    target_info = os.stat(
        target,
        dir_fd=fd,
        follow_symlinks=False,
    )

    if (
        not stat.S_ISREG(target_info.st_mode)
        or target_info.st_uid != os.geteuid()
        or target_info.st_nlink != 1
        or stat.S_IMODE(target_info.st_mode) != 0o700
    ):
        raise ValueError("Unsafe previous build command.")

    return target


def store_build_command(
    directory: Path,
    build_id: str,
    command: list[str],
    *,
    workdir: Path,
) -> Path:
    if (
        type(build_id) is not str
        or not _BUILD_ID.fullmatch(build_id)
    ):
        raise ValueError("Invalid build ID.")

    payload = render_build_command(
        command,
        workdir=workdir,
    ).encode("utf-8")

    if not 0 < len(payload) <= 1024 * 1024:
        raise ValueError("Invalid build command size.")

    name = build_id + ".cmd"

    with _open_storage(directory, create=True) as fd:
        with _locked_storage(fd):
            previous = _validate_last(fd)

            temporary = ".command-" + uuid.uuid4().hex
            pointer = ".pointer-" + uuid.uuid4().hex

            temporary_created = False
            pointer_created = False

            try:
                output = os.open(
                    temporary,
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | os.O_NOFOLLOW
                    | os.O_CLOEXEC,
                    0o700,
                    dir_fd=fd,
                )

                temporary_created = True

                with os.fdopen(output, "wb") as stream:
                    if stream.write(payload) != len(payload):
                        raise OSError("Incomplete command write.")

                    stream.flush()
                    os.fchmod(stream.fileno(), 0o700)
                    os.fsync(stream.fileno())

                os.link(
                    temporary,
                    name,
                    src_dir_fd=fd,
                    dst_dir_fd=fd,
                    follow_symlinks=False,
                )

                os.unlink(temporary, dir_fd=fd)
                temporary_created = False

                os.fsync(fd)

                if _validate_last(fd) != previous:
                    raise ValueError("Last command changed.")

                if previous is None:
                    os.symlink(name, _LAST, dir_fd=fd)
                else:
                    os.symlink(name, pointer, dir_fd=fd)
                    pointer_created = True

                    os.replace(
                        pointer,
                        _LAST,
                        src_dir_fd=fd,
                        dst_dir_fd=fd,
                    )

                    pointer_created = False

                os.fsync(fd)

            finally:
                if temporary_created:
                    os.unlink(temporary, dir_fd=fd)

                if pointer_created:
                    os.unlink(pointer, dir_fd=fd)

    return directory / name


def clear_last_build_command(directory: Path) -> bool:
    """Remove only a recognized pointer; preserve command history."""
    try:
        with _open_storage(directory, create=False) as fd:
            with _locked_storage(fd):
                if _validate_last(fd) is None:
                    return False

                os.unlink(_LAST, dir_fd=fd)
                os.fsync(fd)

                return True

    except FileNotFoundError:
        if not directory.exists() and not directory.is_symlink():
            return False

        raise
