"""Translate explicit Nitro feature selections into configuration changes."""

from app.services.nitro_settings import (
    settings_schema,
    validate_feature_selection,
)


def feature_changes(selection):
    """Preserve source defaults unless an explicit selection exists."""
    if selection is None:
        return {}

    selected = validate_feature_selection(selection)
    groups = settings_schema()["feature_groups"]

    changes = {}

    for group, names in groups.items():
        enabled = set(selected[group])

        for name in names:
            if name in changes:
                raise ValueError(
                    f"Duplicate Nitro feature: {name}"
                )

            changes[name] = name in enabled

    return changes


def resolve_feature_changes(selection, catalog):
    """Reject unavailable requested features instead of ignoring them."""
    changes = feature_changes(selection)

    if selection is None:
        return {}

    available = {
        item["name"]: item
        for item in catalog["options"]
    }

    result = {}

    for name, enabled in changes.items():
        item = available.get(name)

        if item is None:
            if enabled:
                raise ValueError(
                    f"Requested Nitro feature unavailable: {name}"
                )
            continue

        if item["enabled"] == enabled:
            continue

        if not item["editable"]:
            raise ValueError(
                f"Requested Nitro feature not editable: {name}"
            )

        result[name] = enabled

    return result


def preview_nitro_configuration(
    content,
    script,
    selection,
    *,
    use_compress=False,
):
    """Resolve S3 selections using the existing protected rules."""

    from app.services.build_engine.config_rules import (
        inspect_module_rules,
    )
    from app.services.build_engine.config_reference_validation import (
        validate_reference_preview,
    )

    if type(use_compress) is not bool:
        raise ValueError("Invalid compression option.")

    if selection is None:
        return None

    catalog = inspect_module_rules(content, script)

    if catalog["ambiguous"] or catalog["unavailable"]:
        raise ValueError(
            "Incomplete OSCam configuration catalog."
        )

    changes = resolve_feature_changes(
        selection,
        catalog,
    )

    preview = validate_reference_preview(
        content,
        script,
        changes,
        expected_sha256=catalog["sha256"],
        expected_rules_sha256=catalog["rules_sha256"],
        use_compress=use_compress,
    )

    if preview["successful"] is not True:
        raise ValueError("Nitro configuration preview failed.")

    return {
        "changes": changes,
        "expected_sha256": catalog["sha256"],
        "expected_rules_sha256": catalog["rules_sha256"],
        "expected_candidate_sha256": (
            preview["candidate_sha256"]
        ),
        "automatic_changes": preview["automatic_changes"],
        "required_build_flags": (
            preview["required_build_flags"]
        ),
        "preview": preview,
    }
