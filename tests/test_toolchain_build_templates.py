"""Tests for the bundled toolchain build template catalog."""

from collections import Counter

import pytest

from app.services.toolchain_build_templates import (
    get_build_template,
    list_build_templates,
)


def test_all_84_templates_are_available():
    templates = list_build_templates()

    assert len(templates) == 84
    assert len({item["id"] for item in templates}) == 84


def test_template_methods_match_original_nitro_inventory():
    counts = Counter(
        item["method"] for item in list_build_templates()
    )

    assert dict(counts) == {
        "CTNG": 37,
        "OESDK": 33,
        "ANDK": 9,
        "FREETZ": 5,
    }


@pytest.mark.parametrize(
    ("template_id", "method"),
    [
        ("vuplus4k_arm", "CTNG"),
        ("aarch64_oealliance_6.0", "OESDK"),
        ("android_14_arm", "ANDK"),
        ("fos_u71x_arm", "FREETZ"),
    ],
)
def test_representative_templates(template_id, method):
    template = get_build_template(template_id)

    assert template["id"] == template_id
    assert template["method"] == method
    assert template["settings_count"] > 0


def test_all_template_details_match_catalog():
    for template in list_build_templates():
        assert get_build_template(template["id"]) == template


@pytest.mark.parametrize(
    "template_id",
    [
        "../toolchains/vuplus4k_arm",
        "../../etc/passwd",
        "/etc/passwd",
        "a/b",
        "a\\\\b",
        "",
        ".",
        "..",
    ],
)
def test_invalid_template_ids_are_rejected(template_id):
    with pytest.raises(ValueError):
        get_build_template(template_id)


def test_missing_template_is_rejected():
    with pytest.raises(FileNotFoundError):
        get_build_template("does_not_exist")
