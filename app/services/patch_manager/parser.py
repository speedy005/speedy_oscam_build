"""Structural parsing of S3-compatible patch documents."""

from __future__ import annotations

import re
from dataclasses import dataclass


class PatchFormatError(ValueError):
    """Malformed or unsupported patch structure."""


HUNK_HEADER = re.compile(
    r"^@@ -([0-9]+)(?:,([0-9]+))?"
    r" \+([0-9]+)(?:,([0-9]+))? @@(?: .*)?$"
)


@dataclass(frozen=True)
class PatchStructure:
    metadata_lines: tuple[str, ...]
    hunk_count: int
    normalized_data: bytes
    normalized_lines: tuple[int, ...]


def parse_patch_structure(data: bytes) -> PatchStructure:
    """Separate unified diff metadata from hunk content."""

    if not data:
        raise PatchFormatError("Empty patch document.")

    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise PatchFormatError(
            "Unsupported patch encoding."
        ) from exc

    if "\x00" in text:
        raise PatchFormatError(
            "NUL byte in patch document."
        )

    metadata = []
    old_remaining = 0
    new_remaining = 0
    hunk_count = 0
    in_hunk = False
    previous_content = False

    lines = text.split("\n")
    normalized_lines = []

    for index, raw in enumerate(lines):
        line = raw
        if line.endswith("\r"):
            line = line[:-1]

        if line == r"\ No newline at end of file":
            if not previous_content:
                raise PatchFormatError(
                    "Unexpected newline marker."
                )
            previous_content = False
            continue

        previous_content = False

        if in_hunk:
            # Legacy S3 patches may omit the space
            # prefix on empty context lines.
            if (
                line == ""
                and index < len(lines) - 1
                and old_remaining > 0
                and new_remaining > 0
            ):
                lines[index] = " " + raw
                line = " "
                normalized_lines.append(index + 1)

            prefix = line[:1]

            if prefix == " ":
                old_remaining -= 1
                new_remaining -= 1
            elif prefix == "-":
                old_remaining -= 1
            elif prefix == "+":
                new_remaining -= 1
            else:
                raise PatchFormatError(
                    "Invalid hunk content."
                )

            if old_remaining < 0 or new_remaining < 0:
                raise PatchFormatError(
                    "Hunk line count exceeded."
                )

            previous_content = True

            if old_remaining == 0 and new_remaining == 0:
                in_hunk = False

            continue

        if line.startswith("@@"):
            match = HUNK_HEADER.fullmatch(line)

            if match is None:
                raise PatchFormatError(
                    "Invalid hunk header."
                )

            try:
                old_remaining = int(match.group(2) or "1")
                new_remaining = int(match.group(4) or "1")
            except ValueError as exc:
                raise PatchFormatError(
                    "Invalid hunk line count."
                ) from exc

            hunk_count += 1
            in_hunk = bool(
                old_remaining or new_remaining
            )
            continue

        metadata.append(line)

    if in_hunk:
        raise PatchFormatError("Incomplete patch hunk.")

    return PatchStructure(
        metadata_lines=tuple(metadata),
        hunk_count=hunk_count,
        normalized_data="\n".join(lines).encode("utf-8"),
        normalized_lines=tuple(normalized_lines),
    )
