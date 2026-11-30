import os
import copy
import shutil
import tarfile
import tempfile
from pathlib import Path, PurePosixPath


DEFAULT_MAX_UNPACKED_BYTES = 16 * 1024 * 1024 * 1024
DEFAULT_MAX_MEMBERS = 500_000


def _validate_member(member: tarfile.TarInfo, destination: Path) -> None:
    name = member.name

    if not name or "\x00" in name or "\\" in name:
        raise ValueError(f"Ungültiger Archivpfad: {name!r}")

    path = PurePosixPath(name)

    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Unsicherer Archivpfad: {name!r}")

    if member.issym() or member.islnk():
        # Die TAR-Datenfilterprüfung verhindert Links aus dem Zielverzeichnis.
        tarfile.data_filter(member, str(destination))
        return

    if not (member.isdir() or member.isfile()):
        raise ValueError(f"Nicht unterstützter Dateityp: {name!r}")

    tarfile.data_filter(member, str(destination))


def extract_toolchain(
    archive_path: Path,
    destination_dir: Path,
    max_unpacked_bytes: int = DEFAULT_MAX_UNPACKED_BYTES,
    max_members: int = DEFAULT_MAX_MEMBERS,
    target_name: str | None = None,
    strip_components: int = 0,
) -> dict:
    archive_path = Path(archive_path)
    destination_dir = Path(destination_dir)

    if max_unpacked_bytes <= 0 or max_members <= 0:
        raise ValueError("Extraktionslimits müssen größer als null sein.")

    if isinstance(strip_components, bool) or not isinstance(strip_components, int) or strip_components < 0:
        raise ValueError("strip_components muss eine nichtnegative Ganzzahl sein.")

    if target_name is not None:
        if (
            not isinstance(target_name, str)
            or not target_name
            or target_name in (".", "..")
            or "/" in target_name
            or "\\\\" in target_name
            or "\\x00" in target_name
        ):
            raise ValueError("Ungültiger Name für das Extraktionsziel.")

    if archive_path.is_symlink() or not archive_path.is_file():
        raise ValueError("Das Archiv muss eine reguläre Datei sein.")

    if archive_path.name.endswith(".tar.xz"):
        archive_name = archive_path.name[:-7]
    elif archive_path.name.endswith(".tar.bz2"):
        archive_name = archive_path.name[:-8]
    else:
        raise ValueError("Nicht unterstütztes Archivformat.")

    output_name = target_name if target_name is not None else archive_name

    if not output_name or output_name in (".", ".."):
        raise ValueError("Ungültiger Name für das Extraktionsziel.")

    destination_dir.mkdir(parents=True, exist_ok=True)
    target = destination_dir / output_name

    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Ziel existiert bereits: {target.name}")

    staging = Path(
        tempfile.mkdtemp(prefix=f".{output_name}.extract-", dir=destination_dir)
    )

    try:
        with tarfile.open(archive_path, mode="r:*") as archive:
            members = archive.getmembers()

            if len(members) > max_members:
                raise ValueError("Das Archiv enthält zu viele Einträge.")

            extracted_members = []
            total_size = 0

            for member in members:
                _validate_member(member, staging)

                parts = PurePosixPath(member.name).parts

                if len(parts) <= strip_components:
                    continue

                adjusted = copy.copy(member)
                adjusted.name = "/".join(parts[strip_components:])

                if adjusted.islnk():
                    link_parts = PurePosixPath(adjusted.linkname).parts
                    if (
                        not adjusted.linkname
                        or PurePosixPath(adjusted.linkname).is_absolute()
                        or "\\\\" in adjusted.linkname
                        or "\\x00" in adjusted.linkname
                        or ".." in link_parts
                        or len(link_parts) <= strip_components
                    ):
                        raise ValueError("Unsicheres Hardlink-Ziel im Archiv.")
                    adjusted.linkname = "/".join(link_parts[strip_components:])

                _validate_member(adjusted, staging)

                if adjusted.isfile():
                    if adjusted.size < 0:
                        raise ValueError("Ungültige Dateigröße im Archiv.")

                    total_size += adjusted.size
                    if total_size > max_unpacked_bytes:
                        raise ValueError("Das Archiv überschreitet das Entpack-Limit.")

                extracted_members.append(adjusted)

            archive.extractall(
                path=staging,
                members=extracted_members,
                filter="data",
            )

        os.rename(staging, target)

        return {
            "directory": str(target),
            "archive": str(archive_path),
            "members": len(members),
            "extracted_members": len(extracted_members),
            "unpacked_bytes": total_size,
            "verified": True,
        }

    finally:
        if staging.exists():
            shutil.rmtree(staging)
