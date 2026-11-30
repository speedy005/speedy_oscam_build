"""Independent, backup-protected toolchain updates."""

from pathlib import Path

from . import installer
from .installation_metadata import read_metadata
from .backup_restore import restore_toolchain_backup
from .backup_storage import create_toolchain_backup
from .backup_manifest import verify_backup_integrity
from .backup_integrity import snapshot_tree, snapshot_digest
from .download_catalog import load_download_catalog
from .verified_downloader import select_download
from .operation_scope import toolchain_operation
from .update_guard import (
    validate_update_approval,
    validate_original_update_approval,
)
from .download_catalog import select_original_download
from .installation_metadata import read_original_metadata


class ToolchainUpdateError(ValueError):
    """An update cannot safely proceed."""


def execute_toolchain_update(
    toolchain_id,
    approval,
    backup_root,
    *,
    confirmed=False,
    original_source=None,
    original_remote=None,
    max_download_bytes=8 * 1024 * 1024 * 1024,
):
    """Execute one explicitly approved, backup-protected update."""

    if confirmed is not True:
        raise ToolchainUpdateError(
            "Explicit update confirmation required."
        )

    if not isinstance(toolchain_id, str):
        raise ToolchainUpdateError("Invalid toolchain ID.")

    if toolchain_id.casefold() == "native":
        raise ToolchainUpdateError(
            "Native toolchain is protected."
        )

    if (
        type(max_download_bytes) is not int
        or max_download_bytes <= 0
    ):
        raise ToolchainUpdateError("Invalid download limit.")

    root = Path(installer.TOOLCHAIN_DIR)

    with toolchain_operation(root):
        original_mode = (
            original_source is not None
            or original_remote is not None
        )

        if original_mode:
            if (
                not isinstance(original_source, dict)
                or not isinstance(original_remote, dict)
                or original_source.get("toolchain_id") != toolchain_id
                or original_remote.get("toolchain_id") != toolchain_id
            ):
                raise ToolchainUpdateError(
                    "Invalid original update evidence."
                )

            entry = select_original_download(
                toolchain_id,
                size_bytes=original_remote.get("size_bytes"),
                sources=(original_source,),
            )
        else:
            catalog = load_download_catalog()
            entry = select_download(toolchain_id, catalog)

        def validate_approval():
            if original_mode:
                return validate_original_update_approval(
                    root,
                    original_source,
                    original_remote,
                    approval,
                )

            return validate_update_approval(
                root, entry, approval
            )

        validate_approval()

        if entry.size_bytes > max_download_bytes:
            raise ToolchainUpdateError(
                "Toolchain exceeds download limit."
            )

        backup = create_toolchain_backup(
            root,
            backup_root,
            toolchain_id,
        )

        verification = verify_backup_integrity(
            backup_root,
            backup.backup_id,
        )

        current_digest = snapshot_digest(
            snapshot_tree(root / toolchain_id)
        )

        if verification["tree_sha256"] != current_digest:
            raise ToolchainUpdateError(
                "Installation changed after backup."
            )

        validate_approval()

        try:
            result = installer.install_toolchain(
                toolchain_id,
                max_download_bytes=max_download_bytes,
                **(
                    {"expected_original_entry": entry}
                    if original_mode
                    else {"expected_entry": entry}
                ),
            )

            if result.get("installed") is not True:
                raise ToolchainUpdateError(
                    "Installer did not confirm installation."
                )

            metadata = read_metadata(
                root / toolchain_id,
                expected_id=toolchain_id,
            )

            if metadata is None:
                raise ToolchainUpdateError(
                    "Installation metadata missing."
                )

            if original_mode:
                provenance = read_original_metadata(
                    root / toolchain_id,
                    expected_id=toolchain_id,
                )

                if provenance is None:
                    raise ToolchainUpdateError(
                        "Original installation evidence missing."
                    )

                expected = {
                    "toolchain_id": toolchain_id,
                    "url": entry.url,
                    "original_md5": entry.original_md5,
                    "size_bytes": entry.size_bytes,
                    "verification_method": "original_md5",
                    "provider_sha256_verified": False,
                    "local_sha256": metadata.sha256,
                }

                for field, value in expected.items():
                    if provenance.get(field) != value:
                        raise ToolchainUpdateError(
                            f"Original metadata mismatch: {field}"
                        )

                if (
                    metadata.provider != entry.provider
                    or metadata.filename != entry.filename
                    or metadata.size_bytes != entry.size_bytes
                    or metadata.version != "unknown"
                ):
                    raise ToolchainUpdateError(
                        "Original installation metadata mismatch."
                    )

            else:
                for field in (
                    "toolchain_id",
                    "version",
                    "provider",
                    "filename",
                    "sha256",
                    "size_bytes",
                ):
                    if getattr(metadata, field) != getattr(entry, field):
                        raise ToolchainUpdateError(
                            f"Installation metadata mismatch: {field}"
                        )

            snapshot_tree(root / toolchain_id)

        except Exception as update_error:
            try:
                unchanged = (
                    snapshot_digest(
                        snapshot_tree(root / toolchain_id)
                    ) == current_digest
                )
            except Exception:
                unchanged = False

            if unchanged:
                raise ToolchainUpdateError(
                    "Update failed. Previous installation unchanged. "
                    f"Backup: {backup.backup_id}"
                ) from update_error

            try:
                restore_toolchain_backup(
                    root,
                    backup_root,
                    backup.backup_id,
                    confirmed=True,
                )

                restored_digest = snapshot_digest(
                    snapshot_tree(root / toolchain_id)
                )

                if restored_digest != current_digest:
                    raise ToolchainUpdateError(
                        "Restored installation integrity mismatch."
                    )

            except Exception as restore_error:
                raise ToolchainUpdateError(
                    "Update and automatic rollback failed. "
                    f"Preserved backup: {backup.backup_id}. "
                    f"Update error: {update_error}"
                ) from restore_error

            raise ToolchainUpdateError(
                "Update failed. Previous installation restored. "
                f"Backup: {backup.backup_id}"
            ) from update_error

        return {
            "toolchain_id": toolchain_id,
            "updated": True,
            "previous_version": backup.version,
            "new_version": (
                "unknown" if original_mode else entry.version
            ),
            "verification_method": (
                "original_md5"
                if original_mode
                else "provider_sha256"
            ),
            "backup_id": backup.backup_id,
            "backup_verified": True,
            "installation_verified": True,
            "backup_sha256": current_digest,
            "installation": result,
        }


