"""Prepare automatic branding before compilation."""

from .automatic import collect_build_metadata
from .metadata import BuildMetadata
from .preferences import (
    BrandingPreferences,
    BrandingTiming,
)
from .prebuild_libraries import (
    collect_prebuild_libraries,
)
from .settings import BuildInfoError
from .transaction import (
    apply_branding_transaction,
)


def prepare_prebuild_branding(
    workspace,
    backup_dir,
    *,
    source_id,
    revision,
    preferences,
    toolchain_id,
    command,
    config_text,
    sysroot=None,
    pkgconfig_dirs=None,
    include_dirs=None,
    patch_marker=None,
    manual_metadata=None,
    publish=False,
):
    """Apply selected branding only at the prebuild stage."""

    if not isinstance(
        preferences, BrandingPreferences
    ):
        raise BuildInfoError(
            "Invalid branding preferences"
        )

    if type(publish) is not bool:
        raise BuildInfoError(
            "Invalid publication option"
        )

    if not preferences.branding.enabled:
        return {
            "status": "skipped",
            "reason": "disabled",
        }

    if preferences.timing != BrandingTiming.BEFORE_BUILD:
        return {
            "status": "skipped",
            "reason": "different_timing",
        }

    if not (
        preferences.enable_c
        or preferences.enable_html
    ):
        return {
            "status": "skipped",
            "reason": "no_enabled_files",
        }

    library_report = None

    if preferences.automatic_metadata:
        libraries = ()

        if sysroot is not None and preferences.enable_c:
            options = {}

            if pkgconfig_dirs is not None:
                options["pkgconfig_dirs"] = (
                    pkgconfig_dirs
                )

            if include_dirs is not None:
                options["include_dirs"] = (
                    include_dirs
                )

            library_report = (
                collect_prebuild_libraries(
                    sysroot,
                    **options,
                )
            )

            libraries = library_report["libraries"]

        metadata = collect_build_metadata(
            toolchain_id=toolchain_id,
            command=command,
            config_text=config_text,
            patch_marker=patch_marker,
            libraries=libraries,
            build_text=preferences.branding.c_build,
        )

    else:
        if not isinstance(
            manual_metadata, BuildMetadata
        ):
            raise BuildInfoError(
                "Manual build metadata is required"
            )

        metadata = manual_metadata

    transaction = apply_branding_transaction(
        workspace,
        backup_dir,
        source_id=source_id,
        revision=revision,
        metadata=metadata,
        publish=publish,
        **preferences.transaction_options(),
    )

    return {
        "status": (
            "applied"
            if transaction.published
            else "unchanged" if publish
            else "preview"
        ),
        "metadata": metadata.to_dict(),
        "libraries": library_report,
        "changed_files": list(
            transaction.changed_files
        ),
        "backup_id": transaction.backup_id,
        "published": transaction.published,
    }
