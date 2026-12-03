"""Prepare a verified backup and downloaded release for a SpeedyNitro update."""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from pathlib import Path

from installer.backup_restore_service import BackupRestoreService
from installer.release_manifest import manifest_bytes
from installer.secure_release import SecureRelease
from updater.locked_update_preflight import LockedUpdatePreflight, prepare_locked_update
from updater.production_release import prepare_production_update_release
from updater.release_exchange_plan import ReleaseExchangePlan, create_release_exchange_plan
from updater.release_identity import ReleaseIdentity
from updater.update_baseline import verify_update_baseline
from updater.update_preflight import inspect_update_preflight
from updater.update_target_release import VerifiedUpdateTarget, verify_update_target


@dataclass(frozen=True)
class PreparedProductionUpdate:
    release: SecureRelease
    locked: LockedUpdatePreflight
    exchange_plan: ReleaseExchangePlan
    target: VerifiedUpdateTarget


@contextmanager
def prepare_production_update(
    service,
    preparation_control_root,
    download_control_root,
    *,
    installed_document,
    installed_metadata,
    installed_signature,
    expected_commit,
    expected_version="0.1.2",
    opener=None,
    confirmed=False,
    progress=None,
    reservation=None,
):
    """Bind the signed releases to a backup under an exclusive runtime lock."""
    if confirmed is not True:
        raise ValueError("Explicit update confirmation required.")
    if type(service) is not BackupRestoreService:
        raise ValueError("Update backup service required.")
    if type(installed_document) is not bytes:
        raise ValueError("Installed release manifest bytes required.")

    if (
        not isinstance(download_control_root, Path)
        or not download_control_root.is_absolute()
        or download_control_root.resolve(strict=True) != download_control_root
    ):
        raise ValueError("Canonical release download directory required.")
    for protected in (
        service.program_root,
        service.runtime_root,
        service.control_root,
        service.archive_root,
        preparation_control_root,
    ):
        protected = protected.resolve(strict=True)
        if (
            download_control_root.is_relative_to(protected)
            or protected.is_relative_to(download_control_root)
        ):
            raise ValueError("Release download directory overlaps update storage.")

    commit, installed = verify_update_baseline(
        installed_document, installed_metadata, installed_signature
    )
    installed_identity = ReleaseIdentity(
        version=installed.version,
        tag=f"v{installed.version}",
        commit_sha=commit,
        manifest_sha256=hashlib.sha256(installed_document).hexdigest(),
    )

    with prepare_production_update_release(
        download_control_root,
        installed_version=installed_identity.version,
        expected_version=expected_version,
        opener=opener,
        expected_commit=expected_commit,
        confirmed=True,
        progress=progress,
    ) as release:
        prepared = release.signed.prepared
        available_identity = ReleaseIdentity(
            version=release.tag.version,
            tag=release.tag.tag,
            commit_sha=release.tag.commit,
            manifest_sha256=prepared.metadata.expectation.manifest_sha256,
        )
        available_document = manifest_bytes(prepared.verified.manifest)
        preflight = inspect_update_preflight(
            service.program_root,
            installed_identity,
            installed_document,
            available_identity,
            available_document,
        )
        with prepare_locked_update(
            preflight,
            service,
            preparation_control_root,
            installed_identity,
            installed_document,
            available_identity,
            available_document,
            confirmed=True,
            progress=progress,
            reservation=reservation,
        ) as locked:
            plan = create_release_exchange_plan(
                locked.record, installed_document, available_document
            )
            target = verify_update_target(
                plan,
                locked.record,
                installed_document,
                available_document,
                prepared.verified,
            )
            yield PreparedProductionUpdate(release, locked, plan, target)