def prepare_toolchain_library_update(
    toolchain_id,
    backup_root,
    sysroot_directory,
    staging_directory,
    archive_path,
    variant,
    *,
    host,
    libc=None,
    confirmed=False,
):
    """Central TUP entry point for prepared library updates."""

    from ..library_manager.packaging_service import (
        prepare_verified_library_update,
        revalidate_library_update_transaction,
    )

    if confirmed is not True:
        raise ToolchainUpdateError(
            "Explicit library update confirmation required."
        )

    if (
        type(toolchain_id) is not str
        or not toolchain_id
        or toolchain_id.casefold() == "native"
    ):
        raise ToolchainUpdateError(
            "Invalid or protected toolchain."
        )

    root = Path(installer.TOOLCHAIN_DIR)

    preparation = prepare_verified_library_update(
        root,
        backup_root,
        toolchain_id,
        sysroot_directory,
        staging_directory,
        archive_path,
        variant,
        host=host,
        libc=libc,
        confirmed=True,
    )

    if preparation["status"] == "compatibility_review_required":
        return {
            **preparation,
            "update_kind": "library",
            "central_updater_used": True,
            "update_applied": False,
        }

    if (
        preparation["status"] != "prepared_for_review"
        or preparation["toolchain_id"] != toolchain_id
        or preparation["variant"] != variant
        or preparation["preparation_completed"] is not True
        or preparation["archive_inventory_matches_reviewed_result"]
        is not True
        or preparation["transaction_evidence_revalidated"]
        is not True
    ):
        raise ToolchainUpdateError(
            "Incomplete library update preparation."
        )

    for key in (
        "integration_authorized",
        "installation_authorized",
        "execution_authorized",
        "update_applied",
    ):
        if preparation.get(key) is not False:
            raise ToolchainUpdateError(
                "Unexpected library update authorization."
            )

    return {
        **preparation,
        "update_kind": "library",
        "central_updater_used": True,
        "activation_implemented": False,
        "update_applied": False,
        "installation_authorized": False,
        "execution_authorized": False,
    }


