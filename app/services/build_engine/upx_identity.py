"""Identity binding for verified OSCam build artifacts."""

from dataclasses import dataclass
import hashlib
import os
import re
import stat


MAX_ARTIFACT_BYTES = 512 * 1024 * 1024

_BINARY_NAME = re.compile(
    r"oscam-[A-Za-z0-9_.+@-]{1,200}\Z"
)

_DIRECTORY_FLAGS = (
    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
)

_FILE_FLAGS = (
    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
)


@dataclass(frozen=True, slots=True)
class ArtifactIdentity:
    name: str
    location: str
    device: int
    inode: int
    size: int
    mode: int
    owner: int
    links: int
    mtime_ns: int
    ctime_ns: int
    sha256: str


def _validate_name(name):
    if type(name) is not str or not _BINARY_NAME.fullmatch(name):
        raise ValueError("Invalid OSCam artifact name")


def _validate_info(info):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_nlink != 1
        or not 0 < info.st_size <= MAX_ARTIFACT_BYTES
    ):
        raise ValueError("Invalid OSCam artifact")


def _metadata(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def capture_artifact_identity(fd, name, location):
    """Hash a pinned regular ELF file without changing its offset."""

    _validate_name(name)

    if location not in ("Distribution", "."):
        raise ValueError("Invalid artifact location")

    before = os.fstat(fd)
    _validate_info(before)

    if os.pread(fd, 4, 0) != b"\x7fELF":
        raise ValueError("Artifact is not ELF")

    digest = hashlib.sha256()
    offset = 0

    while offset < before.st_size:
        chunk = os.pread(
            fd,
            min(1024 * 1024, before.st_size - offset),
            offset,
        )

        if not chunk:
            raise ValueError("Artifact truncated during hashing")

        digest.update(chunk)
        offset += len(chunk)

    if os.pread(fd, 1, offset):
        raise ValueError("Artifact grew during hashing")

    after = os.fstat(fd)

    if _metadata(before) != _metadata(after):
        raise ValueError("Artifact changed during hashing")

    return ArtifactIdentity(
        name,
        location,
        *_metadata(before),
        digest.hexdigest(),
    )


def require_artifact_identity(fd, expected, *, name, location):
    """Reject any file not matching the expected identity."""

    if type(expected) is not ArtifactIdentity:
        raise ValueError("Missing or invalid artifact identity")

    actual = capture_artifact_identity(fd, name, location)

    if actual != expected:
        raise ValueError("Verified artifact identity mismatch")

    return actual


def capture_workspace_identity(workspace_fd, name):
    """Use the same artifact priority as original publication."""

    _validate_name(name)

    if not stat.S_ISDIR(os.fstat(workspace_fd).st_mode):
        raise ValueError("Invalid workspace descriptor")

    distribution_fd = None

    try:
        try:
            distribution_fd = os.open(
                "Distribution",
                _DIRECTORY_FLAGS,
                dir_fd=workspace_fd,
            )
        except FileNotFoundError:
            pass

        locations = []

        if distribution_fd is not None:
            locations.append(
                (distribution_fd, "Distribution")
            )

        locations.append((workspace_fd, "."))

        for directory_fd, location in locations:
            try:
                fd = os.open(
                    name,
                    _FILE_FLAGS,
                    dir_fd=directory_fd,
                )
            except FileNotFoundError:
                continue

            try:
                identity = capture_artifact_identity(
                    fd, name, location
                )

                named = os.stat(
                    name,
                    dir_fd=directory_fd,
                    follow_symlinks=False,
                )

                if _metadata(named) != _metadata(os.fstat(fd)):
                    raise ValueError("Artifact path changed")

                return identity

            finally:
                os.close(fd)

        raise FileNotFoundError(name)

    finally:
        if distribution_fd is not None:
            os.close(distribution_fd)
