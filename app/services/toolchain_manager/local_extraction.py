"""Local archive bridge to the shared toolchain extractor."""

import re

from pathlib import Path

from .local_archive import (
    MAX_ARCHIVE_BYTES,
    LocalArchiveError,
    stage_verified_local_archive,
)

from app.services.toolchain_manager_extract import (
    DEFAULT_MAX_UNPACKED_BYTES,
    DEFAULT_MAX_MEMBERS,
    extract_toolchain,
)


def extract_verified_local_archive(
    archive_path,
    destination_dir,
    *,
    toolchain_id,
    expected_sha256,
    expected_size,
    strip_components=0,
    max_archive_bytes=MAX_ARCHIVE_BYTES,
    max_unpacked_bytes=DEFAULT_MAX_UNPACKED_BYTES,
    max_members=DEFAULT_MAX_MEMBERS,
):
    """Extract a verified private archive into a staging directory."""

    if (
        not isinstance(toolchain_id, str)
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}",
            toolchain_id,
        )
        or ".." in toolchain_id
        or toolchain_id.casefold() == "native"
    ):
        raise LocalArchiveError("Invalid toolchain ID.")

    if (
        type(strip_components) is not int
        or strip_components < 0
    ):
        raise LocalArchiveError("Invalid strip components.")

    if (
        type(max_unpacked_bytes) is not int
        or not 0 < max_unpacked_bytes <= DEFAULT_MAX_UNPACKED_BYTES
    ):
        raise LocalArchiveError("Invalid extraction size limit.")

    if (
        type(max_members) is not int
        or not 0 < max_members <= DEFAULT_MAX_MEMBERS
    ):
        raise LocalArchiveError("Invalid archive member limit.")

    destination = Path(destination_dir)

    if destination.is_symlink() or not destination.is_dir():
        raise LocalArchiveError("Invalid staging directory.")

    target = destination / toolchain_id

    if target.exists() or target.is_symlink():
        raise LocalArchiveError("Staging target already exists.")

    is_zip = Path(archive_path).name.endswith(".zip")

    allowed_suffixes = (
        (".zip",) if is_zip
        else (".tar.xz", ".tar.bz2")
    )

    extractor = _extract_local_zip if is_zip else extract_toolchain

    with stage_verified_local_archive(
        archive_path,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        max_bytes=max_archive_bytes,
        allowed_suffixes=allowed_suffixes,
    ) as evidence:

        result = extractor(
            evidence.path,
            destination,
            target_name=toolchain_id,
            strip_components=strip_components,
            max_unpacked_bytes=max_unpacked_bytes,
            max_members=max_members,
        )

        if (
            not isinstance(result, dict)
            or result.get("verified") is not True
            or result.get("directory") != str(target)
        ):
            raise LocalArchiveError("Invalid extraction result.")

        if (
            target.is_symlink()
            or not target.is_dir()
            or not any(target.iterdir())
        ):
            raise LocalArchiveError("Invalid extracted directory.")

        return {
            "toolchain_id": toolchain_id,
            "directory": str(target),
            "filename": evidence.filename,
            "sha256": evidence.sha256,
            "size_bytes": evidence.size_bytes,
            "archive_verified": True,
            "extraction_verified": True,
            "installed": False,
            "source": "local_archive",
        }