def prepare_toolchain_library_replacement(
    toolchain_id,
    backup_root,
    sysroot_directory,
    staging_directory,
    archive_path,
    workspace_directory,
    variant,
    *,
    host,
    libc=None,
    confirmed=False,
):
    """Prepare a complete replacement tree through the central TUP."""
    import shutil
    from pathlib import Path

    from ..library_manager.packaging_service import (
        prepare_library_integration_tree,
        revalidate_library_update_transaction,
        inspect_library_update_archive,
        inspect_staged_library_result,
    )

    from .backup_storage import validate_id
    from .operation_scope import toolchain_operation

    if confirmed is not True:
        raise ToolchainUpdateError(
            "Explicit replacement preparation required."
        )

    validate_id(toolchain_id)

    if toolchain_id.casefold() == "native":
        raise ToolchainUpdateError(
            "Native toolchain is protected."
        )

    root = Path(installer.TOOLCHAIN_DIR)

    if root.is_symlink() or not root.is_dir():
        raise ToolchainUpdateError(
            "Invalid toolchain root."
        )

    root = root.resolve(strict=True)

    workspace = Path(workspace_directory)

    if workspace.is_symlink() or not workspace.is_dir():
        raise ToolchainUpdateError(
            "Invalid replacement workspace."
        )

    workspace = workspace.resolve(strict=True)

    if (
        workspace.is_relative_to(root)
        or root.is_relative_to(workspace)
        or any(workspace.iterdir())
    ):
        raise ToolchainUpdateError(
            "Unsafe or occupied replacement workspace."
        )

    preparation = prepare_toolchain_library_update(
        toolchain_id,
        backup_root,
        sysroot_directory,
        staging_directory,
        archive_path,
        variant,
        host=host,
        libc=libc,
        confirmed=True,
    )

    if preparation["status"] != "prepared_for_review":
        return {
            **preparation,
            "replacement_tree_prepared": False,
            "transaction_committed": False,
        }

    evidence = revalidate_library_update_transaction(
        root,
        preparation,
    )

    if evidence["transaction_evidence_revalidated"] is not True:
        raise ToolchainUpdateError(
            "Replacement transaction evidence invalid."
        )

    from tempfile import TemporaryDirectory

    with TemporaryDirectory(
        prefix="speedy-tup-replacement-review-"
    ) as review_workspace:
        archived = inspect_library_update_archive(
            preparation["archive_path"],
            review_workspace,
            variant,
            expected_sha256=preparation["archive_sha256"],
            expected_size=preparation["archive_size_bytes"],
        )

    def content_entries(entries):
        return [
            dict(entry)
            for entry in entries
        ]

    with toolchain_operation(root):
        before = inspect_staged_library_result(
            staging_directory,
            variant,
        )

        if content_entries(before["entries"]) != (
            content_entries(archived["entries"])
        ):
            raise ToolchainUpdateError(
                "Staging differs from reviewed archive."
            )

        replacement = prepare_library_integration_tree(
            root / toolchain_id,
            sysroot_directory,
            staging_directory,
            workspace,
            variant,
            confirmed=True,
        )

        try:
            if (
                replacement["replacement_tree_prepared"]
                is not True
                or replacement["original_tree_unchanged"]
                is not True
                or replacement["original_tree_sha256"]
                != preparation["backup_tree_sha256"]
            ):
                raise ToolchainUpdateError(
                    "Replacement differs from rollback baseline."
                )

            after = inspect_staged_library_result(
                staging_directory,
                variant,
            )

            if after["entries"] != before["entries"]:
                raise ToolchainUpdateError(
                    "Staging changed during replacement preparation."
                )

            for key in (
                "integration_authorized",
                "installation_authorized",
                "execution_authorized",
                "transaction_committed",
                "update_applied",
            ):
                if replacement.get(key) is not False:
                    raise ToolchainUpdateError(
                        "Unexpected replacement authorization."
                    )

        except BaseException:
            temporary = Path(
                replacement["workspace_directory"]
            )

            if (
                temporary.parent == workspace
                and temporary.name.startswith(
                    ".speedy-library-integration-"
                )
                and not temporary.is_symlink()
                and temporary.is_dir()
            ):
                shutil.rmtree(temporary)

            raise

    return {
        **preparation,
        **replacement,
        "toolchain_id": toolchain_id,
        "status": "replacement_prepared_for_review",
        "central_updater_used": True,
        "archive_content_bound": True,
        "backup_baseline_bound": True,
        "activation_implemented": False,
        "revalidation_required_before_activation": True,
        "integration_authorized": False,
        "installation_authorized": False,
        "execution_authorized": False,
        "transaction_committed": False,
        "update_applied": False,
        "build_started": False,
        "checkout_started": False,
    }


