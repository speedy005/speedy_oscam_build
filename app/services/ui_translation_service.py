import json
from pathlib import Path

from app.services.language_manager import LANGUAGES, DEFAULT_LANGUAGE, normalize_language

LOCALE_DIR = Path(__file__).resolve().parents[1] / "locales" / "ui"


def _read_locale(language: str) -> dict:
    path = LOCALE_DIR / f"{language}.json"

    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"UI translation file is unavailable: {language}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read UI translations for {language}: {exc}") from exc

    if not isinstance(data, dict):
        raise RuntimeError(f"Invalid translation document: {language}")

    if data.get("language") != language:
        raise RuntimeError(f"Language identifier mismatch: {language}")

    translations = data.get("translations")
    if not isinstance(translations, dict):
        raise RuntimeError(f"Invalid translations object: {language}")

    if any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in translations.items()
    ):
        raise RuntimeError(f"Translation keys and values must be strings: {language}")

    return data


def get_ui_translations(language: str) -> dict:
    selected = normalize_language(language)
    if selected is None:
        raise ValueError("Unsupported language.")

    english = _read_locale(DEFAULT_LANGUAGE)
    selected_data = english if selected == DEFAULT_LANGUAGE else _read_locale(selected)

    english_strings = english["translations"]
    selected_strings = selected_data["translations"]

    merged = dict(english_strings)
    merged.update(selected_strings)

    fallback_count = sum(
        1 for key in english_strings
        if key not in selected_strings
    )

    return {
        "language": selected,
        "language_name": LANGUAGES[selected],
        "fallback_language": DEFAULT_LANGUAGE,
        "fallback_count": fallback_count,
        "translation_count": len(selected_strings),
        "total_keys": len(merged),
        "translations": merged,
    }
