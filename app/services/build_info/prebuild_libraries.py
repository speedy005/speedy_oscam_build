"""Collect target library metadata before compilation."""

from app.services.library_manager.catalog import (
    LIBRARY_CATALOG,
)

from app.services.library_manager.version_discovery import (
    discover_version_evidence,
    PKGCONFIG_FILES,
    HEADER_FILES,
)


def collect_prebuild_libraries(
    sysroot,
    **options,
):
    """Describe available metadata, not linked libraries."""

    report = discover_version_evidence(
        sysroot,
        **options,
    )

    rows = []
    records = []

    supported = (
        set(PKGCONFIG_FILES)
        | set(HEADER_FILES)
    )

    for library in LIBRARY_CATALOG:
        family = library.library_id

        if family not in supported:
            continue

        evidence = tuple(
            item
            for item in report.evidence
            if item.family == family
        )

        issues = tuple(
            item
            for item in report.issues
            if item.family == family
        )

        versions = sorted({
            item.version
            for item in evidence
        })

        version = None

        if len(versions) > 1:
            status = "conflict"
            description = "Versionskonflikt"

        elif issues:
            status = "incomplete"
            description = "Metadaten unvollstaendig"

        elif len(versions) == 1:
            version = versions[0]
            status = "detected"
            description = version

        else:
            status = "unknown"
            description = "unbekannt"

        rows.append(
            f"{library.display_name}: "
            f"{description} (Sysroot-Metadaten)"
        )

        records.append({
            "family": family,
            "display_name": library.display_name,
            "version": version,
            "status": status,
            "candidate_versions": versions,
            "linked": None,
        })

    return {
        "scope": "prebuild_sysroot_metadata",
        "libraries": tuple(rows),
        "records": records,
        "discovery": report.to_dict(),
    }
