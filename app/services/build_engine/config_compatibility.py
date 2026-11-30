"""Static compatibility checks for OSCam configuration rules."""

import hashlib
import re

from .config_editor import (
    ConfigEditorError,
    validate_content,
)


REFERENCE_DEPENDENCIES = (
    "enabled_any $(get_opts readers) $(get_opts card_readers) && enable_opt WITH_CARDREADER >/dev/null",
    "disabled_all $(get_opts readers) $(get_opts card_readers) && disable_opt WITH_CARDREADER >/dev/null",
    "disabled WEBIF && disable_opt WEBIF_LIVELOG >/dev/null",
    "disabled WEBIF && disable_opt WEBIF_JQUERY >/dev/null",
    "disabled WEBIF && disable_opt WEBIF_WIKI >/dev/null",
    "have_flag USE_COMPRESS && disable_opt WITH_COMPRESS_WEBIF >/dev/null",
    "enabled MODULE_CCCSHARE && enable_opt MODULE_CCCAM >/dev/null",
    "enabled_any CARDREADER_DB2COM CARDREADER_MP35 CARDREADER_SC8IN1 CARDREADER_STINGER && enable_opt CARDREADER_PHOENIX >/dev/null",
    "enabled CS_CACHEEX_AIO && enable_opt CS_CACHEEX >/dev/null",
)


def normalize_rule(line):
    return " ".join(line.strip().split())


def extract_dependency_rules(script):
    validate_content(script)

    lines = script.splitlines()

    starts = [
        index
        for index, line in enumerate(lines)
        if re.fullmatch(
            r"[ \t]*update_deps[ \t]*\([ \t]*\)[ \t]*\{[ \t]*",
            line,
        )
    ]

    if len(starts) != 1:
        raise ConfigEditorError(
            "Dependency function missing or ambiguous."
        )

    rules = []

    for line in lines[starts[0] + 1:]:
        stripped = line.strip()

        if stripped == "}":
            return tuple(rules)

        if not stripped or stripped.startswith("#"):
            continue

        rules.append(normalize_rule(line))

    raise ConfigEditorError(
        "Dependency function is incomplete."
    )


def inspect_dependency_compatibility(script):
    raw = validate_content(script)

    reference = tuple(
        normalize_rule(rule)
        for rule in REFERENCE_DEPENDENCIES
    )

    try:
        discovered = extract_dependency_rules(script)

    except ConfigEditorError as exc:
        return {
            "compatible": False,
            "rules_complete": False,
            "script_sha256": hashlib.sha256(raw).hexdigest(),
            "reference_count": len(reference),
            "discovered_count": 0,
            "missing_rules": list(reference),
            "unknown_rules": [],
            "order_matches": False,
            "error": str(exc),
            "write_supported": False,
        }

    missing = [
        rule
        for rule in reference
        if rule not in discovered
    ]

    unknown = [
        rule
        for rule in discovered
        if rule not in reference
    ]

    exact_match = discovered == reference

    return {
        "compatible": exact_match,
        "rules_complete": False,
        "script_sha256": hashlib.sha256(raw).hexdigest(),
        "reference_count": len(reference),
        "discovered_count": len(discovered),
        "missing_rules": missing,
        "unknown_rules": unknown,
        "order_matches": exact_match,
        "error": None if exact_match else (
            "Dependency rules differ from reference."
        ),
        "write_supported": False,
    }
