import pytest

from app.services import language_manager as lm


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(lm, "DATA_DIR", tmp_path)
    monkeypatch.setattr(lm, "SETTINGS_FILE", tmp_path / "settings.json")


def test_all_ten_languages_are_available():
    assert set(lm.LANGUAGES) == {
        "bg", "de", "en", "es", "fr",
        "it", "nl", "pl", "pt", "tr",
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("de", "de"),
        ("de-DE", "de"),
        ("pt_BR", "pt"),
        ("EN-us", "en"),
        ("unknown", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_language(value, expected):
    assert lm.normalize_language(value) == expected


def test_browser_language_detection():
    assert lm.detect_browser_language("de-DE,de;q=0.9,en;q=0.8") == "de"
    assert lm.detect_browser_language("fr;q=0.5,nl;q=0.9") == "nl"
    assert lm.detect_browser_language("xx-YY,en-US;q=0.8") == "en"
    assert lm.detect_browser_language(None) == "en"


def test_default_language_without_user_setting(isolated_settings):
    result = lm.get_language_settings()
    assert result["language"] == "en"
    assert result["source"] == "default"


def test_browser_language_is_used_without_override(isolated_settings):
    result = lm.get_language_settings("de-DE,de;q=0.9,en;q=0.8")
    assert result["language"] == "de"
    assert result["source"] == "browser"


def test_manual_language_overrides_browser(isolated_settings):
    lm.set_language("fr")
    result = lm.get_language_settings("de-DE,de;q=0.9")
    assert result["language"] == "fr"
    assert result["source"] == "user"


def test_language_setting_is_persisted(isolated_settings):
    lm.set_language("nl")
    assert lm.SETTINGS_FILE.is_file()
    assert lm.get_language_settings()["language"] == "nl"


def test_reset_restores_browser_detection(isolated_settings):
    lm.set_language("it")
    result = lm.reset_language()
    assert result["language"] == "en"
    assert result["source"] == "default"


def test_unsupported_language_is_rejected(isolated_settings):
    with pytest.raises(ValueError):
        lm.set_language("xx")


def test_settings_file_must_be_json_object(isolated_settings):
    lm.SETTINGS_FILE.write_text("[]", encoding="utf-8")
    with pytest.raises(RuntimeError):
        lm.get_language_settings()


def test_symlinked_settings_file_is_rejected(isolated_settings, tmp_path):
    target = tmp_path / "outside.json"
    target.write_text('{"language": "de"}', encoding="utf-8")
    lm.SETTINGS_FILE.symlink_to(target)

    with pytest.raises(RuntimeError):
        lm.get_language_settings()
