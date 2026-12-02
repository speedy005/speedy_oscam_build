"""Offline tests for OSCam dependency compatibility."""

import pytest

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

from app.services.build_engine.config_compatibility import (
    REFERENCE_DEPENDENCIES,
    extract_dependency_rules,
    inspect_dependency_compatibility,
)


def script(rules=REFERENCE_DEPENDENCIES):
    return (
        "update_deps() {\n"
        + "\n".join("\t" + rule for rule in rules)
        + "\n}\n"
    )


def inspect(source=None):
    return inspect_dependency_compatibility(
        script() if source is None else source
    )


def test_reference_compatible():
    assert inspect()["compatible"] is True


def test_reference_count():
    assert inspect()["reference_count"] == 9


def test_discovered_count():
    assert inspect()["discovered_count"] == 9


def test_reference_order():
    assert inspect()["order_matches"] is True


def test_no_missing_rules():
    assert inspect()["missing_rules"] == []


def test_no_unknown_rules():
    assert inspect()["unknown_rules"] == []


def test_complete_rules_not_claimed():
    assert inspect()["rules_complete"] is False


def test_write_remains_disabled():
    assert inspect()["write_supported"] is False


def test_comments_ignored():
    source = script().replace(
        "update_deps() {\n",
        "update_deps() {\n\t# Comment\n\n",
    )

    assert inspect(source)["compatible"] is True


def test_indentation():
    source = script().replace("\t", "    ")

    assert inspect(source)["compatible"] is True


def test_crlf():
    source = script().replace("\n", "\r\n")

    assert inspect(source)["compatible"] is True


@pytest.mark.parametrize("index", range(9))
def test_missing_dependency(index):
    rules = list(REFERENCE_DEPENDENCIES)
    missing = rules.pop(index)

    result = inspect(script(rules))

    assert result["compatible"] is False
    assert missing in result["missing_rules"]


def test_additional_dependency():
    rule = "enabled WITH_EMU && enable_opt MODULE_NEWCAMD"

    result = inspect(
        script((*REFERENCE_DEPENDENCIES, rule))
    )

    assert result["compatible"] is False
    assert rule in result["unknown_rules"]


def test_reordered_dependencies():
    result = inspect(
        script(tuple(reversed(REFERENCE_DEPENDENCIES)))
    )

    assert result["compatible"] is False
    assert result["order_matches"] is False


def test_duplicate_dependency():
    result = inspect(
        script((
            *REFERENCE_DEPENDENCIES,
            REFERENCE_DEPENDENCIES[0],
        ))
    )

    assert result["compatible"] is False


def test_missing_function():
    assert inspect('addons="WEBIF"\n')["compatible"] is False


def test_duplicate_function():
    assert inspect(script() * 2)["compatible"] is False


def test_unterminated_function():
    assert inspect(script()[:-2])["compatible"] is False


def test_unknown_command():
    source = script().replace(
        "update_deps() {\n",
        "update_deps() {\n\techo unexpected\n",
    )

    result = inspect(source)

    assert result["compatible"] is False
    assert "echo unexpected" in result["unknown_rules"]


def test_script_checksum():
    first = inspect()
    second = inspect(script() + "\n")

    assert first["script_sha256"] != second["script_sha256"]


def test_invalid_content():
    with pytest.raises(ConfigEditorError):
        inspect("\x00")


def test_extract_reference():
    assert extract_dependency_rules(
        script()
    ) == REFERENCE_DEPENDENCIES


def test_no_script_execution(tmp_path):
    marker = tmp_path / "executed"

    source = script() + f'\ntouch "{marker}"\n'

    inspect(source)

    assert not marker.exists()
