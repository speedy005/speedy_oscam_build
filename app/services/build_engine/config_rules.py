"""Declarative OSCam module rules without shell execution."""

import hashlib
import re

from .config_editor import (
    ConfigEditorError,
    inspect_configuration,
    preview_configuration,
    validate_content,
)


GROUPS = (
    "addons",
    "protocols",
    "readers",
    "card_readers",
)

NAME = re.compile(r"[A-Z][A-Z0-9_]*")


def discover_groups(script: str) -> dict:
    validate_content(script)

    groups = {}
    seen = set()

    for group in GROUPS:
        assignments = re.findall(
            rf"^[ \t]*{group}[ \t]*=.*$",
            script,
            re.MULTILINE,
        )

        if len(assignments) != 1:
            raise ConfigEditorError(
                f"Missing or ambiguous group: {group}"
            )

        match = re.fullmatch(
            rf'[ \t]*{group}[ \t]*=[ \t]*'
            r'"([A-Z0-9_ \t]*)"[ \t]*\r?',
            assignments[0],
        )

        if match is None:
            raise ConfigEditorError(
                f"Unsupported group declaration: {group}"
            )

        names = match.group(1).split()

        for name in names:
            if not NAME.fullmatch(name):
                raise ConfigEditorError(
                    f"Invalid module name: {name}"
                )

            if name in seen:
                raise ConfigEditorError(
                    f"Duplicate module: {name}"
                )

            seen.add(name)

        groups[group] = names

    if len(seen) > 512:
        raise ConfigEditorError("Too many modules.")

    return groups


def inspect_module_rules(content: str, script: str) -> dict:
    groups = discover_groups(script)
    configuration = inspect_configuration(content)

    membership = {
        name: group
        for group, names in groups.items()
        for name in names
    }

    options = []

    for item in configuration["options"]:
        name = item["name"]

        options.append({
            **item,
            "group": membership.get(name, "internal"),
            "editable": (
                name in membership
                and name != "WITH_CARDREADER"
                and not name.startswith("CARDREADER_INTERNAL_")
                and name not in {
                    "CARDREADER_SMART",
                    "CARDREADER_PCSC",
                }
            ),
        })

    available = {item["name"] for item in options}

    return {
        "sha256": configuration["sha256"],
        "rules_sha256": hashlib.sha256(
            script.encode("utf-8")
        ).hexdigest(),
        "groups": groups,
        "options": options,
        "ambiguous": configuration["ambiguous"],
        "unavailable": sorted(set(membership) - available),
        "editable_count": sum(
            item["editable"] for item in options
        ),
    }


def preview_module_rules(
    content: str,
    script: str,
    changes: dict[str, bool],
    *,
    expected_sha256: str,
    expected_rules_sha256: str,
    use_compress: bool = False,
) -> dict:
    if type(use_compress) is not bool:
        raise ConfigEditorError("Invalid compression flag.")

    catalog = inspect_module_rules(content, script)

    if expected_sha256 != catalog["sha256"]:
        raise ConfigEditorError("Configuration checksum changed.")

    if expected_rules_sha256 != catalog["rules_sha256"]:
        raise ConfigEditorError("Module rules checksum changed.")

    if not isinstance(changes, dict) or len(changes) > 512:
        raise ConfigEditorError("Invalid module changes.")

    editable = {
        item["name"]
        for item in catalog["options"]
        if item["editable"]
    }

    states = {
        item["name"]: item["enabled"]
        for item in catalog["options"]
    }

    requested = {}

    for name, enabled in changes.items():
        if name not in editable:
            raise ConfigEditorError(
                f"Module is not editable: {name}"
            )

        if type(enabled) is not bool:
            raise ConfigEditorError(
                f"Invalid module state: {name}"
            )

        requested[name] = enabled

    states.update(requested)
    resolved = dict(requested)
    automatic = []

    def force(name, enabled, reason):
        if name not in states:
            if enabled:
                raise ConfigEditorError(
                    f"Required module unavailable: {name}"
                )
            return

        if name not in editable and name != "WITH_CARDREADER":
            raise ConfigEditorError(
                f"Dependency is not editable: {name}"
            )

        if states[name] == enabled:
            return

        automatic.append({
            "name": name,
            "previous": states[name],
            "enabled": enabled,
            "reason": reason,
        })

        states[name] = enabled
        resolved[name] = enabled

    readers = (
        catalog["groups"]["readers"]
        + catalog["groups"]["card_readers"]
    )

    if readers:
        missing = [
            name for name in readers
            if name not in states
        ]

        if missing:
            raise ConfigEditorError(
                "Reader states unavailable: "
                + ", ".join(missing)
            )

        force(
            "WITH_CARDREADER",
            any(states[name] for name in readers),
            "Derived from reader selection",
        )

    if states.get("WEBIF") is False:
        for name in (
            "WEBIF_LIVELOG",
            "WEBIF_JQUERY",
            "WEBIF_WIKI",
        ):
            force(name, False, "WEBIF disabled")

    if use_compress:
        force(
            "WITH_COMPRESS_WEBIF",
            False,
            "Binary compression enabled",
        )

    if states.get("MODULE_CCCSHARE"):
        force(
            "MODULE_CCCAM",
            True,
            "Required by MODULE_CCCSHARE",
        )

    if any(states.get(name) for name in (
        "CARDREADER_DB2COM",
        "CARDREADER_MP35",
        "CARDREADER_SC8IN1",
        "CARDREADER_STINGER",
    )):
        force(
            "CARDREADER_PHOENIX",
            True,
            "Required by card reader driver",
        )

    if states.get("CS_CACHEEX_AIO"):
        force(
            "CS_CACHEEX",
            True,
            "Required by CS_CACHEEX_AIO",
        )

    result = preview_configuration(
        content,
        resolved,
        expected_sha256=expected_sha256,
    )

    required_flags = []

    if states.get("MODULE_STREAMRELAY"):
        required_flags.append("USE_LIBDVBCSA")

    if states.get("WITH_SIGNING"):
        required_flags.extend([
            "USE_SSL",
            "USE_LIBCRYPTO",
        ])

    for name, flag in (
        ("CARDREADER_STAPI", "USE_STAPI"),
        ("CARDREADER_STAPI5", "USE_STAPI5"),
    ):
        if states.get(name):
            required_flags.append(flag)

    result.update({
        "rules_sha256": catalog["rules_sha256"],
        "requested_changes": requested,
        "automatic_changes": automatic,
        "required_build_flags": sorted(set(required_flags)),
        "rules_complete": False,
    })

    return result
