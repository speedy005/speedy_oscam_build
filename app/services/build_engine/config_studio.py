"""Unified read-only OSCam Configuration Studio service."""

from .config_editor import ConfigEditorError

from .config_reference_validation import (
    validate_reference_preview,
)
from .config_toolchain import inspect_toolchain_context

from .config_revision_guard import (
    configuration_revision,
    verify_configuration_revision,
)


from .config_library_access import (
    inspect_studio_library_inventory,
)

from .config_workspace import configuration_access

from .config_rules import (
    inspect_module_rules,
    preview_module_rules,
)

from .config_compatibility import (
    inspect_dependency_compatibility,
)

from .config_libraries import (
    inspect_library_requirements,
)




def resolve_studio_toolchain(build_id, configured_flags, access):
    if not isinstance(
        configured_flags,
        (tuple, list, set, frozenset),
    ):
        raise ConfigEditorError("Invalid build flags.")

    if len(configured_flags) > 512:
        raise ConfigEditorError("Too many build flags.")

    session = access["monitor"].get_session(build_id)
    toolchain_id = session.get("toolchain")

    if not toolchain_id:
        return configured_flags, {
            "toolchain_id": None,
            "profile_resolved": False,
            "configured_flags": [],
            "toolchain_verified": False,
            "library_availability_verified": False,
            "compiler_executed": False,
        }

    context = inspect_toolchain_context(toolchain_id)

    flags = (
        list(configured_flags)
        + context["configured_flags"]
    )

    return flags, context


def studio_revision(modules, toolchain):
    if not toolchain.get("profile_resolved"):
        return None

    return configuration_revision(modules, toolchain)


def inspect_configuration_studio(
    build_id,
    *,
    configured_flags=(),
    **access,
):
    with configuration_access(
        build_id,
        **access,
    ) as files:
        content, script = files

        configured_flags, toolchain = resolve_studio_toolchain(
            build_id,
            configured_flags,
            access,
        )

        modules = inspect_module_rules(
            content,
            script,
        )

        compatibility = (
            inspect_dependency_compatibility(script)
        )

        libraries = inspect_library_requirements(
            content,
            configured_flags,
        )

        response = {
            "schema_version": 1,
            "build_id": build_id,
            "toolchain": toolchain,
            "revision": studio_revision(
                inspect_module_rules(content, script),
                toolchain,
            ),
            "mode": "inspect",
            "successful": True,
            "modules": modules,
            "compatibility": compatibility,
            "libraries": libraries,
            "rules_complete": False,
            "write_supported": False,
            "workspace_modified": False,
        }

    response["library_inventory"] = inspect_studio_library_inventory(
        toolchain,
        libraries,
    )

    return response


def preview_configuration_studio(
    build_id,
    changes,
    *,
    expected_sha256,
    expected_rules_sha256,
    expected_recipe_sha256=None,
    configured_flags=(),
    use_compress=False,
    **access,
):
    hypothetical_flags = bool(configured_flags)

    if type(use_compress) is not bool:
        raise ConfigEditorError(
            "Invalid compression option."
        )

    with configuration_access(
        build_id,
        **access,
    ) as files:
        content, script = files

        configured_flags, toolchain = resolve_studio_toolchain(
            build_id,
            configured_flags,
            access,
        )

        modules = inspect_module_rules(content, script)

        revision_verified = False

        if expected_recipe_sha256 is not None:
            verification = verify_configuration_revision(
                {
                    "config_sha256": expected_sha256,
                    "rules_sha256": expected_rules_sha256,
                    "recipe_sha256": expected_recipe_sha256,
                },
                modules,
                toolchain,
            )

            revision_verified = verification[
                "revision_verified"
            ]

        current_libraries = (
            inspect_library_requirements(
                content,
                configured_flags,
            )
        )

        flags = set(
            current_libraries["configured_flags"]
        )

        if use_compress:
            flags.add("USE_COMPRESS")

        effective_compression = (
            "USE_COMPRESS" in flags
        )

        preview = preview_module_rules(
            content,
            script,
            changes,
            expected_sha256=expected_sha256,
            expected_rules_sha256=expected_rules_sha256,
            use_compress=effective_compression,
        )

        apply_supported = False
        apply_reason = "Verified revision required."

        if revision_verified and not hypothetical_flags:
            try:
                validated = validate_reference_preview(
                    content,
                    script,
                    changes,
                    expected_sha256=expected_sha256,
                    expected_rules_sha256=expected_rules_sha256,
                    use_compress=effective_compression,
                )

                apply_supported = (
                    validated["content"] == preview["content"]
                    and validated["candidate_sha256"]
                    == preview["candidate_sha256"]
                    and validated["changed_count"] > 0
                )

                apply_reason = (
                    "Verified configuration preview."
                    if apply_supported
                    else "No verified changes to apply."
                )

            except ConfigEditorError as exc:
                apply_reason = str(exc)[:512]

        candidate = preview["content"]

        candidate_libraries = (
            inspect_library_requirements(
                candidate,
                sorted(flags),
            )
        )

        before = set(
            current_libraries["external_libraries"]
        )

        after = set(
            candidate_libraries["external_libraries"]
        )

        response = {
            "schema_version": 1,
            "build_id": build_id,
            "toolchain": toolchain,
            "revision": studio_revision(
                inspect_module_rules(content, script),
                toolchain,
            ),
            "mode": "preview",
            "revision_verified": revision_verified,
            "apply_supported": apply_supported,
            "apply_reason": apply_reason,
            "successful": preview["successful"],
            "preview": preview,
            "compatibility": (
                inspect_dependency_compatibility(script)
            ),
            "current_libraries": current_libraries,
            "candidate_libraries": candidate_libraries,
            "library_changes": {
                "added": sorted(after - before),
                "removed": sorted(before - after),
                "unchanged": sorted(before & after),
            },
            "compression_requested": effective_compression,
            "rules_complete": False,
            "write_supported": False,
            "workspace_modified": False,
        }

    response["library_inventory"] = inspect_studio_library_inventory(
        toolchain,
        candidate_libraries,
    )

    return response
