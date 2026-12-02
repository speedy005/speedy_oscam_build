"""Isolated deployment of verified release files."""

from dataclasses import dataclass
from pathlib import Path
import os
import shutil
import stat
import tempfile

from installer.release_verification import VerifiedRelease
from installer.release_manifest import verify_manifest


@dataclass(frozen=True)
class DeploymentResult:
    program_root: Path
    version: str
    file_count: int
    files_verified: bool = True
    environment_created: bool = False
    installation_complete: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _identity(path):
    info = path.lstat()

    _require(
        path.resolve(strict=True) == path
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid(),
        "Unsafe deployment directory.",
    )

    return info.st_dev, info.st_ino



def _mkdir_private_parents(root, directory):
    """Create private deployment directories independent of umask."""
    relative = directory.relative_to(root)
    current = root

    for component in relative.parts:
        current = current / component

        try:
            current.mkdir(mode=0o700)
        except FileExistsError:
            pass

        info = current.lstat()

        _require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid()
            and current.resolve(strict=True) == current,
            "Unsafe deployment subdirectory.",
        )

        _require(
            stat.S_IMODE(info.st_mode) == 0o700,
            "Private deployment subdirectory required.",
        )


def _sync(path):
    fd = os.open(
        path,
        os.O_RDONLY | os.O_DIRECTORY
        | os.O_NOFOLLOW | os.O_CLOEXEC,
    )

    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def deploy_isolated_release(
    release,
    sandbox,
    *,
    confirmed=False,
    progress=None,
    managed=False,
):
    """Deploy release files without executing them."""

    _require(
        confirmed is True,
        "Explicit deployment confirmation required.",
    )

    _require(
        isinstance(release, VerifiedRelease),
        "Verified release required.",
    )

    _require(
        isinstance(sandbox, Path)
        and sandbox.is_absolute()
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent
            == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-install-integration-"
        ),
        "Isolated installation sandbox required.",
    )

    _require(
        stat.S_IMODE(sandbox.stat().st_mode) == 0o700,
        "Private installation sandbox required.",
    )

    _require(
        progress is None or callable(progress),
        "Invalid progress callback.",
    )

    _require(
        type(managed) is bool,
        "Invalid managed deployment option.",
    )

    source = release.root
    target = sandbox / "speedy_oscam_build"

    _require(
        source != target
        and source not in target.parents
        and target not in source.parents,
        "Release source overlaps installation target.",
    )

    sandbox_identity = _identity(sandbox)
    source_identity = _identity(source)

    _require(
        not os.path.lexists(target),
        "Installation target already exists.",
    )

    manifest = verify_manifest(
        source, release.manifest
    )

    _require(
        manifest.version == release.expectation.version,
        "Release version mismatch.",
    )

    records = tuple(manifest.files)

    for record in records:
        relative = Path(record.path)

        _require(
            not relative.is_absolute()
            and ".." not in relative.parts
            and relative.parts
            and relative.parts[0] not in {
                ".venv", ".git",
                "full-backup-archives",
            },
            "Unsafe deployment file.",
        )

    with tempfile.TemporaryDirectory(
        prefix=".install-pending-",
        dir=sandbox,
    ) as temporary:

        staging = Path(temporary)

        for index, record in enumerate(records, 1):
            incoming = source / record.path
            outgoing = staging / record.path

            _mkdir_private_parents(staging, outgoing.parent)

            _require(
                incoming.resolve(strict=True) == incoming,
                "Unsafe release source path.",
            )

            fd = os.open(
                incoming,
                os.O_RDONLY | os.O_NOFOLLOW
                | os.O_NONBLOCK | os.O_CLOEXEC,
            )

            with os.fdopen(fd, "rb") as reader:
                info = os.fstat(reader.fileno())

                _require(
                    stat.S_ISREG(info.st_mode),
                    "Release source is not a regular file.",
                )

                with outgoing.open("xb") as writer:
                    shutil.copyfileobj(
                        reader, writer, 1024 * 1024
                    )

                    os.fchmod(
                        writer.fileno(),
                        stat.S_IMODE(info.st_mode)
                        & 0o777,
                    )

                    writer.flush()
                    os.fsync(writer.fileno())

            if progress is not None:
                progress(
                    "release_deployment",
                    index,
                    len(records),
                )

        verify_manifest(staging, manifest)
        verify_manifest(source, manifest)

        _require(
            _identity(sandbox) == sandbox_identity
            and _identity(source) == source_identity,
            "Deployment directory changed.",
        )

        # Reserve the destination without overwriting
        # an existing installation.
        target.mkdir(mode=0o700)

        # No environment is created in this phase.
        # An interrupted deployment remains incomplete.
        for child in sorted(staging.iterdir()):
            child.rename(target / child.name)

        verify_manifest(target, manifest)

        for directory in sorted(
            (
                path for path in target.rglob("*")
                if path.is_dir()
            ),
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            _sync(directory)

        _sync(target)
        _sync(sandbox)

        if managed:

            from app.core.installation_layout import (
                InstallationLayout,
                PRODUCTION_INSTALLATION_MARKER,
                publish_production_installation_marker,
                inspect_protected_production_program_objects,
            )

            from updater.isolated_release_exchange import (
                _verify_managed_program_inventory,
            )

            _require(
                _identity(sandbox) == sandbox_identity
                and _identity(source) == source_identity,
                "Deployment directory changed.",
            )

            target_identity = _identity(target)

            # Strict verification before publishing
            # any installer-owned object.
            verify_manifest(target, manifest)

            layout = InstallationLayout(
                program_root=target,
                runtime_root=sandbox / "runtime",
            )

            _require(
                layout.program_root == target
                and layout.runtime_root == sandbox / "runtime",
                "Managed deployment layout changed.",
            )

            _require(
                _identity(target) == target_identity,
                "Deployment target changed.",
            )

            marker_identity = (
                publish_production_installation_marker(
                    layout,
                    confirmed=True,
                )
            )

            protected = {
                PRODUCTION_INSTALLATION_MARKER: marker_identity,
            }

            _require(
                inspect_protected_production_program_objects(
                    layout
                ) == protected,
                "Deployment marker identity changed.",
            )

            _require(
                _verify_managed_program_inventory(
                    layout,
                    manifest,
                    expected_protected=protected,
                ) == manifest,
                "Managed deployment inventory mismatch.",
            )

            _require(
                _identity(sandbox) == sandbox_identity
                and _identity(source) == source_identity
                and _identity(target) == target_identity,
                "Managed deployment directory changed.",
            )

            _require(
                inspect_protected_production_program_objects(
                    layout
                ) == protected,
                "Final deployment marker identity changed.",
            )

        return DeploymentResult(
            program_root=target,
            version=manifest.version,
            file_count=len(records),
        )

def deploy_local_program(
    source,
    destination,
    expected_manifest,
    *,
    confirmed=False,
):
    """Copy a verified local program tree without executing it."""
    import hashlib
    from installer.release_manifest import validate_manifest

    _require(
        confirmed is True,
        "Explicit local deployment confirmation required.",
    )

    for path in (source, destination):
        _require(
            isinstance(path, Path)
            and path.is_absolute()
            and path != Path("/")
            and path.resolve() == path,
            "Unsafe local deployment path.",
        )

    _require(
        destination.name == "speedy_oscam_build",
        "Unexpected program directory name.",
    )

    _require(
        source != destination
        and source not in destination.parents
        and destination not in source.parents,
        "Overlapping deployment paths.",
    )

    parent = destination.parent
    parent_identity = _identity(parent)
    source_identity = _identity(source)

    _require(
        stat.S_IMODE(parent.stat().st_mode) == 0o700,
        "Private destination parent required.",
    )

    _require(
        not os.path.lexists(destination),
        "Existing program will not be overwritten.",
    )

    manifest = validate_manifest(expected_manifest)
    verify_manifest(source, manifest)

    with tempfile.TemporaryDirectory(
        prefix=".speedy-local-deployment-",
        dir=parent,
    ) as temporary:

        staging = Path(temporary)

        for record in manifest.files:
            incoming = source / record.path
            outgoing = staging / record.path

            _require(
                incoming.resolve(strict=True) == incoming,
                "Unsafe source file path.",
            )

            _mkdir_private_parents(staging, outgoing.parent)

            fd = os.open(
                incoming,
                os.O_RDONLY | os.O_NOFOLLOW
                | os.O_NONBLOCK | os.O_CLOEXEC,
            )

            with os.fdopen(fd, "rb") as reader:
                before = os.fstat(reader.fileno())

                _require(
                    stat.S_ISREG(before.st_mode)
                    and before.st_nlink == 1
                    and before.st_size == record.size,
                    "Unsafe source file.",
                )

                digest = hashlib.sha256()
                total = 0

                with outgoing.open("xb") as writer:
                    while chunk := reader.read(1024 * 1024):
                        total += len(chunk)

                        _require(
                            total <= record.size,
                            "Source file size changed.",
                        )

                        digest.update(chunk)
                        writer.write(chunk)

                    _require(
                        total == record.size
                        and digest.hexdigest() == record.sha256,
                        "Source checksum mismatch.",
                    )

                    os.fchmod(
                        writer.fileno(),
                        0o700 if before.st_mode & 0o111
                        else 0o600,
                    )

                    writer.flush()
                    os.fsync(writer.fileno())

                after = os.fstat(reader.fileno())

                _require(
                    before.st_size == after.st_size
                    and before.st_mtime_ns == after.st_mtime_ns
                    and before.st_ctime_ns == after.st_ctime_ns,
                    "Source file changed during copying.",
                )

        verify_manifest(staging, manifest)
        verify_manifest(source, manifest)

        _require(
            _identity(parent) == parent_identity
            and _identity(source) == source_identity,
            "Deployment directory changed.",
        )

        # Publish without replacing any existing directory.
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        rename = getattr(libc, "renameat2", None)

        _require(
            rename is not None,
            "Atomic no-replace deployment unavailable.",
        )

        rename.argtypes = [
            ctypes.c_int, ctypes.c_char_p,
            ctypes.c_int, ctypes.c_char_p,
            ctypes.c_uint,
        ]
        rename.restype = ctypes.c_int

        for directory in sorted(
            (p for p in staging.rglob("*") if p.is_dir()),
            key=lambda p: len(p.parts),
            reverse=True,
        ):
            _sync(directory)

        _sync(staging)

        if rename(
            -100, os.fsencode(staging),
            -100, os.fsencode(destination),
            1,
        ) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))

        verify_manifest(destination, manifest)
        _sync(parent)

    return {
        "status": "local_program_deployed",
        "program_root": str(destination),
        "version": manifest.version,
        "file_count": len(manifest.files),
        "files_verified": True,
        "release_required": False,
        "origin_authenticated": False,
        "environment_created": False,
        "installation_complete": False,
        "production_authorized": False,
        "execution_performed": False,
        "network_performed": False,
    }