def _exchange_library_replacement_trees(
    installed_directory,
    replacement_directory,
    *,
    expected_original_sha256,
    expected_replacement_sha256,
    post_exchange_check,
):
    """Internal atomic exchange primitive.

    The caller must hold the toolchain operation lock.
    This primitive does not grant production authorization.
    """
    import ctypes
    import os
    import re
    from pathlib import Path

    from .backup_integrity import (
        snapshot_tree,
        snapshot_digest,
    )

    from .backup_storage import validate_tree

    for value in (
        expected_original_sha256,
        expected_replacement_sha256,
    ):
        if (
            type(value) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", value)
        ):
            raise ToolchainUpdateError(
                "Invalid tree checksum."
            )

    if not callable(post_exchange_check):
        raise ToolchainUpdateError(
            "Missing post-exchange check."
        )

    def checked_directory(value):
        directory = Path(value)

        if directory.is_symlink() or not directory.is_dir():
            raise ToolchainUpdateError(
                "Invalid exchange directory."
            )

        return directory.resolve(strict=True)

    installed = checked_directory(installed_directory)
    replacement = checked_directory(replacement_directory)

    if (
        installed.is_relative_to(replacement)
        or replacement.is_relative_to(installed)
    ):
        raise ToolchainUpdateError(
            "Overlapping exchange directories."
        )

    if installed.name.casefold() == "native":
        raise ToolchainUpdateError(
            "Native toolchain is protected."
        )

    if installed.stat().st_dev != replacement.stat().st_dev:
        raise ToolchainUpdateError(
            "Atomic exchange requires the same filesystem."
        )

    def digest(directory):
        return snapshot_digest(snapshot_tree(directory))

    validate_tree(installed)
    validate_tree(replacement)

    if digest(installed) != expected_original_sha256:
        raise ToolchainUpdateError(
            "Original tree checksum mismatch."
        )

    if digest(replacement) != expected_replacement_sha256:
        raise ToolchainUpdateError(
            "Replacement tree checksum mismatch."
        )

    libc = ctypes.CDLL(None, use_errno=True)

    renameat2 = getattr(libc, "renameat2", None)

    if renameat2 is None:
        raise ToolchainUpdateError(
            "Atomic exchange unavailable."
        )

    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]

    renameat2.restype = ctypes.c_int

    def exchange():
        result = renameat2(
            -100,
            os.fsencode(installed),
            -100,
            os.fsencode(replacement),
            2,
        )

        if result != 0:
            error = ctypes.get_errno()

            raise ToolchainUpdateError(
                "Atomic exchange failed: "
                + os.strerror(error)
            )

    exchange()

    try:
        if digest(installed) != expected_replacement_sha256:
            raise ToolchainUpdateError(
                "Activated tree checksum mismatch."
            )

        if digest(replacement) != expected_original_sha256:
            raise ToolchainUpdateError(
                "Rollback tree checksum mismatch."
            )

        if post_exchange_check(installed) is not True:
            raise ToolchainUpdateError(
                "Post-exchange verification failed."
            )

        if digest(installed) != expected_replacement_sha256:
            raise ToolchainUpdateError(
                "Tree changed during post-exchange verification."
            )

        if digest(replacement) != expected_original_sha256:
            raise ToolchainUpdateError(
                "Rollback tree changed during verification."
            )

    except BaseException as original_error:
        try:
            exchange()

            if digest(installed) != expected_original_sha256:
                raise ToolchainUpdateError(
                    "Restored original checksum mismatch."
                )

        except BaseException as rollback_error:
            raise ToolchainUpdateError(
                "Rollback failed; preserve both directories: "
                + str(installed)
                + " ; "
                + str(replacement)
            ) from rollback_error

        raise ToolchainUpdateError(
            "Exchange rejected; original tree restored."
        ) from original_error

    return {
        "atomic_exchange_completed": True,
        "original_tree_retained": True,
        "rollback_directory": str(replacement),
        "original_tree_sha256": expected_original_sha256,
        "replacement_tree_sha256": expected_replacement_sha256,
        "post_exchange_check_passed": True,
        "production_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def _activate_prepared_library_replacement(
    preparation,
    *,
    confirmed=False,
):
    """Central activation entry point, disabled for production."""
    if confirmed is not True:
        raise ToolchainUpdateError(
            "Explicit activation confirmation required."
        )

    if type(preparation) is not dict:
        raise ToolchainUpdateError(
            "Invalid replacement preparation."
        )

    if preparation.get("status") != (
        "replacement_prepared_for_review"
    ):
        raise ToolchainUpdateError(
            "Replacement preparation incomplete."
        )

    for key in (
        "replacement_tree_prepared",
        "archive_content_bound",
        "backup_baseline_bound",
        "central_updater_used",
    ):
        if preparation.get(key) is not True:
            raise ToolchainUpdateError(
                "Missing replacement evidence: " + key
            )

    for key in (
        "integration_authorized",
        "installation_authorized",
        "execution_authorized",
        "transaction_committed",
        "update_applied",
    ):
        if preparation.get(key) is not False:
            raise ToolchainUpdateError(
                "Unexpected authorization: " + key
            )

    # Production activation must remain unavailable until
    # compatibility and recovery requirements are satisfied.
    raise ToolchainUpdateError(
        "Production library activation remains disabled."
    )


