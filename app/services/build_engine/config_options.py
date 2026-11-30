"""Read OSCam config.h options without executing source scripts."""

import re
from pathlib import Path


_ACTIVE_DEFINE = re.compile(
    r"^\s*#\s*define\s+([A-Z][A-Z0-9_]*)\s+1\s*$"
)


def parse_enabled_options(content: str) -> frozenset[str]:
    """Parse enabled OSCam options from already-read config.h text."""
    enabled = set()

    for line in content.splitlines():
        match = _ACTIVE_DEFINE.fullmatch(line)
        if match:
            enabled.add(match.group(1))

    return frozenset(enabled)


def read_enabled_options(source_path: Path) -> frozenset[str]:
    """Read enabled options without executing source scripts."""
    config_path = Path(source_path) / "config.h"

    with config_path.open("r", encoding="utf-8") as stream:
        return parse_enabled_options(stream.read())


def options_for_binary_name(
    enabled: frozenset[str],
) -> dict[str, bool]:
    """Map enabled OSCam config.h defines to S3 filename options."""
    return {
        "webif": "WEBIF" in enabled,
        "gxapi": "CARDREADER_GXAPI" in enabled,
        "dvbapi": (
            "HAVE_DVBAPI" in enabled
            and "CARDREADER_GXAPI" not in enabled
        ),
        "emu": "WITH_EMU" in enabled,
        "ipv6": "IPV6SUPPORT" in enabled,
        "icam": "MODULE_STREAMRELAY" in enabled,
        "neon": "WITH_ARM_NEON" in enabled,
        "signed": "WITH_SIGNING" in enabled,
    }
