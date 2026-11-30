"""Controlled restoration of verified configuration backups."""

from .config_editor import ConfigEditorError

from .config_backup import (
    HEX32,
    HEX64,
    validate_id,
)

from .config_backup_compare import (
    compare_configuration_backup,
)

from .config_revision_guard import (
    compare_checksum,
)

from .config_apply import apply_configuration


def restore_configuration_backup(
    build_id,
    backup_id,
    *,
    backup_dir,
    expected_sha256,
    expected_rules_sha256,
    expected_recipe_sha256,
    expected_candidate_sha256,
    **access,
):
    validate_id(build_id, HEX32)
    validate_id(backup_id, HEX64)

    comparison = compare_configuration_backup(
        build_id,
        backup_id,
        backup_dir=backup_dir,
        **access,
    )

    if (
        comparison.get("successful") is not True
        or comparison.get("backup_verified") is not True
        or comparison.get("build_id") != build_id
        or comparison.get("backup_id") != backup_id
        or comparison.get("workspace_modified") is not False
    ):
        raise ConfigEditorError(
            "Invalid backup comparison."
        )

    if comparison.get("restore_supported") is not True:
        raise ConfigEditorError(
            comparison.get(
                "restore_reason",
                "Backup restoration unavailable.",
            )
        )

    revision = comparison.get("revision")

    if not isinstance(revision, dict):
        raise ConfigEditorError(
            "Verified revision required."
        )

    for key, expected in (
        ("config_sha256", expected_sha256),
        ("rules_sha256", expected_rules_sha256),
        ("recipe_sha256", expected_recipe_sha256),
    ):
        compare_checksum(
            expected,
            revision.get(key),
            key,
        )

    compare_checksum(
        expected_candidate_sha256,
        comparison["candidate_sha256"],
        "Restore candidate",
    )

    result = apply_configuration(
        build_id,
        comparison["requested_changes"],
        backup_dir=backup_dir,
        expected_sha256=expected_sha256,
        expected_rules_sha256=expected_rules_sha256,
        expected_recipe_sha256=expected_recipe_sha256,
        expected_candidate_sha256=expected_candidate_sha256,
        use_compress=False,
        **access,
    )

    return {
        **result,
        "mode": "restore",
        "restored_backup_id": backup_id,
        "restored": (
            result.get("successful") is True
            and result.get("published") is True
            and result.get("workspace_modified") is True
            and result.get("backup_verified") is True
        ),
    }