def _extract_local_zip(
    archive_path,
    destination,
    *,
    target_name,
    strip_components,
    max_unpacked_bytes,
    max_members,
):
    """Extract regular ZIP files into a private staging tree."""
    import stat
    import posixpath
    import os
    import zipfile
    from tempfile import TemporaryDirectory

    destination = Path(destination)
    target = destination / target_name

    if target.exists() or target.is_symlink():
        raise LocalArchiveError("ZIP target already exists.")

    with TemporaryDirectory(
        prefix=".speedy-zip-", dir=destination
    ) as directory:
        staging = Path(directory) / "payload"
        staging.mkdir(mode=0o700)

        seen = set()
        pending_links = []
        total = 0

        with zipfile.ZipFile(archive_path) as package:
            members = package.infolist()

            if not members or len(members) > max_members:
                raise LocalArchiveError("Invalid ZIP member count.")

            for member in members:
                name = member.orig_filename
                parts = name.rstrip("/").split("/")

                if (
                    not name
                    or name.startswith("/")
                    or "\\" in name
                    or any(
                        part in ("", ".", "..")
                        or ":" in part
                        or any(ord(c) < 32 for c in part)
                        for part in parts
                    )
                    or member.flag_bits & 1
                ):
                    raise LocalArchiveError("Unsafe ZIP member.")

                mode = member.external_attr >> 16
                kind = stat.S_IFMT(mode)

                if kind not in (
                    0, stat.S_IFREG, stat.S_IFDIR,
                    stat.S_IFLNK
                ):
                    raise LocalArchiveError(
                        "Unsupported ZIP member type."
                    )

                if kind == stat.S_IFDIR and not member.is_dir():
                    raise LocalArchiveError(
                        "Invalid ZIP directory."
                    )

                total += member.file_size

                if total > max_unpacked_bytes:
                    raise LocalArchiveError(
                        "ZIP extraction size exceeded."
                    )

                parts = parts[strip_components:]

                if not parts:
                    if member.is_dir():
                        continue
                    raise LocalArchiveError(
                        "ZIP file removed by strip components."
                    )

                key = "/".join(parts).casefold()

                if key in seen:
                    raise LocalArchiveError(
                        "Duplicate ZIP destination."
                    )

                seen.add(key)
                output = staging.joinpath(*parts)

                if kind == stat.S_IFLNK:
                    if member.is_dir():
                        raise LocalArchiveError(
                            "Invalid ZIP link type."
                        )

                    if not 0 < member.file_size <= 4096:
                        raise LocalArchiveError(
                            "Invalid ZIP link size."
                        )

                    try:
                        link = package.read(member).decode("utf-8")
                    except UnicodeError as exc:
                        raise LocalArchiveError(
                            "Invalid ZIP link encoding."
                        ) from exc

                    if (
                        not link
                        or link.startswith("/")
                        or chr(92) in link
                        or ":" in link
                        or any(ord(c) < 32 for c in link)
                    ):
                        raise LocalArchiveError(
                            "Unsafe ZIP link target."
                        )

                    normalized = posixpath.normpath(
                        posixpath.join(
                            "/".join(parts[:-1]), link
                        )
                    )

                    if (
                        normalized in (".", "..")
                        or normalized.startswith("../")
                        or normalized.startswith("/")
                    ):
                        raise LocalArchiveError(
                            "ZIP link escapes staging tree."
                        )

                    pending_links.append((output, link))
                    continue

                if member.is_dir():
                    output.mkdir(parents=True, exist_ok=True)
                    continue

                output.parent.mkdir(
                    parents=True, exist_ok=True
                )

                written = 0

                with package.open(member) as source:
                    with output.open("xb") as stream:
                        while True:
                            chunk = source.read(1024 * 1024)

                            if not chunk:
                                break

                            written += len(chunk)

                            if written > member.file_size:
                                raise LocalArchiveError(
                                    "ZIP member size exceeded."
                                )

                            stream.write(chunk)

                if written != member.file_size:
                    raise LocalArchiveError(
                        "ZIP member size mismatch."
                    )

                output.chmod(
                    0o755 if mode & 0o111 else 0o644
                )

        # Create links only after regular files and directories.
        # No archive member is extracted through a symbolic link.
        for output, link in pending_links:
            parent = output.parent

            while parent != staging:
                if parent.is_symlink():
                    raise LocalArchiveError(
                        "ZIP link parent is a symbolic link."
                    )
                parent = parent.parent

            output.parent.mkdir(parents=True, exist_ok=True)

            if output.exists() or output.is_symlink():
                raise LocalArchiveError(
                    "ZIP link destination conflict."
                )

            os.symlink(link, output)

        # Resolve complete chains, rejecting cycles, missing
        # targets and links escaping the private staging tree.
        for output, link in pending_links:
            try:
                resolved = output.resolve(strict=True)
                resolved.relative_to(staging.resolve(strict=True))
            except (OSError, RuntimeError, ValueError) as exc:
                raise LocalArchiveError(
                    "Invalid ZIP link chain."
                ) from exc

            if not (resolved.is_file() or resolved.is_dir()):
                raise LocalArchiveError(
                    "Unsupported ZIP link destination."
                )

        if not any(staging.iterdir()):
            raise LocalArchiveError("Empty ZIP extraction.")

        if target.exists() or target.is_symlink():
            raise LocalArchiveError("ZIP target appeared.")

        staging.rename(target)

    return {
        "verified": True,
        "directory": str(target),
    }
