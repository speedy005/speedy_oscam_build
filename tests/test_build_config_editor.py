"""Offline tests for the standalone configuration editor."""

import pytest

from app.services.build_engine.config_editor import (
    ConfigEditorError,
    inspect_configuration,
    preview_configuration,
    category_for,
    MAX_CONFIG_BYTES,
)


SAMPLE = (
    "#ifndef CONFIG_H\n"
    "#define CONFIG_H\n"
    "#define WEBIF 1\n"
    "//#define WITH_EMU 1\n"
    "#define HAVE_DVBAPI 1\n"
    "// #define MODULE_STREAMRELAY 1\n"
    "#define VERSION 12345\n"
    "#endif\n"
)


def preview(text, changes):
    return preview_configuration(
        text,
        changes,
        expected_sha256=inspect_configuration(text)["sha256"],
    )


def test_discover_options():
    result = inspect_configuration(SAMPLE)
    assert result["count"] == 4


def test_enabled_count():
    assert inspect_configuration(SAMPLE)["enabled_count"] == 2


def test_disabled_options():
    result = inspect_configuration(SAMPLE)
    states = {
        item["name"]: item["enabled"]
        for item in result["options"]
    }
    assert states["WITH_EMU"] is False
    assert states["MODULE_STREAMRELAY"] is False


def test_enable_emu():
    result = preview(SAMPLE, {"WITH_EMU": True})
    assert "\n#define WITH_EMU 1\n" in result["content"]


def test_disable_webif():
    result = preview(SAMPLE, {"WEBIF": False})
    assert "\n//#define WEBIF 1\n" in result["content"]


def test_preview_only():
    result = preview(SAMPLE, {"WITH_EMU": True})
    assert result["workspace_modified"] is False
    assert result["mode"] == "preview"


def test_preserve_unrelated_lines():
    result = preview(SAMPLE, {"WITH_EMU": True})
    assert result["content"] == SAMPLE.replace(
        "//#define WITH_EMU 1",
        "#define WITH_EMU 1",
    )


def test_multiple_changes():
    result = preview(SAMPLE, {
        "WITH_EMU": True,
        "WEBIF": False,
    })
    assert result["changed_count"] == 2


def test_no_changes():
    result = preview(SAMPLE, {})
    assert result["content"] == SAMPLE
    assert result["changed_count"] == 0


def test_idempotent():
    result = preview(SAMPLE, {"WEBIF": True})
    assert result["content"] == SAMPLE


def test_checksum_changes():
    result = preview(SAMPLE, {"WITH_EMU": True})
    assert result["original_sha256"] != result["candidate_sha256"]


def test_stale_checksum():
    with pytest.raises(ConfigEditorError):
        preview_configuration(
            SAMPLE,
            {"WEBIF": False},
            expected_sha256="0" * 64,
        )


@pytest.mark.parametrize("name", [
    "UNKNOWN_OPTION",
    "CONFIG_H",
    "VERSION",
    "../config.h",
    "WEBIF\n#define OTHER",
])
def test_unknown_options_rejected(name):
    with pytest.raises(ConfigEditorError):
        preview(SAMPLE, {name: True})


@pytest.mark.parametrize("value", [
    1,
    0,
    "true",
    None,
    [],
])
def test_strict_boolean(value):
    with pytest.raises(ConfigEditorError):
        preview(SAMPLE, {"WEBIF": value})


def test_duplicate_option():
    text = "#define WEBIF 1\n//#define WEBIF 1\n"
    result = inspect_configuration(text)
    assert result["count"] == 0
    assert result["ambiguous"] == ["WEBIF"]


def test_duplicate_edit_rejected():
    text = "#define WEBIF 1\n//#define WEBIF 1\n"
    with pytest.raises(ConfigEditorError):
        preview(text, {"WEBIF": True})


def test_multiline_comment():
    text = "/*\n#define WEBIF 1\n*/\n"
    assert inspect_configuration(text)["count"] == 0


def test_continued_line():
    text = "#define OTHER \\\n#define WEBIF 1\n"
    assert inspect_configuration(text)["count"] == 0


def test_crlf_preserved():
    text = "//#define WEBIF 1\r\n"
    result = preview(text, {"WEBIF": True})
    assert result["content"] == "#define WEBIF 1\r\n"


def test_no_final_newline():
    text = "//#define WEBIF 1"
    result = preview(text, {"WEBIF": True})
    assert result["content"] == "#define WEBIF 1"


def test_inline_comment_preserved():
    text = "#define WEBIF 1 // Web interface\n"
    result = preview(text, {"WEBIF": False})
    assert result["content"] == (
        "//#define WEBIF 1 // Web interface\n"
    )


def test_nul_rejected():
    with pytest.raises(ConfigEditorError):
        inspect_configuration("WEBIF\x00")


def test_size_limit():
    with pytest.raises(ConfigEditorError):
        inspect_configuration("x" * (MAX_CONFIG_BYTES + 1))


def test_invalid_content():
    with pytest.raises(ConfigEditorError):
        inspect_configuration(None)


@pytest.mark.parametrize("name, expected", [
    ("WEBIF", "webinterface"),
    ("CARDREADER_GXAPI", "cardreaders"),
    ("READER_NAGRA", "reader_systems"),
    ("MODULE_CCCAM", "protocols"),
    ("MODULE_STREAMRELAY", "extensions"),
    ("WITH_EMU", "extensions"),
    ("WITH_ARM_NEON", "extensions"),
    ("WITH_SIGNING", "extensions"),
    ("WITH_LIBUSB", "libraries"),
    ("WITH_PCSC", "libraries"),
    ("WITH_SSL", "libraries"),
    ("IPV6SUPPORT", "general"),
])
def test_categories(name, expected):
    assert category_for(name) == expected
