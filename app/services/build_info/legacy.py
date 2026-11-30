"""Conservative migration of known Speedy005 metadata."""

from dataclasses import dataclass
import re

from .settings import BuildInfoError
from .version_branding import (
    VERSION_ANCHOR,
    DATE_ANCHOR,
)
from .c_branding import COMPILER_ANCHOR


LEGACY_CURRENT = re.compile(
    rb'[ \t]*fprintf\(fp, "Build Date: +am%s\\n", CS_BUILD_DATE\);\n'
    rb'[ \t]*fprintf\(fp, "Version: +OSCam-Emu-Icam %s\\n",\n'
    rb'[ \t]*CS_VERSION\);\n'
)

LEGACY_OLD = re.compile(
    rb'[ \t]*fprintf\(fp, "Build Date: +%s\\n", CS_BUILD_DATE\);\n'
    rb'[ \t]*fprintf\(fp, "Version: +Oscam-emu-icam-%s-build by speedy@%s\\n",\n'
    rb'[ \t]*CS_VERSION, CS_GIT_COMMIT\);\n'
)

LEGACY_LABELS = (
    "S3 mit",
    "compiler_option",
    "compress",
    "Toolchain",
    "Bibliothek",
    "Patch",
    "Neon",
)

LEGACY_ROW = re.compile(
    rb'[ \t]*fprintf\(fp, "([^"\\%]+)\\n"\);'
)


@dataclass(frozen=True)
class LegacyMigrationResult:
    content: bytes
    original_block: bytes
    variant: str
    imported_rows: tuple[tuple[str, str], ...]
    changed: bool


def migrate_legacy_branding(
    source: bytes,
) -> LegacyMigrationResult:

    if (
        not isinstance(source, bytes)
        or not source
        or len(source) > 16 * 1024 * 1024
        or b"\x00" in source
    ):
        raise BuildInfoError("Invalid C source")

    crlf = b"\r\n" in source
    remaining = source.replace(b"\r\n", b"")

    if b"\r" in remaining or (
        crlf and b"\n" in remaining
    ):
        raise BuildInfoError("Mixed line endings")

    text = source.replace(b"\r\n", b"\n")

    compilers = list(COMPILER_ANCHOR.finditer(text))

    if len(compilers) != 1:
        raise BuildInfoError("Compiler anchor not unique")

    compiler = compilers[0]

    if (
        len(list(VERSION_ANCHOR.finditer(text))) == 1
        and len(list(DATE_ANCHOR.finditer(text))) == 1
    ):
        return LegacyMigrationResult(
            source, b"", "original", (), False
        )

    candidates = []

    for variant, pattern in (
        ("speedy005-current", LEGACY_CURRENT),
        ("speedy005-old", LEGACY_OLD),
    ):
        for match in pattern.finditer(text):
            candidates.append((variant, match))

    if len(candidates) != 1:
        raise BuildInfoError(
            "Unknown or ambiguous legacy branding"
        )

    variant, match = candidates[0]

    if match.end() > compiler.start():
        raise BuildInfoError("Invalid legacy layout")

    tail = text[match.end():compiler.start()]
    rows = []

    if variant == "speedy005-old":
        if tail.strip():
            raise BuildInfoError("Unexpected legacy code")

    else:
        for line in tail.splitlines():
            if not line.strip():
                continue

            row = LEGACY_ROW.fullmatch(line)

            if row is None:
                raise BuildInfoError(
                    "Unknown legacy statement"
                )

            value = row.group(1).decode("utf-8")

            for label in LEGACY_LABELS:
                if value.startswith(label + " "):
                    rows.append((
                        label,
                        value[len(label):].strip(),
                    ))
                    break
            else:
                raise BuildInfoError(
                    "Unknown legacy information"
                )

        expected = (
            ["S3 mit", "compiler_option",
             "compress", "Toolchain"]
            + ["Bibliothek"] * 7
            + ["Patch"] * 3
            + ["Neon"]
        )

        if [label for label, _ in rows] != expected:
            raise BuildInfoError(
                "Unexpected legacy information layout"
            )

    indent = compiler.group(1)

    replacement = (
        indent
        + b'fprintf(fp, "Build Date:     %s\\n", CS_BUILD_DATE);\n'
        + indent
        + b'fprintf(fp, "Version:        %s@%s\\n", CS_VERSION, CS_GIT_COMMIT);\n'
    )

    original_block = text[
        match.start():compiler.start()
    ]

    result = (
        text[:match.start()]
        + replacement
        + text[compiler.start():]
    )

    if crlf:
        result = result.replace(b"\n", b"\r\n")
        original_block = original_block.replace(
            b"\n", b"\r\n"
        )

    return LegacyMigrationResult(
        content=result,
        original_block=original_block,
        variant=variant,
        imported_rows=tuple(rows),
        changed=True,
    )
