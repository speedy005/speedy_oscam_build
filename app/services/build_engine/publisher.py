"""Publish completed OSCam binaries without overwriting existing files."""

import errno
import os
import re
import stat
import tempfile
from pathlib import Path

from app.core.config import ARTIFACT_DIR


_FILENAME = re.compile(r"(?:oscam|list_smargo)-[A-Za-z0-9_.+@-]{1,200}\Z")


def publish_binary(
    source: Path | int,
    filename: str,
    *,
    destination_dir: Path | None = None,
) -> Path:
    """Copy one regular binary and publish it exclusively."""
    if not isinstance(filename, str) or not _FILENAME.fullmatch(filename):
        raise ValueError("Ungültiger OSCam-Dateiname.")

    destination = Path(destination_dir) if destination_dir is not None else ARTIFACT_DIR
    destination.mkdir(parents=True, exist_ok=True)

    directory_info = destination.lstat()
    if not stat.S_ISDIR(directory_info.st_mode):
        raise ValueError("Binärverzeichnis ist kein reguläres Verzeichnis.")

    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if isinstance(source, int) and not isinstance(source, bool):
        source_fd = os.dup(source)
    else:
        source_fd = os.open(source, flags)
    temporary = None

    try:
        source_info = os.fstat(source_fd)
        if not stat.S_ISREG(source_info.st_mode):
            raise ValueError("Die Build-Ausgabe ist keine reguläre Datei.")
        if source_info.st_size == 0:
            raise ValueError("Die Build-Ausgabe ist leer.")

        with tempfile.NamedTemporaryFile(
            prefix=".oscam-publish-",
            dir=destination,
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            while True:
                chunk = os.read(source_fd, 1024 * 1024)
                if not chunk:
                    break
                stream.write(chunk)

            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), 0o600 | (source_info.st_mode & 0o111))

        final = destination / filename
        try:
            os.link(temporary, final, follow_symlinks=False)
        except FileExistsError as exc:
            raise FileExistsError(
                f"OSCam-Binärdatei existiert bereits: {filename}"
            ) from exc

        return final
    finally:
        os.close(source_fd)
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def archive_published_binary(binary, archive_dir):
    """Archive one published binary without overwriting files."""
    import hashlib
    import tarfile

    binary = Path(binary)
    archive_dir = Path(archive_dir)

    if not _FILENAME.fullmatch(binary.name):
        raise ValueError("Invalid OSCam binary name.")

    if binary.resolve(strict=True) != binary.absolute():
        raise ValueError("Unsafe binary path.")

    archive_dir.mkdir(parents=True, exist_ok=True)

    if (
        archive_dir.resolve(strict=True) != archive_dir.absolute()
        or not archive_dir.is_dir()
    ):
        raise ValueError("Unsafe archive directory.")

    final = archive_dir / (binary.name + ".tar.gz")
    temporary = None

    fd = os.open(
        binary,
        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
    )

    try:
        with os.fdopen(fd, "rb") as incoming:
            before = os.fstat(incoming.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or not 0 < before.st_size <= 512 * 1024 * 1024
            ):
                raise ValueError("Invalid binary file.")

            expected = hashlib.file_digest(
                incoming, "sha256"
            ).hexdigest()

            incoming.seek(0)

            with tempfile.NamedTemporaryFile(
                prefix=".oscam-archive-",
                dir=archive_dir,
                delete=False,
            ) as output:
                temporary = Path(output.name)

                with tarfile.open(
                    fileobj=output,
                    mode="w:gz",
                ) as archive:
                    member = tarfile.TarInfo(binary.name)
                    member.size = before.st_size
                    member.mode = 0o755
                    member.mtime = int(before.st_mtime)
                    archive.addfile(member, incoming)

                output.flush()
                os.fsync(output.fileno())

            with tarfile.open(temporary, "r:gz") as archive:
                members = archive.getmembers()

                if (
                    len(members) != 1
                    or members[0].name != binary.name
                    or not members[0].isfile()
                    or members[0].size != before.st_size
                ):
                    raise ValueError("Invalid archive inventory.")

                with archive.extractfile(members[0]) as stream:
                    actual = hashlib.file_digest(
                        stream, "sha256"
                    ).hexdigest()

                if actual != expected:
                    raise ValueError("Archive checksum mismatch.")

            after = os.fstat(incoming.fileno())

            if (
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
            ) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise ValueError("Binary changed during archiving.")

            os.link(
                temporary,
                final,
                follow_symlinks=False,
            )

            return final

    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
