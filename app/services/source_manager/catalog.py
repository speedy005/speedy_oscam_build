from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlparse

from app.core.config import SOURCE_CONFIG_DIR


SOURCE_CATALOG_FILE = (
    Path(__file__).resolve().parents[2]
    / "resources"
    / "source_catalog.json"
)

SOURCE_OVERRIDE_FILE = SOURCE_CONFIG_DIR / "oscamsource.url"

_ASSIGNMENT = re.compile(
    r"""^\s*(trunkurl(?:[A-Za-z0-9_]+)?)\s*=\s*(['"])(.*?)\2\s*;?\s*(?:#.*)?$"""
)


def _valid_git_url(value: str) -> bool:
    if not value or any(char in value for char in "\r\n\0"):
        return False

    try:
        parsed = urlparse(value)
    except ValueError:
        return False

    return (
        parsed.scheme in {"https", "http", "ssh", "git"}
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
        and not parsed.fragment
    )


def _read_defaults() -> list[dict]:
    try:
        data = json.loads(
            SOURCE_CATALOG_FILE.read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Quellkatalog kann nicht gelesen werden: {exc}"
        ) from exc

    if not isinstance(data, list):
        raise ValueError("Der Quellkatalog muss eine Liste enthalten.")

    results = []

    for item in data:
        if not isinstance(item, dict):
            raise ValueError("Ungültiger Eintrag im Quellkatalog.")

        key = item.get("key")
        name = item.get("name")
        url = item.get("url")
        origin = item.get("origin")

        if not all(isinstance(value, str) and value for value in (
            key, name, url, origin
        )):
            raise ValueError("Unvollständiger Eintrag im Quellkatalog.")

        if not _valid_git_url(url):
            raise ValueError(f"Ungültige Repository-URL für {name}.")

        results.append({
            "key": key,
            "name": name,
            "url": url,
            "origin": origin,
        })

    return results


def _read_overrides() -> list[dict]:
    if not SOURCE_OVERRIDE_FILE.is_file():
        return []

    try:
        lines = SOURCE_OVERRIDE_FILE.read_text(
            encoding="utf-8"
        ).splitlines()
    except (OSError, UnicodeError):
        return []

    results = []

    for line_number, line in enumerate(lines, start=1):
        match = _ASSIGNMENT.fullmatch(line)
        if not match:
            continue

        variable, _, url = match.groups()

        if not _valid_git_url(url):
            continue

        key = variable.removeprefix("trunkurl") or "default"

        results.append({
            "key": key,
            "name": (
                "Standardquelle"
                if key == "default"
                else f"Quelle {key}"
            ),
            "url": url,
            "origin": "catalog_custom",
            "line": line_number,
        })

    return results


def get_source_options() -> list[dict]:
    """Return bundled OSCam sources with optional user overrides."""
    options = {
        item["key"]: item
        for item in _read_defaults()
    }

    for item in _read_overrides():
        options[item["key"]] = item

    return sorted(
        options.values(),
        key=lambda item: (
            item["key"] != "default",
            item["key"].lower(),
        ),
    )
