"""Speedy Nitro patch information with legacy compatibility."""

from dataclasses import dataclass
import re

from .marker import PatchMarker
from .transaction import PatchTransactionError


class PatchWebIfError(PatchTransactionError):
    """Unsupported or conflicting OSCam source."""


@dataclass(frozen=True)
class WebIfPatchResult:
    config_data: bytes
    oscam_data: bytes
    changed: bool


CONFIG_ANCHOR = re.compile(
    rb"^[ \t]*#[ \t]*endif[ \t]*"
    rb"//[ \t]*OSCAM_CONFIG_H_[ \t]*\r?$",
    re.MULTILINE,
)

WEBIF_ANCHOR = re.compile(
    rb"^[ \t]*#[ \t]*ifdef[ \t]+WEBIF[ \t]*\r?\n"
    rb"([ \t]*)fprintf[ \t]*"
    rb'\(fp,[ \t]*"WebifPort:[ \t]*'
    rb'%d\\n",[ \t]*cfg\.http_port'
    rb"\);[ \t]*\r?\n"
    rb"[ \t]*#[ \t]*endif[ \t]*\r?$",
    re.MULTILINE,
)


def _newline(data: bytes) -> bytes:
    if b"\r\n" in data:
        if b"\n" in data.replace(b"\r\n", b""):
            raise PatchWebIfError(
                "Mixed source line endings."
            )
        return b"\r\n"

    return b"\n"


def prepare_webif_patch(
    config_data: bytes,
    oscam_data: bytes,
    marker: PatchMarker,
) -> WebIfPatchResult:

    if not isinstance(marker, PatchMarker):
        raise PatchWebIfError(
            "Invalid patch marker."
        )

    for data in (config_data, oscam_data):
        if (
            not isinstance(data, bytes)
            or not data
            or b"\x00" in data
            or len(data) > 16 * 1024 * 1024
        ):
            raise PatchWebIfError(
                "Invalid OSCam source data."
            )

    config_nl = _newline(config_data)
    oscam_nl = _newline(oscam_data)

    config_matches = list(
        CONFIG_ANCHOR.finditer(config_data)
    )

    oscam_matches = list(
        WEBIF_ANCHOR.finditer(oscam_data)
    )

    if len(config_matches) != 1:
        raise PatchWebIfError(
            "Expected exactly one config.h anchor."
        )

    if len(oscam_matches) != 1:
        raise PatchWebIfError(
            "Expected exactly one WebifPort anchor."
        )

    config_match = config_matches[0]
    oscam_match = oscam_matches[0]

    marker_text = rb"yes\n\t\t" + marker.nitro_text().encode("ascii")

    indent = oscam_match.group(1)

    def marker_parts(symbol):
        definition = (
            b'#define ' + symbol + b' "'
            + marker_text
            + b'"'
            + config_nl
        )

        block = oscam_nl.join((
            b"#ifdef " + symbol,
            indent
            + rb'fprintf(fp, "Patched:\t%s\n", '
            + symbol
            + b");",
            b"#endif",
        ))

        return definition, block

    config_position = config_match.start()
    oscam_position = oscam_match.end()

    if oscam_data[oscam_position:oscam_position+1] == b"\r":
        oscam_position += 1

    if oscam_data[oscam_position:oscam_position+1] == b"\n":
        oscam_position += 1
    else:
        raise PatchWebIfError(
            "Missing WebifPort line ending."
        )

    symbols = (b"NITROPATCHED", b"S3PATCHED")

    present = tuple(
        symbol
        for symbol in symbols
        if symbol in config_data or symbol in oscam_data
    )

    if len(present) > 1:
        raise PatchWebIfError(
            "Conflicting mixed Nitro and legacy patch markers."
        )

    if present:
        symbol = present[0]
        definition, block = marker_parts(symbol)

        if (
            config_data[:config_position].endswith(definition)
            and oscam_data[oscam_position:].startswith(
                block + oscam_nl
            )
            and config_data.count(symbol) == 1
            and oscam_data.count(symbol) == 2
        ):
            return WebIfPatchResult(
                config_data=config_data,
                oscam_data=oscam_data,
                changed=False,
            )

        raise PatchWebIfError(
            "Conflicting "
            + symbol.decode("ascii")
            + " information."
        )

    definition, block = marker_parts(b"NITROPATCHED")

    return WebIfPatchResult(
        config_data=(
            config_data[:config_position]
            + definition
            + config_data[config_position:]
        ),
        oscam_data=(
            oscam_data[:oscam_position]
            + block
            + oscam_nl
            + oscam_data[oscam_position:]
        ),
        changed=True,
    )
