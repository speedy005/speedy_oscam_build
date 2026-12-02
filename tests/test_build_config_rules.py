"""Offline tests for OSCam module dependency rules."""

import pytest

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

from app.services.build_engine.config_rules import (
    discover_groups,
    inspect_module_rules,
    preview_module_rules,
)


SCRIPT = '''
addons="WEBIF WEBIF_LIVELOG WEBIF_JQUERY WEBIF_WIKI WITH_COMPRESS_WEBIF CS_CACHEEX CS_CACHEEX_AIO WITH_SIGNING WITH_EMU"
protocols="MODULE_CCCAM MODULE_CCCSHARE MODULE_STREAMRELAY"
readers="READER_NAGRA"
card_readers="CARDREADER_PHOENIX CARDREADER_MP35 CARDREADER_DB2COM CARDREADER_SC8IN1 CARDREADER_STINGER CARDREADER_STAPI CARDREADER_STAPI5"
'''


CONFIG = "".join(
    f"//#define {name} 1\n"
    for names in discover_groups(SCRIPT).values()
    for name in names
) + (
    "//#define WITH_CARDREADER 1\n"
    "#define CARDREADER_INTERNAL_SCI 1\n"
    "#define CARDREADER_PCSC 1\n"
    "#define WITH_SSL 1\n"
    "#define INTERNAL_TEST 1\n"
)


def preview(changes, content=CONFIG, script=SCRIPT, **kwargs):
    catalog = inspect_module_rules(content, script)

    return preview_module_rules(
        content,
        script,
        changes,
        expected_sha256=catalog["sha256"],
        expected_rules_sha256=catalog["rules_sha256"],
        **kwargs,
    )


def states(result):
    return {
        item["name"]: item["enabled"]
        for item in result["configuration"]["options"]
    }


def test_discover_groups():
    assert len(discover_groups(SCRIPT)) == 4


def test_dynamic_emu_option():
    catalog = inspect_module_rules(CONFIG, SCRIPT)
    assert any(
        item["name"] == "WITH_EMU" and item["editable"]
        for item in catalog["options"]
    )


@pytest.mark.parametrize("name", [
    "WITH_SSL",
    "WITH_CARDREADER",
    "CARDREADER_INTERNAL_SCI",
    "CARDREADER_PCSC",
    "INTERNAL_TEST",
    "UNKNOWN",
])
def test_protected_options(name):
    with pytest.raises(ConfigEditorError):
        preview({name: False})


@pytest.mark.parametrize("name", [
    "WEBIF_LIVELOG",
    "WEBIF_JQUERY",
    "WEBIF_WIKI",
])
def test_webif_dependency(name):
    result = preview({"WEBIF": False, name: True})
    assert states(result)[name] is False


def test_cccshare_dependency():
    result = preview({"MODULE_CCCSHARE": True})
    assert states(result)["MODULE_CCCAM"] is True


def test_cacheex_dependency():
    result = preview({"CS_CACHEEX_AIO": True})
    assert states(result)["CS_CACHEEX"] is True


@pytest.mark.parametrize("name", [
    "CARDREADER_MP35",
    "CARDREADER_DB2COM",
    "CARDREADER_SC8IN1",
    "CARDREADER_STINGER",
])
def test_phoenix_dependency(name):
    result = preview({name: True})
    assert states(result)["CARDREADER_PHOENIX"] is True
    assert states(result)["WITH_CARDREADER"] is True


def test_reader_dependency():
    result = preview({"READER_NAGRA": True})
    assert states(result)["WITH_CARDREADER"] is True


def test_no_readers():
    content = CONFIG.replace(
        "//#define WITH_CARDREADER",
        "#define WITH_CARDREADER",
    )
    result = preview({}, content=content)
    assert states(result)["WITH_CARDREADER"] is False


def test_compression_dependency():
    result = preview(
        {"WITH_COMPRESS_WEBIF": True},
        use_compress=True,
    )
    assert states(result)["WITH_COMPRESS_WEBIF"] is False


@pytest.mark.parametrize("name, flags", [
    ("MODULE_STREAMRELAY", ["USE_LIBDVBCSA"]),
    ("WITH_SIGNING", ["USE_LIBCRYPTO", "USE_SSL"]),
    ("CARDREADER_STAPI", ["USE_STAPI"]),
    ("CARDREADER_STAPI5", ["USE_STAPI5"]),
])
def test_required_build_flags(name, flags):
    result = preview({name: True})
    assert result["required_build_flags"] == flags


def test_automatic_changes_reported():
    result = preview({"MODULE_CCCSHARE": True})
    assert result["automatic_changes"][0]["name"] == (
        "MODULE_CCCAM"
    )


def test_no_workspace_modification():
    result = preview({"WITH_EMU": True})
    assert result["workspace_modified"] is False
    assert result["rules_complete"] is False


@pytest.mark.parametrize("script", [
    SCRIPT.replace('addons="', 'addons="$OTHER '),
    SCRIPT + '\naddons="WEBIF"\n',
    SCRIPT.replace("MODULE_CCCAM", "WEBIF"),
    SCRIPT.replace('readers="READER_NAGRA"', ""),
    SCRIPT.replace("WITH_EMU", "$(touch unwanted)"),
])
def test_invalid_declarations(script):
    with pytest.raises(ConfigEditorError):
        discover_groups(script)


def test_missing_dependency():
    content = CONFIG.replace(
        "//#define MODULE_CCCAM 1\n",
        "",
    )
    with pytest.raises(ConfigEditorError):
        preview(
            {"MODULE_CCCSHARE": True},
            content=content,
        )


def test_missing_reader():
    content = CONFIG.replace(
        "//#define READER_NAGRA 1\n",
        "",
    )
    with pytest.raises(ConfigEditorError):
        preview({}, content=content)


@pytest.mark.parametrize("value", [1, "true", None])
def test_invalid_boolean(value):
    with pytest.raises(ConfigEditorError):
        preview({"WITH_EMU": value})


def test_stale_rules_checksum():
    catalog = inspect_module_rules(CONFIG, SCRIPT)

    with pytest.raises(ConfigEditorError):
        preview_module_rules(
            CONFIG,
            SCRIPT,
            {},
            expected_sha256=catalog["sha256"],
            expected_rules_sha256="0" * 64,
        )


def test_stale_configuration_checksum():
    catalog = inspect_module_rules(CONFIG, SCRIPT)

    with pytest.raises(ConfigEditorError):
        preview_module_rules(
            CONFIG,
            SCRIPT,
            {},
            expected_sha256="0" * 64,
            expected_rules_sha256=catalog["rules_sha256"],
        )
