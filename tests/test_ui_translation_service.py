import json

import pytest

from app.services import ui_translation_service as service


@pytest.fixture
def locale_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "LOCALE_DIR", tmp_path)

    documents = {
        "en": {
            "language": "en",
            "translations": {
                "app.name": "Speedy OSCam Build",
                "common.save": "Save",
                "common.cancel": "Cancel",
            },
        },
        "de": {
            "language": "de",
            "translations": {
                "app.name": "Speedy OSCam Build",
                "common.save": "Speichern",
            },
        },
        "fr": {
            "language": "fr",
            "translations": {},
        },
    }

    for language, document in documents.items():
        (tmp_path / f"{language}.json").write_text(
            json.dumps(document), encoding="utf-8"
        )

    return tmp_path


def test_english_translations_have_no_fallback(locale_dir):
    result = service.get_ui_translations("en")
    assert result["fallback_count"] == 0
    assert result["translations"]["common.save"] == "Save"


def test_missing_german_key_uses_english_fallback(locale_dir):
    result = service.get_ui_translations("de")
    assert result["translations"]["common.save"] == "Speichern"
    assert result["translations"]["common.cancel"] == "Cancel"
    assert result["fallback_count"] == 1


def test_empty_locale_uses_english_fallback(locale_dir):
    result = service.get_ui_translations("fr")
    assert result["fallback_count"] == 3
    assert result["translations"]["common.cancel"] == "Cancel"


def test_regional_language_code_is_normalized(locale_dir):
    result = service.get_ui_translations("de-DE")
    assert result["language"] == "de"


def test_unsupported_language_is_rejected(locale_dir):
    with pytest.raises(ValueError):
        service.get_ui_translations("xx")


def test_invalid_translation_value_is_rejected(locale_dir):
    path = locale_dir / "de.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["translations"]["common.save"] = 42
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(RuntimeError):
        service.get_ui_translations("de")


def test_symlinked_locale_is_rejected(locale_dir, tmp_path):
    target = tmp_path / "outside.json"
    target.write_text(
        json.dumps({"language": "de", "translations": {}}),
        encoding="utf-8",
    )
    (locale_dir / "de.json").unlink()
    (locale_dir / "de.json").symlink_to(target)

    with pytest.raises(RuntimeError):
        service.get_ui_translations("de")
