"""Apply verified OSCam configuration changes in a prepared workspace."""

from contextlib import nullcontext
from pathlib import Path

from app.core import config

from ..toolchain_manager.build_access import (
    toolchain_build_access,
)

from .config_workspace import (
    patch_build_access,
    lock_workspace,
    read_workspace_configuration,
)

from .config_editor import ConfigEditorError

from .config_recovery_storage import (
    require_recovery_clear,
    make_recovery_record,
    save_recovery_record,
    complete_recovery_record,
)

from .config_rules import inspect_module_rules

from .config_toolchain import inspect_toolchain_context

from .config_revision_guard import (
    verify_configuration_revision,
    compare_checksum,
)

from .config_reference_validation import (
    validate_reference_preview,
)

from .config_backup import (
    digest,
    save_config_backup,
    load_config_backup,
)

from .config_atomic_writer import (
    replace_configuration_header,
    ConfigurationRecoveryRequired,
)


def apply_configuration(
    build_id,
    changes,
    *,
    backup_dir,
    expected_sha256,
    expected_rules_sha256,
    expected_recipe_sha256,
    expected_candidate_sha256,
    use_compress=False,
    **access,
):
    if type(use_compress) is not bool:
        raise ConfigEditorError(
            "Invalid compression option."
        )

    session = access["monitor"].get_session(build_id)
    toolchain_id = session.get("toolchain")

    if not toolchain_id:
        raise ConfigEditorError(
            "Toolchain profile not resolved."
        )

    guard = (
        nullcontext()
        if toolchain_id == "native"
        else toolchain_build_access(
            Path(config.TOOLCHAIN_DIR)
        )
    )

    expected_revision = {
        "config_sha256": expected_sha256,
        "rules_sha256": expected_rules_sha256,
        "recipe_sha256": expected_recipe_sha256,
    }

    with guard:
        with patch_build_access(
            build_id,
            **access,
        ) as workspace:
            with lock_workspace(workspace) as root:

                recovery_dir = (
                    Path(backup_dir) / "recovery"
                )

                require_recovery_clear(
                    recovery_dir, build_id
                )

                def resolve_context():
                    current = access["monitor"].get_session(
                        build_id
                    )

                    if (
                        current.get("toolchain") != toolchain_id
                        or current.get("status") != "running"
                    ):
                        raise ConfigEditorError(
                            "Build session changed."
                        )

                    return inspect_toolchain_context(
                        toolchain_id
                    )

                content, script = (
                    read_workspace_configuration(root)
                )

                toolchain = resolve_context()

                modules = inspect_module_rules(
                    content,
                    script,
                )

                verify_configuration_revision(
                    expected_revision,
                    modules,
                    toolchain,
                )

                effective_compression = (
                    use_compress
                    or "USE_COMPRESS" in (
                        toolchain["configured_flags"]
                    )
                )

                preview = validate_reference_preview(
                    content,
                    script,
                    changes,
                    expected_sha256=expected_sha256,
                    expected_rules_sha256=expected_rules_sha256,
                    use_compress=effective_compression,
                )

                candidate = preview["content"]

                candidate_hash = digest(
                    candidate.encode("utf-8")
                )

                compare_checksum(
                    expected_candidate_sha256,
                    candidate_hash,
                    "Candidate configuration",
                )

                compare_checksum(
                    preview["candidate_sha256"],
                    candidate_hash,
                    "Computed candidate",
                )

                if candidate == content:
                    return {
                        "successful": True,
                        "build_id": build_id,
                        "mode": "apply",
                        "published": False,
                        "workspace_modified": False,
                        "backup": None,
                        "candidate_sha256": candidate_hash,
                    }

                backup = save_config_backup(
                    backup_dir,
                    build_id,
                    content,
                    script,
                )

                if backup.get("verified") is not True:
                    raise ConfigEditorError(
                        "Verified backup required."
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
                        "Backup verification failed."
                    )

                current_content, current_script = (
                    read_workspace_configuration(root)
                )

                verify_configuration_revision(
                    expected_revision,
                    inspect_module_rules(
                        current_content,
                        current_script,
                    ),
                    resolve_context(),
                )

                recovery_record = make_recovery_record(
                    build_id,
                    backup_id=backup["backup_id"],
                    original_sha256=expected_sha256,
                    rules_sha256=expected_rules_sha256,
                    recipe_sha256=expected_recipe_sha256,
                    candidate_sha256=candidate_hash,
                )

                saved_record = save_recovery_record(
                    recovery_dir,
                    recovery_record,
                )

                if saved_record != recovery_record:
                    raise ConfigEditorError(
                        "Recovery record verification failed."
                    )

                try:
                    written = replace_configuration_header(
                        root,
                        candidate,
                        expected_sha256=expected_sha256,
                        expected_rules_sha256=expected_rules_sha256,
                        expected_candidate_sha256=candidate_hash,
                    )

                except ConfigurationRecoveryRequired as exc:
                    raise ConfigurationRecoveryRequired(
                        f"{exc} Backup ID: {backup['backup_id']}"
                    ) from exc


                try:
                    if (
                        written.get("successful") is not True
                        or written.get("workspace_modified")
                            is not True
                        or written.get("candidate_sha256")
                            != candidate_hash
                    ):
                        raise ConfigEditorError(
                            "Invalid publication result."
                        )

                    final_content, final_script = (
                        read_workspace_configuration(root)
                    )

                    final_revision = (
                        verify_configuration_revision(
                            {
                                "config_sha256":
                                    candidate_hash,
                                "rules_sha256":
                                    expected_rules_sha256,
                                "recipe_sha256":
                                    expected_recipe_sha256,
                            },
                            inspect_module_rules(
                                final_content,
                                final_script,
                            ),
                            resolve_context(),
                        )["revision"]
                    )

                    completion = complete_recovery_record(
                        recovery_dir,
                        recovery_record,
                        actual_sha256=(
                            final_revision["config_sha256"]
                        ),
                        actual_rules_sha256=(
                            final_revision["rules_sha256"]
                        ),
                        actual_recipe_sha256=(
                            final_revision["recipe_sha256"]
                        ),
                    )

                    if (
                        completion.get("successful")
                            is not True
                        or completion.get("outcome")
                            != "candidate_verified"
                        or completion.get("recovery_required")
                            is not False
                    ):
                        raise ConfigEditorError(
                            "Recovery completion failed."
                        )

                except (OSError, ValueError) as exc:
                    raise ConfigurationRecoveryRequired(
                        "Final configuration verification "
                        "failed. Recovery required. "
                        f"Backup ID: {backup['backup_id']}"
                    ) from exc

                return {
                    "recovery_required": False,
                    "recovery_completed": True,
                    "successful": written["successful"],
                    "build_id": build_id,
                    "mode": "apply",
                    "published": written["workspace_modified"],
                    "workspace_modified": (
                        written["workspace_modified"]
                    ),
                    "backup": backup,
                    "backup_verified": True,
                    "candidate_sha256": candidate_hash,
                    "changed_count": preview["changed_count"],
                    "changes": preview["changes"],
                    "automatic_changes": (
                        preview["automatic_changes"]
                    ),
                    "required_build_flags": (
                        preview["required_build_flags"]
                    ),
                    "reference_validation": (
                        preview["reference_validation"]
                    ),
                    "compiler_executed": False,
                    "rules_complete": False,
                }
