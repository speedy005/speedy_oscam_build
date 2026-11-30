"""Safe Speedy005 WebIf branding transformation."""

from dataclasses import dataclass
import html
import re

from .settings import BuildInfoError


MARKER_START = "<!-- SPEEDY005_BUILD_START -->"
MARKER_END = "<!-- SPEEDY005_BUILD_END -->"

COMMIT_LINK = (
    '<LI CLASS="configmenu">'
    '<A HREF="##SCM_URL##/commit/##CS_GIT_COMMIT##" '
    'TARGET="_blank">Commit</A></LI>'
)

DEFAULT_COLOR = "#0048ff"
MAX_SOURCE_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class HtmlBrandingResult:
    content: bytes
    changed: bool
    previously_branded: bool
    enabled: bool


def _validate_text(value: str) -> None:
    if not isinstance(value, str) or len(value) > 256:
        raise BuildInfoError("Invalid HTML build text")

    if any(ord(char) < 32 or ord(char) == 127
           for char in value):
        raise BuildInfoError("Invalid control character")


def _validate_color(color: str) -> None:
    if not isinstance(color, str) or not re.fullmatch(
        r"#[0-9a-fA-F]{6}", color
    ):
        raise BuildInfoError("Invalid branding color")


def prepare_html_branding(
    source: bytes,
    *,
    build_text: str = "- by speedy005",
    color: str = DEFAULT_COLOR,
    enabled: bool = True,
) -> HtmlBrandingResult:

    _validate_text(build_text)
    _validate_color(color)

    if type(enabled) is not bool:
        raise BuildInfoError("Invalid enabled value")

    if (
        not isinstance(source, bytes)
        or not source
        or len(source) > MAX_SOURCE_BYTES
        or b"\x00" in source
    ):
        raise BuildInfoError("Invalid HTML source")

    try:
        text = source.decode("utf-8")
    except UnicodeError as exc:
        raise BuildInfoError("Invalid HTML encoding") from exc

    newline = "\r\n" if "\r\n" in text else "\n"

    remaining = text.replace("\r\n", "")

    if "\r" in remaining or (
        newline == "\r\n" and "\n" in remaining
    ):
        raise BuildInfoError("Mixed line endings")

    starts = text.count(MARKER_START)
    ends = text.count(MARKER_END)

    if starts != ends or starts > 1:
        raise BuildInfoError("Invalid branding markers")

    previously_branded = starts == 1

    if previously_branded:
        start = text.index(MARKER_START)
        end = text.index(MARKER_END)

        if end < start:
            raise BuildInfoError("Reversed branding markers")

        end += len(MARKER_END)

        if text[end:].startswith(newline):
            end += len(newline)

        # Remove the indentation belonging to the marker,
        # while preserving the original following line.
        line_start = text.rfind("\n", 0, start) + 1
        prefix = text[line_start:start]

        if prefix and not prefix.strip(" \t"):
            start = line_start

        text = text[:start] + text[end:]

    if enabled:
        if text.count(COMMIT_LINK) != 1:
            raise BuildInfoError(
                "Commit link not uniquely identified"
            )

        escaped = html.escape(build_text, quote=True)

        block = newline.join([
            MARKER_START,
            '<LI CLASS="configmenu"><B>- '
            f'<font style="color:{color};">build</font> '
            f'<font style="color:{color};">'
            f'{escaped}</font></B></LI>',
            MARKER_END,
        ])

        commit_start = text.index(COMMIT_LINK)
        line_start = text.rfind(
            "\n", 0, commit_start
        ) + 1

        indentation = text[line_start:commit_start]

        if indentation.strip(" \t"):
            indentation = ""

        if indentation:
            block = block.replace(
                newline,
                newline + indentation,
            )

        text = text.replace(
            COMMIT_LINK,
            block + newline + indentation + COMMIT_LINK,
            1,
        )

    try:
        result = text.encode("utf-8")
    except UnicodeError as exc:
        raise BuildInfoError("Invalid branding encoding") from exc

    return HtmlBrandingResult(
        content=result,
        changed=result != source,
        previously_branded=previously_branded,
        enabled=enabled,
    )
