"""Revision checks for configuration preview and publication."""

import hmac
import re

from .config_editor import ConfigEditorError


SHA256 = re.compile(r"[a-f0-9]{64}")


def validate_checksum(value, label):
    if (
        not isinstance(value, str)
        or SHA256.fullmatch(value) is None
    ):
        raise ConfigEditorError(
            f"Invalid {label} checksum."
        )

    return value


def compare_checksum(expected, actual, label):
    expected = validate_checksum(expected, label)
    actual = validate_checksum(actual, label)

    if not hmac.compare_digest(expected, actual):
        raise ConfigEditorError(
            f"{label} changed. Refresh configuration."
        )


def configuration_revision(modules, toolchain):
    if not isinstance(modules, dict):
        raise ConfigEditorError(
            "Invalid configuration metadata."
        )

    if not isinstance(toolchain, dict):
        raise ConfigEditorError(
            "Invalid toolchain metadata."
        )

    if toolchain.get("profile_resolved") is not True:
        raise ConfigEditorError(
            "Toolchain profile not resolved."
        )

    return {
        "config_sha256": validate_checksum(
            modules.get("sha256"),
            "Configuration",
        ),
        "rules_sha256": validate_checksum(
            modules.get("rules_sha256"),
            "Configuration rules",
        ),
        "recipe_sha256": validate_checksum(
            toolchain.get("recipe_sha256"),
            "Build recipe",
        ),
    }


def verify_configuration_revision(
    expected,
    modules,
    toolchain,
):
    if not isinstance(expected, dict):
        raise ConfigEditorError(
            "Invalid expected revision."
        )

    current = configuration_revision(
        modules,
        toolchain,
    )

    if set(expected) != set(current):
        raise ConfigEditorError(
            "Incomplete configuration revision."
        )

    labels = {
        "config_sha256": "Configuration",
        "rules_sha256": "Configuration rules",
        "recipe_sha256": "Build recipe",
    }

    for key, label in labels.items():
        compare_checksum(
            expected[key],
            current[key],
            label,
        )

    return {
        "revision": current,
        "revision_verified": True,
        "publication_authorized": False,
        "workspace_modified": False,
    }
