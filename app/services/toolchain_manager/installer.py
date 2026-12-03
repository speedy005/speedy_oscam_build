from app.services.toolchain_manager.installation_metadata import (
    create_metadata,
    write_metadata,
    write_original_metadata,
)

import os
import re
import shutil
import tempfile
from app.services.toolchain_manager.operation_scope import toolchain_operation
from pathlib import Path

from app.core.config import TOOLCHAIN_DIR
from app.services.toolchain_catalog import list_toolchains
from app.services.toolchain_manager.download_catalog import (
    load_download_catalog,
    select_original_download,
    ToolchainDownload,
)
from app.services.toolchain_manager.verified_downloader import (
    select_download,
    download_toolchain_archive,
    download_original_toolchain_archive,
    probe_original_package,
    ToolchainDownloadUnavailable,
)
from app.services.toolchain_manager.provider_config import (
    PROVIDER_POLICIES,
)
from app.services.download_engine.providers import (
    select_provider_policy,
)
from app.services.toolchain_manager_extract import extract_toolchain
import socket
from app.services.download_engine import https_transport



_TOOLCHAIN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}$")



def resolve_addresses(host, port):
    records = socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    )
    return tuple(dict.fromkeys(
        record[4][0] for record in records
    ))


def verified_transport(target):
    return https_transport.open_download_response(target)



