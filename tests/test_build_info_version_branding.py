import pytest

from app.services.build_info.settings import BuildInfoError
from app.services.build_info.version_branding import (
    prepare_version_branding,
)


SOURCE = (
    b'\tfprintf(fp, "Build Date:     %s\\n", CS_BUILD_DATE);\n'
    b'\tfprintf(fp, "Version:        %s@%s\\n", CS_VERSION, CS_GIT_COMMIT);\n'
    b'\tfprintf(fp, "Compiler:       %s\\n", CS_TARGET);\n'
    b'\tfprintf(fp, "  Version:      %d\\n", osi.cert_version);\n'
)


def test_default_version():
    result = prepare_version_branding(SOURCE)

    assert result.changed
    assert b"OSCam-Emu-Icam" in result.content


def test_custom_camname():
    result = prepare_version_branding(
        SOURCE, camname="My OSCam"
    )

    assert b"My OSCam" in result.content


def test_commit_preserved():
    result = prepare_version_branding(SOURCE)

    assert b"CS_VERSION, CS_GIT_COMMIT" in result.content


def test_commit_optional():
    result = prepare_version_branding(
        SOURCE, include_commit=False
    )

    assert b"CS_GIT_COMMIT" not in result.content
    assert b"CS_VERSION" in result.content


def test_automatic_build_date():
    result = prepare_version_branding(SOURCE)

    assert b"CS_BUILD_DATE" in result.content
    assert b'"am "' in result.content


def test_custom_date_prefix():
    result = prepare_version_branding(
        SOURCE, date_prefix="Compiled on "
    )

    assert b"Compiled on " in result.content


def test_empty_date_prefix():
    result = prepare_version_branding(
        SOURCE, date_prefix=""
    )

    assert b'"", CS_BUILD_DATE' in result.content


def test_compiler_preserved():
    result = prepare_version_branding(SOURCE)

    assert SOURCE.splitlines()[2] in result.content


def test_certificate_version_preserved():
    result = prepare_version_branding(SOURCE)

    assert SOURCE.splitlines()[3] in result.content


def test_percent_safe():
    result = prepare_version_branding(
        SOURCE, camname="OSCam 100% %n"
    )

    assert b'"OSCam 100% %n", CS_VERSION' in result.content


def test_quotes_escaped():
    result = prepare_version_branding(
        SOURCE, camname='OSCam "Test"'
    )

    assert rb'OSCam \"Test\"' in result.content


def test_unicode():
    result = prepare_version_branding(
        SOURCE, camname="Grüße"
    )

    assert result.content.isascii()


def test_crlf_preserved():
    source = SOURCE.replace(b"\n", b"\r\n")
    result = prepare_version_branding(source)

    assert b"\n" not in result.content.replace(
        b"\r\n", b""
    )


def test_duplicate_version():
    with pytest.raises(BuildInfoError):
        prepare_version_branding(SOURCE + SOURCE)


def test_missing_date():
    with pytest.raises(BuildInfoError):
        prepare_version_branding(
            b"\n".join(SOURCE.splitlines()[1:])
        )


def test_missing_version():
    with pytest.raises(BuildInfoError):
        prepare_version_branding(
            SOURCE.splitlines()[0]
        )


def test_repeated_application_rejected():
    first = prepare_version_branding(SOURCE)

    with pytest.raises(BuildInfoError):
        prepare_version_branding(first.content)


def test_unexpected_code_between_anchors():
    source = SOURCE.replace(
        b'\tfprintf(fp, "Version:',
        b'\tother_function();\n'
        b'\tfprintf(fp, "Version:',
        1,
    )

    with pytest.raises(BuildInfoError):
        prepare_version_branding(source)


@pytest.mark.parametrize("value", [
    "", " ", None, 123, "test\n", "test\x00",
    "x" * 257,
])
def test_invalid_camname(value):
    with pytest.raises(BuildInfoError):
        prepare_version_branding(
            SOURCE, camname=value
        )


@pytest.mark.parametrize("value", [
    None, 123, "test\n", "x" * 65,
])
def test_invalid_date_prefix(value):
    with pytest.raises(BuildInfoError):
        prepare_version_branding(
            SOURCE, date_prefix=value
        )


@pytest.mark.parametrize("source", [
    b"", b"\x00", None, b"one\r\ntwo\n",
])
def test_invalid_source(source):
    with pytest.raises(BuildInfoError):
        prepare_version_branding(source)


def test_invalid_commit_option():
    with pytest.raises(BuildInfoError):
        prepare_version_branding(
            SOURCE, include_commit=1
        )


def test_original_source_unchanged():
    original = bytes(SOURCE)
    prepare_version_branding(SOURCE)

    assert SOURCE == original
