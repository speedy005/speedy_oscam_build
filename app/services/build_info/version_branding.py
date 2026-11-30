"""Reversible OSCam version and build date branding."""

from dataclasses import dataclass
import re

from .settings import BuildInfoError
from .metadata import validate_text
from .c_generator import escape_c_string


MAX_SOURCE_BYTES = 16 * 1024 * 1024

VERSION_ANCHOR = re.compile(
    rb'(?m)^([ \t]*)fprintf\([ \t]*fp,[ \t]*'
    rb'"Version:[ \t]*%s@%s\\n",[ \t]*'
    rb'CS_VERSION,[ \t]*CS_GIT_COMMIT'
    rb'[ \t]*\);[ \t]*\r?$'
)

DATE_ANCHOR = re.compile(
    rb'(?m)^([ \t]*)fprintf\([ \t]*fp,[ \t]*'
    rb'"Build Date:[ \t]*%s\\n",[ \t]*'
    rb'CS_BUILD_DATE[ \t]*\);[ \t]*\r?$'
)


@dataclass(frozen=True)
class VersionBrandingResult:
    content: bytes
    changed: bool


def prepare_version_branding(
    source: bytes,
    *,
    camname: str = "OSCam-Emu-Icam",
    date_prefix: str = "am ",
    include_commit: bool = True,
) -> VersionBrandingResult:

    validate_text(camname, "CAM name", 256)
    validate_text(date_prefix, "date prefix", 64)

    if not camname.strip():
        raise BuildInfoError("Empty CAM name")

    if type(include_commit) is not bool:
        raise BuildInfoError("Invalid commit option")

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

    versions = list(VERSION_ANCHOR.finditer(source))
    dates = list(DATE_ANCHOR.finditer(source))

    if len(versions) != 1:
        raise BuildInfoError(
            "Original version anchor not unique"
        )

    if len(dates) != 1:
        raise BuildInfoError(
            "Original build date anchor not unique"
        )

    version = versions[0]
    date = dates[0]

    if date.end() >= version.start():
        raise BuildInfoError("Unexpected anchor order")

    between = source[date.end():version.start()]

    if between.strip():
        raise BuildInfoError("Unexpected version layout")

    name = escape_c_string(camname).encode("ascii")
    prefix = escape_c_string(date_prefix).encode("ascii")

    date_line = (
        date.group(1)
        + b'fprintf(fp, "Build Date:     %s%s\\n", "'
        + prefix
        + b'", CS_BUILD_DATE);'
    )

    if include_commit:
        version_line = (
            version.group(1)
            + b'fprintf(fp, "Version:        %s %s@%s\\n", "'
            + name
            + b'", CS_VERSION, CS_GIT_COMMIT);'
        )
    else:
        version_line = (
            version.group(1)
            + b'fprintf(fp, "Version:        %s %s\\n", "'
            + name
            + b'", CS_VERSION);'
        )

    if newline == b"\r\n":
        date_line += b"\r"
        version_line += b"\r"

    content = (
        source[:date.start()]
        + date_line
        + between
        + version_line
        + source[version.end():]
    )

    return VersionBrandingResult(
        content=content,
        changed=content != source,
    )
