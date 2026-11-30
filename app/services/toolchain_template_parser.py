"""Safe, read-only parser for bundled toolchain build templates.

This module never evaluates shell expressions or executes commands.
"""

import re
from pathlib import Path


_ASSIGNMENT = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$"
)

_DISABLED = re.compile(
    r"^#\s*([A-Za-z_][A-Za-z0-9_]*) is not set\s*$"
)


def parse_template_text(text: str) -> dict:
    """Parse literal assignments and disabled options without evaluation."""
    settings = {}
    disabled = {}
    comments = []
    unrecognized = []

    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()

        if not stripped:
            continue

        disabled_match = _DISABLED.fullmatch(stripped)

        if disabled_match:
            key = disabled_match.group(1)
            disabled[key] = {
                "value": "n",
                "line": number,
            }
            continue

        assignment_match = _ASSIGNMENT.fullmatch(line)

        if assignment_match:
            key, raw_value = assignment_match.groups()
            settings[key] = {
                "raw_value": raw_value,
                "line": number,
            }
            continue

        if stripped.startswith("#"):
            comments.append({
                "line": number,
                "text": line,
            })
            continue

        unrecognized.append({
            "line": number,
            "text": line,
        })

    return {
        "settings": settings,
        "disabled": disabled,
        "comments": comments,
        "unrecognized": unrecognized,
        "settings_count": len(settings),
        "disabled_count": len(disabled),
        "comment_count": len(comments),
        "unrecognized_count": len(unrecognized),
    }


def parse_template_file(path: Path) -> dict:
    """Read and parse one local template file."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("Ungültige Template-Datei.")

    return parse_template_text(
        path.read_text(encoding="utf-8")
    )
