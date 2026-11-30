"""Persistent default OSCam source selection."""

from app.services import language_manager
from app.services.source_manager.catalog import get_source_options


DEFAULT_SOURCE_KEY = "default"
DEFAULT_REVISION = "HEAD"


def get_source_settings() -> dict:
    """Read the saved source preference without triggering Git operations."""
    with language_manager._lock:
        settings = language_manager._read_settings()

    source_key = settings.get("default_source_key", DEFAULT_SOURCE_KEY)
    revision = settings.get("default_source_revision", DEFAULT_REVISION)

    return {
        "source_key": source_key,
        "revision": revision,
    }


def set_source_settings(source_key: str, revision: str = "HEAD") -> dict:
    """Save the preferred source and revision without checking it out."""
    if not isinstance(source_key, str):
        raise ValueError("Source key must be a string.")

    available_keys = {
        option["key"] for option in get_source_options()
    }

    if source_key not in available_keys:
        raise ValueError("Unknown source key.")

    if not isinstance(revision, str):
        raise ValueError("Revision must be a string.")

    revision = revision.strip()

    if not revision or len(revision) > 255:
        raise ValueError("Revision must contain 1 to 255 characters.")

    if any(ord(character) < 32 or ord(character) == 127
           for character in revision):
        raise ValueError("Revision contains control characters.")

    with language_manager._lock:
        settings = language_manager._read_settings()
        settings["default_source_key"] = source_key
        settings["default_source_revision"] = revision
        language_manager._write_settings(settings)

    return get_source_settings()
