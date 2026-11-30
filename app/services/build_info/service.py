"""Central preparation of Speedy005 branding operations."""

from dataclasses import dataclass

from .settings import BrandingSettings, BuildInfoError
from .metadata import BuildMetadata
from .legacy import migrate_legacy_branding
from .version_branding import prepare_version_branding
from .c_branding import prepare_c_branding
from .html_branding import prepare_html_branding
from .backup import create_branding_backup
from .backup_bundle import (
    BrandingBackupBundle,
    restore_bundle,
)


C_FILE = "oscam.c"
HTML_FILE = "webif/status/status.html"


@dataclass(frozen=True)
class BrandingPlan:
    files: dict[str, bytes]
    backup: BrandingBackupBundle | None
    variant: str
    changed_files: tuple[str, ...]
    imported_rows: tuple[tuple[str, str], ...] = ()


def prepare_branding(
    files,
    *,
    source_id,
    revision,
    settings,
    metadata,
    backup=None,
    enable_c=True,
    enable_html=True,
    include_commit=True,
    date_prefix="am ",
    color="#0048ff",
):
    if not isinstance(settings, BrandingSettings):
        raise BuildInfoError("Invalid branding settings")

    if not isinstance(metadata, BuildMetadata):
        raise BuildInfoError("Invalid build metadata")

    for option in (
        enable_c,
        enable_html,
        include_commit,
    ):
        if type(option) is not bool:
            raise BuildInfoError("Invalid branding option")

    if (
        not isinstance(files, dict)
        or not files
        or not set(files).issubset({C_FILE, HTML_FILE})
    ):
        raise BuildInfoError("Invalid source files")

    for content in files.values():
        if (
            not isinstance(content, bytes)
            or not content
            or len(content) > 16 * 1024 * 1024
        ):
            raise BuildInfoError("Invalid source content")

    current = dict(files)

    if backup is not None:
        original = restore_bundle(
            backup,
            current,
            source_id=source_id,
            revision=revision,
        )
    else:
        original = dict(current)

    result = dict(original)
    variant = "not_requested"
    imported_rows = ()

    if settings.enabled:

        if enable_c:
            if C_FILE not in original:
                raise BuildInfoError("Missing oscam.c")

            migration = migrate_legacy_branding(
                original[C_FILE]
            )

            variant = migration.variant
            imported_rows = migration.imported_rows

            version = prepare_version_branding(
                migration.content,
                camname=settings.camname,
                date_prefix=date_prefix,
                include_commit=include_commit,
            )

            branded = prepare_c_branding(
                version.content,
                metadata,
            )

            result[C_FILE] = branded.content

        if enable_html:
            if HTML_FILE not in original:
                raise BuildInfoError("Missing status.html")

            branded = prepare_html_branding(
                original[HTML_FILE],
                build_text=settings.html_build,
                color=color,
            )

            result[HTML_FILE] = branded.content

    changed = tuple(
        name for name in sorted(result)
        if result[name] != current[name]
    )

    modified = any(
        result[name] != original[name]
        for name in result
    )

    new_backup = None

    if modified:
        new_backup = BrandingBackupBundle(
            source_id=source_id,
            revision=revision,
            backups=tuple(
                create_branding_backup(
                    name,
                    original[name],
                    result[name],
                )
                for name in sorted(result)
            ),
        )

    return BrandingPlan(
        files=result,
        backup=new_backup,
        variant=variant,
        changed_files=changed,
        imported_rows=imported_rows,
    )