def install_toolchain(
    toolchain_id: str,
    max_download_bytes: int = 8 * 1024 * 1024 * 1024, *, expected_entry=None, expected_original_entry=None) -> dict:
    """Download, verify, extract and safely install one catalog toolchain."""

    if not isinstance(toolchain_id, str) or not _TOOLCHAIN_ID_PATTERN.fullmatch(toolchain_id):
        raise ValueError("Ungültige Toolchain-ID.")

    if type(max_download_bytes) is not int or max_download_bytes <= 0:
        raise ValueError("Das Download-Limit muss größer als null sein.")

    catalog = list_toolchains()
    item = next(
        (entry for entry in catalog if entry["id"] == toolchain_id),
        None,
    )

    if item is None:
        raise ValueError(f"Unbekannte Toolchain: {toolchain_id}")

    downloads = load_download_catalog()
    if toolchain_id.casefold() == "native":
        raise ValueError("Native toolchain cannot be downloaded.")

    if (
        expected_entry is not None
        and expected_original_entry is not None
    ):
        raise ValueError(
            "Conflicting package approvals."
        )

    original_mode = False

    try:
        entry = select_download(toolchain_id, downloads)
    except ToolchainDownloadUnavailable:
        if expected_entry is not None:
            raise ValueError(
                "Approved SHA256 catalog entry unavailable."
            )

        if any(
            candidate.toolchain_id.casefold()
            == toolchain_id.casefold()
            for candidate in downloads
        ):
            raise ValueError("Ambiguous SHA256 catalog entry.")

        package = probe_original_package(
            toolchain_id,
            resolver=resolve_addresses,
            max_bytes=min(max_download_bytes, 8 * 1024**3),
        )

        entry = select_original_download(
            toolchain_id,
            size_bytes=package["size_bytes"],
        )

        original_mode = True

    if expected_original_entry is not None:
        if not original_mode:
            raise ValueError(
                "Download verification method changed. "
                "New approval required."
            )

        if entry != expected_original_entry:
            raise ValueError(
                "Original download catalog changed. "
                "New approval required."
            )

    if expected_entry is not None and entry != expected_entry:
        raise ValueError(
            "Download catalog changed. New approval required."
        )

    if entry.size_bytes > max_download_bytes:
        raise ValueError("Toolchain exceeds download limit.")

    policy = select_provider_policy(
        entry.provider, PROVIDER_POLICIES
    )
    policy.authorize(entry.url)

    if not entry.filename.endswith((".tar.xz", ".tar.bz2")):
        raise ValueError("Unsupported toolchain archive format.")
    strip_components = item["extract_strip"]


    with toolchain_operation(TOOLCHAIN_DIR, create_root=True):
        target = TOOLCHAIN_DIR / toolchain_id

        if target.is_symlink():
            raise ValueError("Das Installationsziel darf kein Symlink sein.")

        if target.exists() and not target.is_dir():
            raise ValueError("Das Installationsziel ist kein Verzeichnis.")

        work_dir = Path(
            tempfile.mkdtemp(prefix=".toolchain-install-", dir=TOOLCHAIN_DIR)
        )
        preserve_work_dir = False
        backup = work_dir / "previous-installation"

        try:
            download_dir = work_dir / "downloads"
            download_dir.mkdir()

            archive_path = download_dir / entry.filename

            from .local_archive import (
                verify_local_archive,
                verify_original_archive,
            )

            if original_mode:
                verified = download_original_toolchain_archive(
                    toolchain_id,
                    download_dir,
                    size_bytes=entry.size_bytes,
                    provider_policies=PROVIDER_POLICIES,
                    resolver=resolve_addresses,
                    transport=verified_transport, expected_original_entry=entry,
                )

                original_evidence = verify_original_archive(
                    archive_path,
                    expected_md5=entry.original_md5,
                    expected_size=entry.size_bytes,
                    max_bytes=min(max_download_bytes, 8 * 1024**3),
                )

                if (
                    verified.original_md5_verified is not True
                    or verified.provider_sha256_verified is not False
                    or verified.toolchain_id != entry.toolchain_id
                    or verified.provider != entry.provider
                    or original_evidence["sha256"]
                    != verified.download.archive.sha256
                ):
                    raise ValueError(
                        "Original download verification mismatch."
                    )

                # Local integrity record, not a provider SHA256 reference.
                metadata_entry = ToolchainDownload(
                    toolchain_id=entry.toolchain_id,
                    version="unknown",
                    provider=entry.provider,
                    url=entry.url,
                    filename=entry.filename,
                    sha256=original_evidence["sha256"],
                    size_bytes=entry.size_bytes,
                )

                verification_method = "original_md5"

            else:
                verified = download_toolchain_archive(
                    toolchain_id,
                    download_dir,
                    catalog=downloads,
                    provider_policies=PROVIDER_POLICIES,
                    resolver=resolve_addresses,
                    transport=verified_transport,
                )

                metadata_entry = entry
                verification_method = "sha256"

                if verified.version != entry.version:
                    raise ValueError(
                        "Download version mismatch."
                    )

            evidence = verify_local_archive(
                archive_path,
                expected_sha256=metadata_entry.sha256,
                expected_size=entry.size_bytes,
                max_bytes=min(max_download_bytes, 8 * 1024**3),
            )

            if (
                evidence.verified is not True
                or verified.toolchain_id != entry.toolchain_id
                or verified.provider != entry.provider
            ):
                raise ValueError(
                    "Download verification mismatch."
                )

            download_result = {
                "verified": evidence.verified,
                "path": str(archive_path),
                "filename": entry.filename,
                "size_bytes": evidence.size_bytes,
                "sha256": evidence.sha256,
                "version": metadata_entry.version,
                "provider": verified.provider,
                "final_url": verified.download.final_url,
                "redirect_count": verified.download.redirect_count,
                "verification_method": verification_method,
                "provider_sha256_verified": not original_mode,
                "original_md5_verified": original_mode,
            }

            staging_parent = work_dir / "staging"
            staging_parent.mkdir()

            extraction_result = extract_toolchain(
                Path(download_result["path"]),
                staging_parent,
                target_name=toolchain_id,
                strip_components=strip_components,
            )

            if extraction_result.get("verified") is not True:
                raise ValueError(
                    "Toolchain extraction not verified."
                )

            staged_installation = Path(extraction_result["directory"])

            if not staged_installation.is_dir() or not any(staged_installation.iterdir()):
                raise ValueError("Die entpackte Toolchain ist leer.")

            if staged_installation != staging_parent / toolchain_id:
                raise ValueError("Unexpected staging directory.")

            if not original_mode:
                from app.services.toolchain_manager.arm_build_dependencies import provision_arm_build_dependencies

                provision_arm_build_dependencies(
                    staged_installation, work_dir, item,
                    resolver=resolve_addresses, transport=verified_transport,
                )

            installation_metadata = create_metadata(metadata_entry)

            write_metadata(
                staged_installation,
                installation_metadata,
            )

            if original_mode:
                write_original_metadata(
                    staged_installation,
                    {
                        "schema_version": 1,
                        "toolchain_id": entry.toolchain_id,
                        "url": entry.url,
                        "original_md5": entry.original_md5,
                        "local_sha256": evidence.sha256,
                        "size_bytes": evidence.size_bytes,
                        "last_modified": package["last_modified"],
                        "etag": package["etag"],
                        "verification_method": "original_md5",
                        "provider_sha256_verified": False,
                    },
                )

            old_installation_moved = False

            try:
                if target.exists():
                    os.replace(target, backup)
                    old_installation_moved = True

                os.replace(staged_installation, target)

            except BaseException:
                if old_installation_moved or backup.exists() or backup.is_symlink():
                    preserve_work_dir = True

                    if not backup.is_dir() or backup.is_symlink():
                        raise RuntimeError(
                            "Installation fehlgeschlagen. "
                            f"Sicherung muss geprüft werden: {backup}"
                        )

                    if target.exists() or target.is_symlink():
                        raise RuntimeError(
                            "Installation fehlgeschlagen. Ziel ist belegt. "
                            f"Die Sicherung liegt unter: {backup}"
                        )

                    try:
                        os.replace(backup, target)
                    except OSError:
                        raise RuntimeError(
                            "Installation fehlgeschlagen und Wiederherstellung "
                            f"nicht möglich. Die Sicherung liegt unter: {backup}"
                        )

                    preserve_work_dir = False

                raise

            if backup.exists():
                try:
                    shutil.rmtree(backup)
                except OSError:
                    # Die neue Installation ist bereits aktiv.
                    # Ein verbliebenes Backup darf den Erfolg nicht umkehren.
                    pass

            return {
                "toolchain_id": toolchain_id,
                "installed": True,
                "directory": str(target),
                "download": download_result,
                "extraction": extraction_result,
            }

        finally:
            if not preserve_work_dir:
                shutil.rmtree(work_dir, ignore_errors=True)
