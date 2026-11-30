"""Verified configuration backup catalog."""

import os
import stat

from .config_backup import (
    HEX32,
    HEX64,
    validate_id,
    open_backup_directory,
    load_backup_at,
    verify_backup_directory,
)

from .config_editor import ConfigEditorError


MAX_CATALOG_ENTRIES = 4096


def list_configuration_backups(
    backup_dir,
    build_id,
):
    validate_id(build_id, HEX32)

    records = []
    invalid_count = 0
    scanned = 0

    try:
        with open_backup_directory(backup_dir) as fd:
            with os.scandir(fd) as entries:
                for entry in entries:
                    scanned += 1

                    if scanned > MAX_CATALOG_ENTRIES:
                        raise ConfigEditorError(
                            "Backup catalog exceeds scan limit."
                        )

                    name = entry.name

                    if not name.endswith(".json"):
                        continue

                    backup_id = name[:-5]

                    if not HEX64.fullmatch(backup_id):
                        continue

                    try:
                        info = entry.stat(
                            follow_symlinks=False
                        )

                        if (
                            not stat.S_ISREG(info.st_mode)
                            or info.st_nlink != 1
                        ):
                            raise ConfigEditorError(
                                "Unsafe backup entry."
                            )

                        stored = load_backup_at(
                            fd,
                            backup_id,
                        )

                    except (OSError, ValueError):
                        invalid_count += 1
                        continue

                    if stored["build_id"] != build_id:
                        continue

                    records.append({
                        "backup_id": backup_id,
                        "build_id": build_id,
                        "config_sha256": (
                            stored["config_h_sha256"]
                        ),
                        "rules_sha256": (
                            stored["config_sh_sha256"]
                        ),
                        "size_bytes": info.st_size,
                        "modified_at_ns": info.st_mtime_ns,
                        "verified": True,
                    })

            verify_backup_directory(
                backup_dir,
                fd,
            )

    except FileNotFoundError:
        if scanned:
            raise

        records = []

    records.sort(
        key=lambda item: (
            item["modified_at_ns"],
            item["backup_id"],
        ),
        reverse=True,
    )

    return {
        "successful": True,
        "build_id": build_id,
        "schema_version": 1,
        "backups": records,
        "count": len(records),
        "invalid_count": invalid_count,
        "workspace_modified": False,
        "restore_supported": False,
    }
