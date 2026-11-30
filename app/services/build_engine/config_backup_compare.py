"""Read-only comparison of configuration backups."""

from .config_editor import ConfigEditorError

from .config_backup import (
    HEX32,
    HEX64,
    validate_id,
    load_config_backup,
    digest,
)

from .config_workspace import configuration_access

from .config_rules import inspect_module_rules

from .config_reference_validation import (
    validate_reference_preview,
)

from .config_libraries import (
    inspect_library_requirements,
)

from .config_studio import (
    resolve_studio_toolchain,
    studio_revision,
)


def compare_configuration_backup(
    build_id,
    backup_id,
    *,
    backup_dir,
    **access,
):
    validate_id(build_id, HEX32)
    validate_id(backup_id, HEX64)

    with configuration_access(
        build_id,
        **access,
    ) as files:
        content, script = files

        stored = load_config_backup(
            backup_dir,
            backup_id,
        )

        if stored["build_id"] != build_id:
            raise ConfigEditorError(
                "Backup belongs to another build."
            )

        if stored["config_sh"] != script:
            raise ConfigEditorError(
                "Backup configuration rules differ."
            )

        target = stored["config_h"]

        current = inspect_module_rules(
            content,
            script,
        )

        previous = inspect_module_rules(
            target,
            script,
        )

        if (
            current["ambiguous"]
            or current["unavailable"]
            or previous["ambiguous"]
            or previous["unavailable"]
        ):
            raise ConfigEditorError(
                "Incomplete module catalog."
            )

        before = {
            item["name"]: item
            for item in current["options"]
        }

        after = {
            item["name"]: item
            for item in previous["options"]
        }

        if set(before) != set(after):
            raise ConfigEditorError(
                "Backup module catalog differs."
            )

        differences = []
        requested = {}

        for name in sorted(before):
            old = before[name]["enabled"]
            new = after[name]["enabled"]

            if old == new:
                continue

            editable = before[name]["editable"]

            differences.append({
                "name": name,
                "current": old,
                "backup": new,
                "editable": editable,
                "group": before[name]["group"],
            })

            if editable:
                requested[name] = new

        flags, toolchain = resolve_studio_toolchain(
            build_id,
            (),
            access,
        )

        revision = studio_revision(
            current,
            toolchain,
        )

        current_libraries = (
            inspect_library_requirements(
                content,
                flags,
            )
        )

        backup_libraries = (
            inspect_library_requirements(
                target,
                flags,
            )
        )

        restore_supported = False
        reason = "Verified toolchain revision required."

        if revision is not None:
            try:
                preview = validate_reference_preview(
                    content,
                    script,
                    requested,
                    expected_sha256=current["sha256"],
                    expected_rules_sha256=(
                        current["rules_sha256"]
                    ),
                    use_compress=(
                        "USE_COMPRESS" in flags
                    ),
                )

                if target == content:
                    reason = "Configuration already matches."

                elif preview["content"] != target:
                    reason = (
                        "Backup cannot be reproduced "
                        "with current configuration rules."
                    )

                else:
                    restore_supported = True
                    reason = "Verified restore candidate."

            except ConfigEditorError as exc:
                reason = str(exc)[:512]

        old_libraries = set(
            current_libraries["external_libraries"]
        )

        new_libraries = set(
            backup_libraries["external_libraries"]
        )

        return {
            "schema_version": 1,
            "successful": True,
            "build_id": build_id,
            "backup_id": backup_id,
            "mode": "backup_compare",
            "backup_verified": True,
            "revision": revision,
            "candidate_sha256": digest(
                target.encode("utf-8")
            ),
            "changed_count": len(differences),
            "changes": differences,
            "requested_changes": requested,
            "library_changes": {
                "added": sorted(
                    new_libraries - old_libraries
                ),
                "removed": sorted(
                    old_libraries - new_libraries
                ),
                "unchanged": sorted(
                    old_libraries & new_libraries
                ),
            },
            "restore_supported": restore_supported,
            "restore_reason": reason,
            "workspace_modified": False,
            "published": False,
        }
