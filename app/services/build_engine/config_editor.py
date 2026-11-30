"""Standalone OSCam configuration inspection and preview."""

from dataclasses import dataclass, asdict
import hashlib
import re


MAX_CONFIG_BYTES = 1024 * 1024

OPTION = re.compile(
    r"(?P<indent>[ \t]*)"
    r"(?P<disabled>//[ \t]*)?"
    r"(?P<define>#[ \t]*define[ \t]+)"
    r"(?P<name>[A-Z][A-Z0-9_]*)"
    r"(?P<value>[ \t]+1)"
    r"(?P<tail>[ \t]*(?://[^\r\n]*)?)"
    r"(?P<newline>\r\n|\n|\r)?"
)


class ConfigEditorError(ValueError):
    """Invalid or ambiguous OSCam configuration."""


@dataclass(frozen=True)
class ConfigOption:
    name: str
    enabled: bool
    category: str
    line: int


def category_for(name: str) -> str:
    if name.startswith("WEBIF"):
        return "webinterface"

    if name.startswith("CARDREADER_"):
        return "cardreaders"

    if name.startswith("READER_"):
        return "reader_systems"

    if name == "MODULE_STREAMRELAY":
        return "extensions"

    if name.startswith("MODULE_"):
        return "protocols"

    if name in {
        "WITH_EMU",
        "WITH_ARM_NEON",
        "WITH_SIGNING",
    }:
        return "extensions"

    if name in {
        "WITH_SSL",
        "WITH_LIBUSB",
        "WITH_PCSC",
        "WITH_LIBDVBCSA",
        "WITH_CURL",
        "WITH_ZLIB",
    }:
        return "libraries"

    return "general"


def validate_content(content: str) -> bytes:
    if not isinstance(content, str):
        raise ConfigEditorError("Expected configuration text.")

    try:
        data = content.encode("utf-8")
    except UnicodeError as exc:
        raise ConfigEditorError("Invalid encoding.") from exc

    if len(data) > MAX_CONFIG_BYTES:
        raise ConfigEditorError("Configuration exceeds size limit.")

    if "\x00" in content:
        raise ConfigEditorError("NUL byte in configuration.")

    return data


def editable_matches(content: str):
    """Recognize simple literal defines conservatively."""

    validate_content(content)

    matches = {}
    ambiguous = set()
    in_comment = False
    continued = False

    for number, line in enumerate(
        content.splitlines(keepends=True), 1
    ):
        was_continued = continued
        continued = line.rstrip("\r\n").endswith("\\")

        # Avoid editing multiline comments and continuations.
        if in_comment:
            if "*/" in line:
                in_comment = False
            continue

        if "/*" in line:
            if "*/" not in line.split("/*", 1)[1]:
                in_comment = True
            continue

        if was_continued or continued:
            continue

        match = OPTION.fullmatch(line)

        if match is None:
            continue

        name = match.group("name")

        if name in matches:
            ambiguous.add(name)
        else:
            matches[name] = (number, match)

    for name in ambiguous:
        matches.pop(name, None)

    return matches, sorted(ambiguous)


def inspect_configuration(content: str) -> dict:
    data = validate_content(content)
    matches, ambiguous = editable_matches(content)

    options = [
        ConfigOption(
            name=name,
            enabled=match.group("disabled") is None,
            category=category_for(name),
            line=number,
        )
        for name, (number, match) in matches.items()
    ]

    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "count": len(options),
        "enabled_count": sum(item.enabled for item in options),
        "ambiguous": ambiguous,
        "options": [asdict(item) for item in options],
    }


def preview_configuration(
    content: str,
    changes: dict[str, bool],
    *,
    expected_sha256: str,
) -> dict:
    """Return proposed text without touching the filesystem."""

    original = inspect_configuration(content)

    if expected_sha256 != original["sha256"]:
        raise ConfigEditorError("Configuration checksum changed.")

    if not isinstance(changes, dict) or len(changes) > 512:
        raise ConfigEditorError("Invalid configuration changes.")

    matches, _ = editable_matches(content)
    lines = content.splitlines(keepends=True)
    modified = []

    for name, enabled in changes.items():
        if not isinstance(name, str) or name not in matches:
            raise ConfigEditorError(
                f"Unknown or ambiguous option: {name}"
            )

        if type(enabled) is not bool:
            raise ConfigEditorError(
                f"Invalid option state: {name}"
            )

        number, match = matches[name]
        previous = match.group("disabled") is None

        if previous == enabled:
            continue

        lines[number - 1] = (
            match.group("indent")
            + ("" if enabled else "//")
            + match.group("define")
            + name
            + match.group("value")
            + match.group("tail")
            + (match.group("newline") or "")
        )

        modified.append({
            "name": name,
            "previous": previous,
            "enabled": enabled,
            "line": number,
        })

    candidate = "".join(lines)
    result = inspect_configuration(candidate)

    return {
        "successful": True,
        "mode": "preview",
        "workspace_modified": False,
        "original_sha256": original["sha256"],
        "candidate_sha256": result["sha256"],
        "changed_count": len(modified),
        "changes": modified,
        "configuration": result,
        "content": candidate,
    }
