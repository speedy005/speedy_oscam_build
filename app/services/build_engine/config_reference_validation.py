"""Validate supported OSCam configuration revisions without shell execution."""

import hashlib
import re

from .config_editor import (
    ConfigEditorError,
    validate_content,
)

from .config_compatibility import (
    inspect_dependency_compatibility,
)

from .config_rules import (
    inspect_module_rules,
    preview_module_rules,
)


REFERENCE_SCRIPT_SHA256 = (
    "d1f11990870d119cb8989cb9f9e31d76be"
    "04aacf6cd296b3b5050a2694caf551"
)

REFERENCE_HEADER_LAYOUT_SHA256 = (
    "1304ff8085421605e2ac44dc08f9d1b74"
    "36369df9a62a72557a830794fae7ecb"
)

OPTION_LINE = re.compile(
    rb"(?m)^//(?=#define [A-Z][A-Z0-9_]* 1$)"
)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def header_layout_sha256(content):
    raw = validate_content(content)

    return sha256(
        OPTION_LINE.sub(b"", raw)
    )


REFERENCE_PROTECTED_STATES = {
    'CARDREADER_INTERNAL_AMSMC': True,
    'CARDREADER_INTERNAL_AZBOX': True,
    'CARDREADER_INTERNAL_COOLAPI': True,
    'CARDREADER_INTERNAL_COOLAPI2': True,
    'CARDREADER_INTERNAL_SCI': True,
    'CARDREADER_PCSC': True,
    'CARDREADER_SMART': True,
    'READER_DRECAS': True,
    'WITH_SSL': False,
}


def inspect_reference_validation(content, script):
    raw = validate_content(script)

    script_matches = (
        sha256(raw) == REFERENCE_SCRIPT_SHA256
    )

    layout_matches = (
        header_layout_sha256(content)
        == REFERENCE_HEADER_LAYOUT_SHA256
    )

    compatibility = inspect_dependency_compatibility(
        script
    )

    return {
        "script_matches": script_matches,
        "header_layout_matches": layout_matches,
        "dependency_rules_match": (
            compatibility["compatible"]
        ),
        "reference_recognized": (
            script_matches
            and layout_matches
            and compatibility["compatible"]
        ),
        "shell_executed": False,
        "workspace_modified": False,
        "publication_authorized": False,
    }


def validate_reference_preview(
    content,
    script,
    changes,
    *,
    expected_sha256,
    expected_rules_sha256,
    use_compress=False,
):
    validation = inspect_reference_validation(
        content,
        script,
    )

    if not validation["reference_recognized"]:
        raise ConfigEditorError(
            "Unsupported OSCam configuration reference."
        )

    catalog = inspect_module_rules(content, script)

    if catalog["ambiguous"] or catalog["unavailable"]:
        raise ConfigEditorError(
            "Configuration module states are incomplete."
        )

    states = {
        item["name"]: item["enabled"]
        for item in catalog["options"]
    }

    for name, expected in REFERENCE_PROTECTED_STATES.items():
        if states.get(name) is not expected:
            raise ConfigEditorError(
                f"Protected original module changed: {name}"
            )

    result = preview_module_rules(
        content,
        script,
        changes,
        expected_sha256=expected_sha256,
        expected_rules_sha256=expected_rules_sha256,
        use_compress=use_compress,
    )

    candidate = result["content"]

    if (
        header_layout_sha256(candidate)
        != REFERENCE_HEADER_LAYOUT_SHA256
    ):
        raise ConfigEditorError(
            "Candidate configuration layout changed."
        )

    candidate_catalog = inspect_module_rules(
        candidate,
        script,
    )

    if (
        candidate_catalog["ambiguous"]
        or candidate_catalog["unavailable"]
    ):
        raise ConfigEditorError(
            "Candidate module states are incomplete."
        )

    before = {
        item["name"]: item
        for item in catalog["options"]
    }

    after = {
        item["name"]: item
        for item in candidate_catalog["options"]
    }

    if set(before) != set(after):
        raise ConfigEditorError(
            "Candidate module catalog changed."
        )

    for name, item in before.items():
        if (
            not item["editable"]
            and name != "WITH_CARDREADER"
            and item["enabled"] != after[name]["enabled"]
        ):
            raise ConfigEditorError(
                f"Protected module changed: {name}"
            )

    result["reference_validation"] = validation
    result["publication_authorized"] = False

    return result
