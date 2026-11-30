"""Read-only release exchange planning."""

from dataclasses import dataclass
import hashlib

from installer.release_manifest import (
    FileRecord,
    manifest_bytes,
    parse_manifest,
)

from updater.manifest_comparison import (
    compare_release_manifests,
)

from updater.update_preparation_storage import (
    UpdatePreparationRecord,
    validate_record,
    encode_record,
)


class ReleaseExchangePlanError(ValueError):
    """Unsafe or inconsistent release exchange plan."""


@dataclass(frozen=True)
class ReleaseExchangeOperation:
    action: str
    path: str
    previous: FileRecord | None
    incoming: FileRecord | None


@dataclass(frozen=True)
class ReleaseExchangePlan:
    transaction_id: str
    preparation_sha256: str
    program_root: str
    runtime_root: str
    archive_root: str
    installed_version: str
    available_version: str
    operations: tuple[ReleaseExchangeOperation, ...]
    added_count: int
    replaced_count: int
    removed_count: int
    unchanged_count: int
    incoming_bytes: int
    retired_bytes: int
    manifests_bound: bool = True
    planning_only: bool = True
    installed_files_verified: bool = False
    target_files_verified: bool = False
    backup_reverified: bool = False
    runtime_reserved: bool = False
    release_authentication_verified: bool = False
    exchange_authorized: bool = False
    exchange_performed: bool = False
    network_performed: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise ReleaseExchangePlanError(message)


def _bound_manifest(document, identity):
    _require(
        type(document) is bytes,
        "Manifest document required.",
    )

    manifest = parse_manifest(document)

    _require(
        manifest_bytes(manifest) == document,
        "Noncanonical manifest document.",
    )

    _require(
        hashlib.sha256(document).hexdigest()
        == identity.manifest_sha256,
        "Manifest identity mismatch.",
    )

    _require(
        manifest.version == identity.version,
        "Manifest version mismatch.",
    )

    return manifest


def _path_inventory(manifest):
    files = set()
    directories = set()
    aliases = {}

    for record in manifest.files:
        parts = record.path.split("/")
        files.add(record.path)

        for depth in range(1, len(parts) + 1):
            path = "/".join(parts[:depth])

            aliases[path.casefold()] = path

            if depth < len(parts):
                directories.add(path)

    return files, directories, aliases


def _verify_path_transition(installed, available):
    old_files, old_dirs, old_aliases = (
        _path_inventory(installed)
    )

    new_files, new_dirs, new_aliases = (
        _path_inventory(available)
    )

    _require(
        not old_files.intersection(new_dirs)
        and not new_files.intersection(old_dirs),
        "File-directory transition unsupported.",
    )

    for folded in old_aliases.keys() & new_aliases.keys():
        _require(
            old_aliases[folded] == new_aliases[folded],
            "Cross-release path case collision.",
        )


def create_release_exchange_plan(
    record,
    installed_document,
    available_document,
):
    """Plan changes without accessing installation paths."""

    try:
        _require(
            type(record) is UpdatePreparationRecord,
            "Update preparation record required.",
        )

        validate_record(record)

        installed = _bound_manifest(
            installed_document,
            record.installed,
        )

        available = _bound_manifest(
            available_document,
            record.available,
        )

        _verify_path_transition(
            installed, available
        )

        comparison = compare_release_manifests(
            installed,
            available,
            channel=record.channel,
        )

        _require(
            comparison.changed_count > 0,
            "Empty release exchange.",
        )

        operations = []

        for item in comparison.added:
            operations.append(
                ReleaseExchangeOperation(
                    "add", item.path, None, item
                )
            )

        for item in comparison.modified:
            operations.append(
                ReleaseExchangeOperation(
                    "replace",
                    item.path,
                    item.previous,
                    item.available,
                )
            )

        for item in comparison.removed:
            operations.append(
                ReleaseExchangeOperation(
                    "remove", item.path, item, None
                )
            )

        for item in comparison.unchanged:
            operations.append(
                ReleaseExchangeOperation(
                    "keep", item.path, item, item
                )
            )

        operations = tuple(
            sorted(
                operations,
                key=lambda item: item.path,
            )
        )

        _require(
            len(operations)
            == len({item.path for item in operations}),
            "Duplicate exchange operation.",
        )

        return ReleaseExchangePlan(
            transaction_id=record.transaction_id,
            preparation_sha256=hashlib.sha256(
                encode_record(record)
            ).hexdigest(),
            program_root=record.program_root,
            runtime_root=record.runtime_root,
            archive_root=record.archive_root,
            installed_version=installed.version,
            available_version=available.version,
            operations=operations,
            added_count=comparison.added_count,
            replaced_count=comparison.modified_count,
            removed_count=comparison.removed_count,
            unchanged_count=comparison.unchanged_count,
            incoming_bytes=(
                comparison.added_bytes
                + comparison.modified_available_bytes
            ),
            retired_bytes=(
                comparison.removed_bytes
                + comparison.modified_previous_bytes
            ),
        )

    except ReleaseExchangePlanError:
        raise

    except (ValueError, TypeError) as exc:
        raise ReleaseExchangePlanError(
            "Release exchange planning failed."
        ) from exc


def verify_release_exchange_plan(
    plan,
    record,
    installed_document,
    available_document,
):
    """Reconstruct and compare the complete read-only plan."""

    _require(
        type(plan) is ReleaseExchangePlan,
        "Release exchange plan required.",
    )

    expected = create_release_exchange_plan(
        record,
        installed_document,
        available_document,
    )

    _require(
        plan == expected,
        "Release exchange plan mismatch.",
    )

    # Dataclass equality alone treats True and 1 as equal.
    for name, value in vars(expected).items():
        _require(
            type(getattr(plan, name)) is type(value),
            "Invalid exchange plan field type.",
        )

    for actual, wanted in zip(
        plan.operations, expected.operations
    ):
        _require(
            type(actual) is ReleaseExchangeOperation,
            "Invalid exchange operation type.",
        )

        for name, value in vars(wanted).items():
            _require(
                type(getattr(actual, name)) is type(value),
                "Invalid operation field type.",
            )

        for entry in (actual.previous, actual.incoming):
            if entry is not None:
                _require(
                    type(entry.size) is int
                    and type(entry.path) is str
                    and type(entry.sha256) is str,
                    "Invalid operation file record.",
                )

    return expected


def require_release_exchange_authorization(plan):
    """Production exchange is deliberately unavailable."""

    _require(
        type(plan) is ReleaseExchangePlan,
        "Release exchange plan required.",
    )

    raise ReleaseExchangePlanError(
        "Production release exchange unavailable."
    )