def _exchange_prepared_library_replacement(
    toolchain_root,
    preparation,
    *,
    post_exchange_check,
):
    """Internal transaction adapter; not a production entry point."""
    from pathlib import Path

    from .backup_storage import validate_id
    from .operation_scope import toolchain_operation

    if type(preparation) is not dict:
        raise ToolchainUpdateError(
            "Invalid exchange preparation."
        )

    toolchain_id = preparation["toolchain_id"]
    validate_id(toolchain_id)

    if toolchain_id.casefold() == "native":
        raise ToolchainUpdateError(
            "Native toolchain is protected."
        )

    root = Path(toolchain_root)

    if root.is_symlink() or not root.is_dir():
        raise ToolchainUpdateError(
            "Invalid toolchain root."
        )

    root = root.resolve(strict=True)

    installed = root / toolchain_id

    replacement = Path(
        preparation["replacement_directory"]
    )

    workspace = Path(
        preparation["workspace_directory"]
    )

    if (
        replacement.is_symlink()
        or workspace.is_symlink()
        or not replacement.is_dir()
        or not workspace.is_dir()
    ):
        raise ToolchainUpdateError(
            "Invalid replacement workspace."
        )

    replacement = replacement.resolve(strict=True)
    workspace = workspace.resolve(strict=True)

    if (
        replacement != workspace / "toolchain"
        or not workspace.name.startswith(
            ".speedy-library-integration-"
        )
        or workspace.is_relative_to(root)
        or root.is_relative_to(workspace)
    ):
        raise ToolchainUpdateError(
            "Replacement workspace mismatch."
        )

    if (
        preparation["original_tree_sha256"]
        != preparation["backup_tree_sha256"]
    ):
        raise ToolchainUpdateError(
            "Rollback baseline mismatch."
        )

    with toolchain_operation(root):
        return _exchange_library_replacement_trees(
            installed,
            replacement,
            expected_original_sha256=(
                preparation["original_tree_sha256"]
            ),
            expected_replacement_sha256=(
                preparation["replacement_tree_sha256"]
            ),
            post_exchange_check=post_exchange_check,
        )
