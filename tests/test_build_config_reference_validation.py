"""Offline tests for strict OSCam reference validation."""

import hashlib

import pytest

from app.services.build_engine import (
    config_reference_validation as validator,
)

from app.services.build_engine.config_compatibility import (
    REFERENCE_DEPENDENCIES,
)

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)


HEADER = (
    "#define WEBIF 1\n"
    "//#define MODULE_STREAMRELAY 1\n"
    "#define INTERNAL_OPTION 1\n"
)

SCRIPT = (
    'addons="WEBIF"\n'
    'protocols="MODULE_STREAMRELAY"\n'
    'readers=""\n'
    'card_readers=""\n'
    "update_deps() {\n"
    + "\n".join(REFERENCE_DEPENDENCIES)
    + "\n}\n"
)


def sha(content):
    return hashlib.sha256(
        content.encode("utf-8")
    ).hexdigest()


@pytest.fixture
def reference(monkeypatch):
    monkeypatch.setattr(
        validator,
        "REFERENCE_PROTECTED_STATES",
        {"INTERNAL_OPTION": True},
    )

    monkeypatch.setattr(
        validator,
        "REFERENCE_SCRIPT_SHA256",
        sha(SCRIPT),
    )

    monkeypatch.setattr(
        validator,
        "REFERENCE_HEADER_LAYOUT_SHA256",
        validator.header_layout_sha256(HEADER),
    )


def preview(content=HEADER, script=SCRIPT, changes=None):
    return validator.validate_reference_preview(
        content,
        script,
        changes if changes is not None else {
            "MODULE_STREAMRELAY": True,
        },
        expected_sha256=sha(content),
        expected_rules_sha256=sha(script),
    )


def test_reference_recognized(reference):
    result = validator.inspect_reference_validation(
        HEADER,
        SCRIPT,
    )

    assert result["reference_recognized"] is True


def test_reference_preview(reference):
    result = preview()

    assert result["successful"] is True
    assert result["workspace_modified"] is False

    assert (
        "#define MODULE_STREAMRELAY 1"
        in result["content"]
    )


def test_reference_preview_not_authorized(reference):
    result = preview()

    assert result["publication_authorized"] is False


def test_toggle_preserves_layout():
    changed = HEADER.replace(
        "//#define MODULE_STREAMRELAY",
        "#define MODULE_STREAMRELAY",
    )

    assert (
        validator.header_layout_sha256(changed)
        == validator.header_layout_sha256(HEADER)
    )


@pytest.mark.parametrize("addition", [
    "\n",
    "#define UNKNOWN_MODULE 1\n",
    "#undef WEBIF\n",
    "#include \"external.h\"\n",
    "/* extra comment */\n",
])
def test_unknown_header_layout(reference, addition):
    with pytest.raises(ConfigEditorError):
        preview(content=HEADER + addition)


@pytest.mark.parametrize("addition", [
    "\n",
    "# changed script\n",
    "echo changed\n",
    "enabled() { return 0; }\n",
])
def test_modified_script_rejected(reference, addition):
    with pytest.raises(ConfigEditorError):
        preview(script=SCRIPT + addition)


def test_noncanonical_spacing_rejected(reference):
    with pytest.raises(ConfigEditorError):
        preview(
            content=HEADER.replace(
                "#define WEBIF",
                "#define  WEBIF",
            )
        )


def test_protected_option_not_editable(reference):
    with pytest.raises(ConfigEditorError):
        preview(changes={
            "INTERNAL_OPTION": False,
        })


def test_candidate_layout_tampering(
    reference,
    monkeypatch,
):
    original = validator.preview_module_rules

    def altered(*args, **kwargs):
        result = original(*args, **kwargs)
        result["content"] += "#define EXTRA 1\n"
        return result

    monkeypatch.setattr(
        validator,
        "preview_module_rules",
        altered,
    )

    with pytest.raises(ConfigEditorError):
        preview()


def test_protected_candidate_tampering(
    reference,
    monkeypatch,
):
    original = validator.preview_module_rules

    def altered(*args, **kwargs):
        result = original(*args, **kwargs)

        result["content"] = result["content"].replace(
            "#define INTERNAL_OPTION 1",
            "//#define INTERNAL_OPTION 1",
        )

        return result

    monkeypatch.setattr(
        validator,
        "preview_module_rules",
        altered,
    )

    with pytest.raises(
        ConfigEditorError,
        match="Protected module changed",
    ):
        preview()


def test_shell_not_executed(reference):
    result = validator.inspect_reference_validation(
        HEADER,
        SCRIPT,
    )

    assert result["shell_executed"] is False


def test_libdvbcsa_flag_preserved(reference):
    result = preview()

    assert "USE_LIBDVBCSA" in (
        result["required_build_flags"]
    )


def test_unknown_reference_is_not_recognized():
    result = validator.inspect_reference_validation(
        HEADER,
        SCRIPT,
    )

    assert result["reference_recognized"] is False


def test_reference_checksums():
    assert validator.REFERENCE_SCRIPT_SHA256 == (
        "d1f11990870d119cb8989cb9f9e31d76be"
        "04aacf6cd296b3b5050a2694caf551"
    )

    assert validator.REFERENCE_HEADER_LAYOUT_SHA256 == (
        "1304ff8085421605e2ac44dc08f9d1b74"
        "36369df9a62a72557a830794fae7ecb"
    )


def test_modified_protected_original_rejected(reference):
    changed = HEADER.replace(
        "#define INTERNAL_OPTION 1",
        "//#define INTERNAL_OPTION 1",
    )

    with pytest.raises(
        ConfigEditorError,
        match="Protected original module changed",
    ):
        preview(content=changed)


def test_original_protected_layout_still_matches(reference):
    changed = HEADER.replace(
        "#define INTERNAL_OPTION 1",
        "//#define INTERNAL_OPTION 1",
    )

    assert (
        validator.header_layout_sha256(changed)
        == validator.header_layout_sha256(HEADER)
    )

    with pytest.raises(ConfigEditorError):
        preview(content=changed)


def test_protected_original_remains_enabled(reference):
    result = preview()

    assert "#define INTERNAL_OPTION 1" in result["content"]
