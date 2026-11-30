import json
import os
import tempfile
import threading
from pathlib import Path

from app.core.config import DATA_DIR


SETTINGS_FILE = DATA_DIR / "settings.json"
DEFAULT_LANGUAGE = "en"

LANGUAGES = {
    "bg": "Български",
    "de": "Deutsch",
    "en": "English",
    "es": "Español",
    "fr": "Français",
    "it": "Italiano",
    "nl": "Nederlands",
    "pl": "Polski",
    "pt": "Português",
    "tr": "Türkçe",
}

_lock = threading.RLock()


def normalize_language(language: str | None) -> str | None:
    if not language:
        return None

    code = language.strip().replace("_", "-").split("-", 1)[0].lower()
    return code if code in LANGUAGES else None


def detect_browser_language(accept_language: str | None) -> str:
    if not accept_language:
        return DEFAULT_LANGUAGE

    candidates = []

    for entry in accept_language.split(","):
        parts = entry.strip().split(";")
        language = normalize_language(parts[0])

        if not language:
            continue

        quality = 1.0
        for parameter in parts[1:]:
            parameter = parameter.strip()
            if parameter.startswith("q="):
                try:
                    quality = float(parameter[2:])
                except ValueError:
                    quality = 0.0

        if quality > 0:
            candidates.append((quality, language))

    candidates.sort(key=lambda item: item[0], reverse=True)

    return candidates[0][1] if candidates else DEFAULT_LANGUAGE


def _read_settings() -> dict:
    if not SETTINGS_FILE.exists():
        return {}

    if SETTINGS_FILE.is_symlink() or not SETTINGS_FILE.is_file():
        raise RuntimeError("Language settings path is not a regular file.")

    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read language settings: {exc}") from exc

    if not isinstance(data, dict):
        raise RuntimeError("Language settings must contain a JSON object.")

    return data


def _write_settings(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if SETTINGS_FILE.is_symlink():
        raise RuntimeError("Refusing to overwrite a symlinked settings file.")

    fd, temporary_name = tempfile.mkstemp(
        prefix=".settings-",
        suffix=".tmp",
        dir=DATA_DIR,
    )
    temporary_path = Path(temporary_name)

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, SETTINGS_FILE)
    finally:
        temporary_path.unlink(missing_ok=True)


def get_language_settings(accept_language: str | None = None) -> dict:
    with _lock:
        settings = _read_settings()
        selected = normalize_language(settings.get("language"))

        if selected:
            active_language = selected
            source = "user"
        else:
            active_language = detect_browser_language(accept_language)
            source = "browser" if accept_language else "default"

        return {
            "language": active_language,
            "language_name": LANGUAGES[active_language],
            "source": source,
            "available_languages": [
                {"code": code, "name": name}
                for code, name in LANGUAGES.items()
            ],
            "fallback_language": DEFAULT_LANGUAGE,
        }


def set_language(language: str) -> dict:
    selected = normalize_language(language)

    if not selected:
        raise ValueError(
            f"Unsupported language. Available languages: {', '.join(LANGUAGES)}"
        )

    with _lock:
        settings = _read_settings()
        settings["language"] = selected
        _write_settings(settings)

    return get_language_settings()


def reset_language() -> dict:
    with _lock:
        settings = _read_settings()
        settings.pop("language", None)
        _write_settings(settings)

    return get_language_settings()
