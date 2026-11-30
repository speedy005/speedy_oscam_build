"""Declarative S3 patch download configuration."""

from dataclasses import dataclass
import re
from urllib.parse import urlsplit


MAX_PATCH_COUNT = 100
MAX_CONFIG_BYTES = 64 * 1024

ASSIGNMENT = re.compile(
    r"(PATCHCOUNT|PATCH(?:NAME|URL)(?:[1-9][0-9]*)?)"
    r"\s*=\s*(.*)"
)

SAFE_NAME = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]{0,249}\.patch"
)


class PatchConfigError(ValueError):
    """Invalid or unsupported S3 patch configuration."""


@dataclass(frozen=True)
class PatchDownloadEntry:
    name: str
    url: str
    index: int

    @property
    def placeholder(self) -> bool:
        return self.name == "no.patch"


def _parse_value(raw: str) -> str:
    """Read a literal value without shell evaluation."""

    raw = raw.strip()

    if not raw:
        return ""

    if raw[0] in ("'", '"'):
        quote = raw[0]
        end = raw.find(quote, 1)

        if end < 0:
            raise PatchConfigError(
                "Unclosed quoted value."
            )

        value = raw[1:end]
        tail = raw[end + 1:].strip()

        if tail and not tail.startswith("#"):
            raise PatchConfigError(
                "Unexpected content after value."
            )
    else:
        value = re.split(
            r"\s+#", raw, maxsplit=1
        )[0].strip()

    if (
        any(char.isspace() for char in value)
        or any(ord(char) < 32 for char in value)
        or any(char in value for char in (
            "$", "`", "\\", "'", '"',
            ";", "|", "<", ">", "(", ")",
        ))
    ):
        raise PatchConfigError(
            "Unsupported configuration value."
        )

    return value


def _validate_name(name: str) -> None:
    if (
        SAFE_NAME.fullmatch(name) is None
        or ".." in name
    ):
        raise PatchConfigError(
            "Invalid patch filename."
        )

    reserved = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }

    if name.split(".")[0].upper() in reserved:
        raise PatchConfigError(
            "Reserved patch filename."
        )


def _validate_url(url: str) -> None:
    try:
        parts = urlsplit(url)
        port = parts.port

        if (
            parts.scheme not in ("https", "http")
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.fragment
            or port == 0
        ):
            raise PatchConfigError(
                "Invalid patch download URL."
            )

    except ValueError as exc:
        raise PatchConfigError(
            "Invalid patch download URL."
        ) from exc


def parse_download_config(
    text: str,
) -> tuple[PatchDownloadEntry, ...]:
    """Parse S3 patch.url without executing shell code."""

    if len(text.encode("utf-8")) > MAX_CONFIG_BYTES:
        raise PatchConfigError(
            "Configuration exceeds size limit."
        )

    if "\x00" in text:
        raise PatchConfigError(
            "NUL byte in configuration."
        )

    values = {}

    for number, line in enumerate(
        text.splitlines(), 1
    ):
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        match = ASSIGNMENT.fullmatch(line)

        if match is None:
            raise PatchConfigError(
                f"Unsupported assignment at line {number}."
            )

        key, raw = match.groups()

        if key in values:
            raise PatchConfigError(
                f"Duplicate assignment: {key}"
            )

        values[key] = _parse_value(raw)

    count_text = values.get("PATCHCOUNT", "")

    if count_text:
        if re.fullmatch(
            r"[0-9]{1,3}", count_text
        ) is None:
            raise PatchConfigError(
                "Invalid PATCHCOUNT."
            )

        count = int(count_text)

        if count > MAX_PATCH_COUNT:
            raise PatchConfigError(
                "PATCHCOUNT exceeds limit."
            )
    else:
        count = 0

    allowed = {
        "PATCHCOUNT", "PATCHNAME", "PATCHURL",
    }

    for index in range(1, count + 1):
        allowed.add(f"PATCHNAME{index}")
        allowed.add(f"PATCHURL{index}")

    if set(values) - allowed:
        raise PatchConfigError(
            "Numbered patch outside PATCHCOUNT."
        )

    entries = []
    names = set()

    for index in range(count + 1):
        suffix = str(index) if index else ""

        name = values.get(
            f"PATCHNAME{suffix}", ""
        )

        url = values.get(
            f"PATCHURL{suffix}", ""
        )

        if not name and not url:
            continue

        if not name or not url:
            raise PatchConfigError(
                f"Incomplete patch entry: {index}"
            )

        _validate_name(name)
        _validate_url(url)

        if name.casefold() in names:
            raise PatchConfigError(
                "Duplicate patch filename."
            )

        names.add(name.casefold())

        entries.append(
            PatchDownloadEntry(
                name=name,
                url=url,
                index=index,
            )
        )

    return tuple(entries)
