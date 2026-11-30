"""Prepare verified configuration transactions without publication."""

from .config_editor import ConfigEditorError
from .config_rules import preview_module_rules
from .config_workspace import configuration_access
from .config_backup import (
    save_config_backup,
    load_config_backup,
    digest,
)


def prepare_configuration_transaction(
    build_id,
    changes,
    *,
    backup_dir,
    expected_sha256,
    expected_rules_sha256,
    use_compress=False,
    **access,
):
    with configuration_access(
        build_id,
        **access,
    ) as files:
        content, script = files

        result = preview_module_rules(
            content,
            script,
            changes,
            expected_sha256=expected_sha256,
            expected_rules_sha256=expected_rules_sha256,
            use_compress=use_compress,
        )

        candidate = result["content"]

        if digest(candidate.encode("utf-8")) != (
            result["candidate_sha256"]
        ):
            raise ConfigEditorError(
                "Candidate checksum mismatch."
            )

        backup = None

        if candidate != content:
            backup = save_config_backup(
                backup_dir,
                build_id,
                content,
                script,
            )

            stored = load_config_backup(
                backup_dir,
                backup["backup_id"],
            )

            if (
                stored["build_id"] != build_id
                or stored["config_h"] != content
                or stored["config_sh"] != script
            ):
                raise ConfigEditorError(
                    "Transaction backup verification failed."
                )

        return {
            **result,
            "build_id": build_id,
            "mode": "transaction_preview",
            "backup": backup,
            "backup_verified": backup is not None,
            "publication_supported": False,
            "published": False,
            "workspace_modified": False,
        }
