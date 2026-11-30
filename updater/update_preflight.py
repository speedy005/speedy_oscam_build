"""Combined read-only update preflight."""

from dataclasses import dataclass
from pathlib import Path

from updater.release_manifest_binding import (
    BoundUpdateComparison,
    compare_bound_release_documents,
)

from updater.installed_release_inventory import (
    InstalledReleaseInventory,
    inspect_installed_inventory,
)

from updater.installed_release_integrity import (
    _validate_root,
)


class UpdatePreflightError(ValueError):
    """Invalid update preflight evidence."""


@dataclass(frozen=True)
class UpdatePreflight:
    program_root: Path
    status: str
    reason: str
    comparison: BoundUpdateComparison
    inventory: InstalledReleaseInventory | None = None
    blockers: tuple[str, ...] = ()
    manifest_binding_verified: bool = True
    update_candidate: bool = False
    expected_files_verified: bool = False
    program_inventory_verified: bool = False
    static_preflight_verified: bool = False
    release_authentication_verified: bool = False
    installation_receipt_verified: bool = False
    environment_verified: bool = False
    runtime_reserved: bool = False
    runtime_idle_verified: bool = False
    backup_verified: bool = False
    rollback_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


PRODUCTION_BLOCKERS = (
    "release_authentication_required",
    "installation_receipt_required",
    "environment_verification_required",
    "runtime_reservation_required",
    "runtime_idle_verification_required",
    "verified_backup_required",
    "rollback_verification_required",
    "production_capability_unavailable",
)


def inspect_update_preflight(
    program_root,
    installed_identity,
    installed_document,
    available_identity,
    available_document,
    *,
    channel="stable",
):
    """Combine release comparison and local program inspection."""

    root_identity = _validate_root(program_root)

    comparison = compare_bound_release_documents(
        installed_identity,
        installed_document,
        available_identity,
        available_document,
        channel=channel,
    )

    if (
        not isinstance(
            comparison,
            BoundUpdateComparison,
        )
        or comparison.manifest_binding_verified is not True
        or comparison.update_authorized is not False
        or comparison.update_performed is not False
        or comparison.production_authorized is not False
        or comparison.release_authentication_verified
        is not False
    ):
        raise UpdatePreflightError(
            "Invalid release comparison evidence."
        )

    def result(status, reason, **kwargs):
        return UpdatePreflight(
            program_root=program_root,
            status=status,
            reason=reason,
            comparison=comparison,
            **kwargs,
        )

    if comparison.status in (
        "up_to_date",
        "older_release",
        "prerelease_excluded",
    ):
        if comparison.update_candidate is not False:
            raise UpdatePreflightError(
                "Unexpected update candidate."
            )

        return result(
            comparison.status,
            comparison.status,
        )

    if comparison.status == "release_conflict":
        return result(
            "blocked",
            "release_conflict",
            blockers=("release_conflict",),
        )

    if (
        comparison.status != "update_available"
        or comparison.update_candidate is not True
        or comparison.action != "verify_release"
    ):
        raise UpdatePreflightError(
            "Unsupported update comparison status."
        )

    inventory = inspect_installed_inventory(
        program_root,
        installed_identity,
        installed_document,
    )

    if (
        not isinstance(
            inventory,
            InstalledReleaseInventory,
        )
        or inventory.program_root != program_root
        or inventory.update_authorized is not False
        or inventory.update_performed is not False
        or inventory.production_authorized is not False
        or inventory.release_authentication_verified
        is not False
    ):
        raise UpdatePreflightError(
            "Invalid installed inventory evidence."
        )

    if _validate_root(program_root) != root_identity:
        return result(
            "blocked",
            "program_root_changed",
            inventory=inventory,
            update_candidate=True,
            blockers=("program_root_changed",),
        )

    if inventory.status == "repair_required":
        return result(
            "repair_required",
            inventory.reason,
            inventory=inventory,
            update_candidate=True,
            blockers=(inventory.reason,),
        )

    if inventory.status == "blocked":
        return result(
            "blocked",
            inventory.reason,
            inventory=inventory,
            update_candidate=True,
            blockers=(inventory.reason,),
        )

    if inventory.status != "verification_required":
        raise UpdatePreflightError(
            "Unsupported inventory status."
        )

    if (
        inventory.expected_files_verified is not True
        or inventory.installed_version_verified is not True
        or inventory.program_inventory_verified is not True
        or inventory.reason != "program_inventory_verified"
        or inventory.unexpected_files
        or inventory.unexpected_directories
        or inventory.unsafe_entries
        or inventory.missing_files
        or inventory.cache_files
    ):
        return result(
            "verification_required",
            "program_inventory_not_verified",
            inventory=inventory,
            update_candidate=True,
            blockers=(
                "program_inventory_not_verified",
            ),
        )

    return result(
        "verification_required",
        "static_update_preflight_verified",
        inventory=inventory,
        update_candidate=True,
        expected_files_verified=True,
        program_inventory_verified=True,
        static_preflight_verified=True,
        blockers=PRODUCTION_BLOCKERS,
    )


def require_update_authorization(preflight):
    """Production execution remains deliberately unavailable."""

    if not isinstance(preflight, UpdatePreflight):
        raise UpdatePreflightError(
            "Update preflight required."
        )

    if preflight.blockers:
        raise UpdatePreflightError(
            "Update blocked: "
            + ", ".join(preflight.blockers)
        )

    raise UpdatePreflightError(
        "Production update capability unavailable."
    )
