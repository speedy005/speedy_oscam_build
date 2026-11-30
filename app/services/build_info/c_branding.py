"""Non-destructive OSCam build information integration."""

from dataclasses import dataclass
import re

from .settings import BuildInfoError
from .metadata import BuildMetadata

from .c_generator import (
    MARKER_START,
    MARKER_END,
    generate_information_block,
)


MAX_SOURCE_BYTES = 16 * 1024 * 1024

COMPILER_ANCHOR = re.compile(
    rb'(?m)^([ \t]*)fprintf\([ \t]*fp,[ \t]*'
    rb'"Compiler:[ \t]*%s\\n",[ \t]*'
    rb'CS_TARGET[ \t]*\);[ \t]*\r?$'
)


@dataclass(frozen=True)
class CBrandingResult:
    content: bytes
    changed: bool
    previously_branded: bool
    enabled: bool


def prepare_c_branding(
    source: bytes,
    metadata: BuildMetadata,
    *,
    enabled: bool = True,
) -> CBrandingResult:

    if not isinstance(metadata, BuildMetadata):
        raise BuildInfoError("Invalid build metadata")

    if type(enabled) is not bool:
        raise BuildInfoError("Invalid enabled value")

    if (
        not isinstance(source, bytes)
        or not source
        or len(source) > MAX_SOURCE_BYTES
        or b"\x00" in source
    ):
        raise BuildInfoError("Invalid C source")

    newline = b"\r\n" if b"\r\n" in source else b"\n"

    remaining = source.replace(b"\r\n", b"")

    if b"\r" in remaining or (
        newline == b"\r\n" and b"\n" in remaining
    ):
        raise BuildInfoError("Mixed line endings")

    start_marker = MARKER_START.encode("ascii")
    end_marker = MARKER_END.encode("ascii")

    starts = source.count(start_marker)
    ends = source.count(end_marker)

    if starts != ends or starts > 1:
        raise BuildInfoError("Invalid C branding markers")

    previously_branded = starts == 1
    content = source

    if previously_branded:
        pattern = re.compile(
            rb"(?ms)^[ \t]*"
            + re.escape(start_marker)
            + rb"[ \t]*\r?\n.*?^[ \t]*"
            + re.escape(end_marker)
            + rb"[ \t]*\r?\n"
        )

        matches = list(pattern.finditer(content))

        if len(matches) != 1:
            raise BuildInfoError(
                "Invalid marked information block"
            )

        match = matches[0]

        content = (
            content[:match.start()]
            + content[match.end():]
        )

    if enabled:
        matches = list(
            COMPILER_ANCHOR.finditer(content)
        )

        if len(matches) != 1:
            raise BuildInfoError(
                "Compiler anchor not uniquely identified"
            )

        match = matches[0]

        block = generate_information_block(
            metadata,
            indent=match.group(1).decode("ascii"),
            newline=newline.decode("ascii"),
        )

        content = (
            content[:match.start()]
            + block
            + content[match.start():]
        )

    return CBrandingResult(
        content=content,
        changed=content != source,
        previously_branded=previously_branded,
        enabled=enabled,
    )
