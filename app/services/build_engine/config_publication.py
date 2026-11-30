"""Fail-closed publication guard for configuration changes."""

from .config_editor import (
    ConfigEditorError,
    validate_content,
)

from .config_backup import (
    digest,
    load_config_backup,
)


def verify_publication(
    transaction,
    *,
    build_id,
    backup_dir,
    current_content,
    current_script,
    expected_candidate_sha256,
):
    if not isinstance(transaction, dict):
        raise ConfigEditorError(
            "Invalid configuration transaction."
        )

    if transaction.get("successful") is not True:
        raise ConfigEditorError(
            "Transaction was not successful."
        )

    if transaction.get("build_id") != build_id:
        raise ConfigEditorError(
            "Transaction build identity mismatch."
        )

    if transaction.get("mode") != "transaction_preview":
        raise ConfigEditorError(
            "Invalid transaction mode."
        )

    if transaction.get("published") is not False:
        raise ConfigEditorError(
            "Transaction already published."
        )

    if transaction.get("workspace_modified") is not False:
        raise ConfigEditorError(
            "Workspace already modified."
        )

    if transaction.get("rules_complete") is not True:
        raise ConfigEditorError(
            "Configuration rules are incomplete."
        )

    original_hash = digest(
        validate_content(current_content)
    )

    rules_hash = digest(
        validate_content(current_script)
    )

    if transaction.get("original_sha256") != original_hash:
        raise ConfigEditorError(
            "Original configuration changed."
        )

    if transaction.get("rules_sha256") != rules_hash:
        raise ConfigEditorError(
            "Configuration rules changed."
        )

    candidate = transaction.get("content")
    candidate_hash = digest(validate_content(candidate))

    if (
        transaction.get("candidate_sha256")
        != candidate_hash
        or expected_candidate_sha256
        != candidate_hash
    ):
        raise ConfigEditorError(
            "Candidate checksum mismatch."
        )

    if candidate == current_content:
        raise ConfigEditorError(
            "No configuration changes to publish."
        )

    backup = transaction.get("backup")

    if (
        transaction.get("backup_verified") is not True
        or not isinstance(backup, dict)
        or backup.get("verified") is not True
    ):
        raise ConfigEditorError(
            "Verified backup required."
        )

    stored = load_config_backup(
        backup_dir,
        backup.get("backup_id"),
    )

    if (
        stored["build_id"] != build_id
        or stored["config_h"] != current_content
        or stored["config_sh"] != current_script
    ):
        raise ConfigEditorError(
            "Backup does not match current configuration."
        )

    return {
        "verified": True,
        "build_id": build_id,
        "backup_id": backup["backup_id"],
        "original_sha256": original_hash,
        "candidate_sha256": candidate_hash,
        "rules_sha256": rules_hash,
        "content": candidate,
        "published": False,
        "workspace_modified": False,
    }
