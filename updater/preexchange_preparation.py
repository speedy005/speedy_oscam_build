"""Recover publication of the installed stage before the exchange journal."""

from contextlib import ExitStack, suppress
import json
import os
import stat
from uuid import uuid4

from installer.download_storage import _open_private_directory
from installer.native_directory_exchange import rename_noreplace
from updater.atomic_program_update import ProgramExchangeError, _identity

_RECORD = ".speedy-stage-preparation.json"


def _clear(parent):
    os.unlink(_RECORD, dir_fd=parent)
    os.fsync(parent)


def recover_stage(parent_path, destinations):
    """Retain interrupted stage directories under unique quarantine names."""
    with ExitStack() as stack:
        parent = _open_private_directory(parent_path)
        stack.callback(os.close, parent)
        try:
            fd = os.open(_RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            return
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or not 0 < info.st_size <= 8192
            ):
                raise ProgramExchangeError("Unsafe stage preparation journal.")
            entries = json.loads(stream.read(8193))
        if (
            not isinstance(entries, list) or len(entries) != len(destinations)
            or any(
                not isinstance(entry, dict) or set(entry) != {"path", "identity"}
                or entry["path"] != str(path)
                or not isinstance(entry["identity"], list) or len(entry["identity"]) != 2
                or any(type(value) is not int or value < 0 for value in entry["identity"])
                for entry, path in zip(entries, destinations)
            )
        ):
            raise ProgramExchangeError("Unknown stage preparation journal.")
        present = []
        for entry, path in zip(entries, destinations):
            directory = _open_private_directory(path.parent)
            stack.callback(os.close, directory)
            try:
                identity = _identity(os.stat(path.name, dir_fd=directory, follow_symlinks=False))
            except FileNotFoundError:
                continue
            if identity != entry["identity"]:
                raise ProgramExchangeError("Interrupted stage directory changed.")
            present.append((directory, path.name))
        for directory, name in present:
            quarantine = f".speedy-stage-recovery-{uuid4().hex}"
            rename_noreplace(directory, os.fsencode(name), directory, os.fsencode(quarantine))
            os.fsync(directory)
        _clear(parent)


def publish_stage(parent_path, moves):
    """Record every move before publishing the first stage directory."""
    with ExitStack() as stack:
        parent = _open_private_directory(parent_path)
        stack.callback(os.close, parent)
        entries = []
        anchored = []
        for origin, target in moves:
            source = _open_private_directory(origin.parent)
            destination = _open_private_directory(target.parent)
            stack.callback(os.close, source)
            stack.callback(os.close, destination)
            identity = _identity(os.stat(origin.name, dir_fd=source, follow_symlinks=False))
            if identity[0] != os.fstat(destination).st_dev:
                raise ProgramExchangeError("Stage directories require the same filesystem.")
            entries.append({"path": str(target), "identity": identity})
            anchored.append((source, origin.name, destination, target.name))
        temporary = f".speedy-stage-{uuid4().hex}.tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                json.dump(entries, stream)
                stream.flush()
                os.fsync(stream.fileno())
            rename_noreplace(parent, os.fsencode(temporary), parent, os.fsencode(_RECORD))
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=parent)
        os.fsync(parent)
        for source, origin, destination, target in anchored:
            rename_noreplace(source, os.fsencode(origin), destination, os.fsencode(target))
            os.fsync(destination)
            os.fsync(source)
        _clear(parent)
