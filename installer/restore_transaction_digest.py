"""Shared manifest digest policy for restore transactions."""

import hashlib
import json

from installer.backup_manifest import (
    VerifiedBackupManifest,
    prepare_backup_manifest,
)


CONTROL_ENTRIES = frozenset({
    "runtime/.speedy-build-station.lock",
    "runtime/.speedy-runtime-state",
    "runtime/.speedy-restore-journal.json",
    'runtime/.speedy-restore-release-pending',
})


class RestoreTransactionDigestError(ValueError):
    """Invalid restore transaction manifest."""


def restore_manifest_digest(
    manifest,
    *,
    preserved_exclusions=None,
):
    """Calculate a consistent restore transaction digest.

    Preserved exclusions describe the expected destination
    inventory, not files to extract from the archive.
    """

    if not isinstance(manifest, VerifiedBackupManifest):
        raise RestoreTransactionDigestError(
            "Verified backup manifest required."
        )

    if (
        not manifest.content_hashes_verified
        or not manifest.inventory_revalidated
    ):
        raise RestoreTransactionDigestError(
            "Manifest verification incomplete."
        )

    if hashlib.sha256(
        manifest.document
    ).hexdigest() != manifest.sha256:
        raise RestoreTransactionDigestError(
            "Manifest checksum mismatch."
        )

    document = json.loads(manifest.document)

    if tuple(document["excluded"]) != manifest.excluded:
        raise RestoreTransactionDigestError(
            "Manifest exclusion inventory mismatch."
        )

    exclusions = (
        manifest.excluded
        if preserved_exclusions is None
        else preserved_exclusions
    )

    if not isinstance(exclusions, (tuple, list)):
        raise RestoreTransactionDigestError(
            "Invalid preserved exclusion inventory."
        )

    from installer.backup_inventory import _excluded

    for entry in exclusions:
        if not isinstance(entry, str):
            raise RestoreTransactionDigestError(
                "Invalid preserved exclusion."
            )

        parts = entry.split("/")

        if (
            len(parts) < 2
            or parts[0] not in {"program", "runtime"}
            or any(
                part in {"", ".", ".."}
                or "\\" in part
                or any(
                    ord(character) < 32
                    or ord(character) == 127
                    for character in part
                )
                for part in parts
            )
        ):
            raise RestoreTransactionDigestError(
                "Unsafe preserved exclusion."
            )

        if not (
            _excluded(parts[0], tuple(parts[1:]), True)
            or _excluded(parts[0], tuple(parts[1:]), False)
        ):
            raise RestoreTransactionDigestError(
                "Unexpected preserved exclusion."
            )

    normalized_exclusions = sorted(
        set(exclusions) - CONTROL_ENTRIES
    )

    if len(set(exclusions)) != len(exclusions):
        raise RestoreTransactionDigestError(
            "Duplicate preserved exclusion."
        )

    # Excluded paths must not hide manifest entries.
    included = {
        (entry["scope"], entry["path"])
        for entry in document["entries"]
    }

    excluded_paths = frozenset(normalized_exclusions)

    for scope, relative_path in included:
        parts = relative_path.split("/")

        for index in range(1, len(parts) + 1):
            candidate = scope + "/" + "/".join(
                parts[:index]
            )

            if candidate in excluded_paths:
                raise RestoreTransactionDigestError(
                    "Preserved exclusion conflicts with content."
                )

    document["excluded"] = normalized_exclusions

    raw = json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii") + b"\n"

    return hashlib.sha256(raw).hexdigest()


def prepare_restore_transaction_digests(
    program_root,
    runtime_root,
    restored_program,
    restored_runtime,
):
    """Prepare matching digests without creating a journal."""

    from installer.restore_exchange_plan import (
        plan_restore_exchange,
    )

    plan = plan_restore_exchange(
        program_root,
        runtime_root,
        restored_program,
        restored_runtime,
    )

    current = prepare_backup_manifest(
        program_root, runtime_root
    )

    restored = prepare_backup_manifest(
        restored_program, restored_runtime
    )

    if (
        current.sha256 != plan.current_sha256
        or restored.sha256 != plan.restored_sha256
    ):
        raise RestoreTransactionDigestError(
            "Restore plan manifest changed."
        )

    if restored.excluded:
        raise RestoreTransactionDigestError(
            "Restored content contains excluded paths."
        )

    return (
        restore_manifest_digest(current),
        restore_manifest_digest(
            restored,
            preserved_exclusions=current.excluded,
        ),
    )
