"""Connect signed update preparation to the native exchange operation."""

import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from app.core.installation_layout import (
    InstallationLayout,
    _trusted_production_home,
    is_managed_production_installation,
)
from app.core.update_guard import require_verified_local_startup
from installer.foundation import installer_control_root
from installer.download_storage import _open_private_directory
from installer.installation_receipt import (
    read_bound_local_program_manifest,
    read_installation_integrity,
    read_installation_receipt,
)
from installer.installed_file_integrity import ExpectedInstalledFile, verify_installed_files
from installer.release_manifest import verify_local_installed_program, verify_manifest
from updater.atomic_program_update import exchange_program_update
from updater.preexchange_preparation import publish_stage, recover_stage
from updater.production_update_preparation import prepare_production_update
from updater.update_baseline import verify_update_baseline


def update_staged_installation(
    service,
    preparation_control_root,
    download_control_root,
    *,
    installed_document,
    installed_metadata,
    installed_signature,
    expected_commit,
    start_target,
    stop_target,
    expected_version="0.1.2",
    opener=None,
    on_rollback=None,
    target_home=None,
    provision_target=None,
    confirmed=False,
):
    """Stage an authenticated release and validate readiness before commit."""
    if confirmed is not True:
        raise ValueError("Explicit update confirmation required.")
    if not callable(start_target) or not callable(stop_target):
        raise ValueError("Target readiness check required.")
    if provision_target is not None and (target_home is None or not callable(provision_target)):
        raise ValueError("Installed target provisioner requires a private target home.")

    if expected_version not in {"0.1.2", "0.1.3"}:
        raise ValueError("Unsupported update destination.")

    program = service.program_root
    runtime = service.runtime_root
    incoming = program.with_name(
        f".speedy-installed-incoming-{expected_version}" if target_home is not None
        else f".speedy-incoming-{expected_version}"
    )
    _, original = verify_update_baseline(
        installed_document, installed_metadata, installed_signature
    )
    original_files = tuple(
        ExpectedInstalledFile(item.path, item.size, item.sha256)
        for item in original.files
    )

    def verify_original(path):
        return verify_installed_files(path, original_files).expected_files_verified

    managed = is_managed_production_installation(program)
    evidence_pairs = ()
    if target_home is not None:
        home = _trusted_production_home()
        layout = InstallationLayout(program, runtime)
        if (
            not managed or not isinstance(target_home, Path)
            or target_home.parent != home or target_home.resolve(strict=True) != target_home
            or not target_home.name.startswith(".speedy-target-home.")
        ):
            raise ValueError("Private installed target home required.")
        evidence_pairs = tuple(
            (root, root.with_name(root.name + f".speedy-incoming-{expected_version}"))
            for root in (installer_control_root(home), layout.production_control_root)
        )

    backup = None
    target_manifest = None
    target_files = ()

    def prepare_exchange(reservation):
        nonlocal backup, target_manifest, target_files
        with TemporaryDirectory(prefix=".speedy-stage-", dir=program.parent) as directory:
            with prepare_production_update(
                service, preparation_control_root, download_control_root,
                installed_document=installed_document,
                installed_metadata=installed_metadata,
                installed_signature=installed_signature,
                expected_commit=expected_commit, expected_version=expected_version, opener=opener,
                confirmed=True, reservation=reservation,
            ) as prepared:
                target = prepared.release.signed.prepared.verified
                target_manifest = target.manifest
                backup = prepared.locked.backup.backup
                if target_home is not None:
                    # Legacy 0.1.1 may have never published production evidence.
                    # Build its private parent only, leaving the live slot vacant.
                    for live, _ in evidence_pairs:
                        if not os.path.lexists(live.parent):
                            parent_fd = _open_private_directory(live.parent.parent)
                            try:
                                os.mkdir(live.parent.name, mode=0o700, dir_fd=parent_fd)
                                os.fsync(parent_fd)
                            finally:
                                os.close(parent_fd)
                    target_files = tuple(
                        ExpectedInstalledFile(item.path, item.size, item.sha256)
                        for item in target_manifest.files
                    )
                    source = target_home / program.relative_to(home)
                    moves = [(source, incoming)] + [
                        (target_home / live.relative_to(home), staged)
                        for live, staged in evidence_pairs
                    ]
                    recover_stage(program.parent, [destination for _, destination in moves])
                    if all(
                        not os.path.lexists(origin) and os.path.lexists(destination)
                        for origin, destination in moves
                    ):
                        # A completed rollback retained the installed stage.
                        # Its receipt is reverified after the canonical swap.
                        verify_installed_files(incoming, target_files)
                        return
                    if any(os.path.lexists(destination) for _, destination in moves):
                        raise FileExistsError("An installed update stage already exists.")
                    if provision_target is not None and not os.path.lexists(source):
                        provision_target(target_home, prepared.release, layout)
                    verify_local_installed_program(source, target_manifest)
                    publish_stage(program.parent, moves)
                    return
                if os.path.lexists(incoming):
                    # Keep the stage from a previous rollback only if the
                    # freshly authenticated target still matches it exactly.
                    verify_manifest(incoming, target_manifest)
                    return
                staged = Path(directory) / program.name
                shutil.copytree(target.root, staged, symlinks=True)
                verify_manifest(staged, target_manifest)
                # The preparation lock serializes publication by cooperating updates.
                if os.path.lexists(incoming):
                    raise FileExistsError(incoming)
                staged.rename(incoming)

    def verify_backup_and_original(path):
        if backup is not None and service.verify(backup.backup_id) != backup:
            raise ValueError("Update backup evidence changed.")
        return verify_original(path)

    def verify_target(path):
        if target_home is not None:
            return verify_installed_files(path, target_files).expected_files_verified
        verify_manifest(path, target_manifest)
        return True

    def verify_started(path):
        if not managed:
            return verify_target(path)
        layout = InstallationLayout(path, runtime)
        control = installer_control_root(_trusted_production_home())
        receipt = read_installation_receipt(control)
        require_verified_local_startup(layout)
        raw = read_installation_integrity(control, receipt.integrity_sha256)
        return (
            read_bound_local_program_manifest(raw, receipt) == target_manifest
            and read_installation_receipt(control) == receipt
        )

    return exchange_program_update(
        program, incoming, runtime, verify_original=verify_backup_and_original,
        verify_target=verify_target, start_target=start_target, stop_target=stop_target,
        on_rollback=on_rollback, verify_started=verify_started,
        prepare_exchange=prepare_exchange,
        authorize_handoff=verify_started if managed else None,
        evidence_pairs=evidence_pairs,
    )
