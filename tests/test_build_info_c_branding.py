import pytest

from app.services.build_info.settings import BuildInfoError
from app.services.build_info.metadata import BuildMetadata

from app.services.build_info.c_generator import (
    MARKER_START,
    MARKER_END,
)

from app.services.build_info.c_branding import (
    prepare_c_branding,
)


SOURCE = (
    b'void write_version(FILE *fp)\n'
    b'{\n'
    b'\tfprintf(fp, "Version: %s\\n", CS_VERSION);\n'
    b'\tfprintf(fp, "Compiler: %s\\n", CS_TARGET);\n'
    b'\tfprintf(fp, "PID: %d\\n", getppid());\n'
    b'#ifdef WEBIF\n'
    b'\tfprintf(fp, "WebifPort: %d\\n", cfg.http_port);\n'
    b'#endif\n'
    b'#ifdef S3PATCHED\n'
    b'\tfprintf(fp, "Patched: %s\\n", S3PATCHED);\n'
    b'#endif\n'
    b'#ifdef WITH_SIGNING\n'
    b'\tfprintf(fp, "Signature: %s\\n", signature);\n'
    b'#endif\n'
    b'}\n'
)


def test_insert_information():
    result = prepare_c_branding(
        SOURCE,
        BuildMetadata(toolchain="arm_7a"),
    )

    assert result.changed
    assert result.enabled
    assert not result.previously_branded
    assert b"arm_7a" in result.content


def test_position_before_compiler():
    result = prepare_c_branding(
        SOURCE,
        BuildMetadata(),
    )

    assert (
        result.content.index(MARKER_START.encode())
        < result.content.index(MARKER_END.encode())
        < result.content.index(b"Compiler:")
    )


def test_original_functions_preserved():
    result = prepare_c_branding(
        SOURCE,
        BuildMetadata(),
    )

    for line in SOURCE.splitlines():
        assert line in result.content


def test_s3patched_preserved():
    result = prepare_c_branding(
        SOURCE,
        BuildMetadata(),
    )

    assert b"#ifdef S3PATCHED" in result.content
    assert b"S3PATCHED);" in result.content


def test_signing_preserved():
    result = prepare_c_branding(
        SOURCE,
        BuildMetadata(),
    )

    assert b"#ifdef WITH_SIGNING" in result.content
    assert b"Signature:" in result.content


def test_idempotent():
    first = prepare_c_branding(
        SOURCE,
        BuildMetadata(),
    )

    second = prepare_c_branding(
        first.content,
        BuildMetadata(),
    )

    assert not second.changed
    assert second.previously_branded
    assert first.content == second.content


def test_update_information():
    first = prepare_c_branding(
        SOURCE,
        BuildMetadata(toolchain="arm_7a"),
    )

    second = prepare_c_branding(
        first.content,
        BuildMetadata(toolchain="aarch64"),
    )

    assert second.changed
    assert b"aarch64" in second.content
    assert b"arm_7a" not in second.content
    assert second.content.count(
        MARKER_START.encode()
    ) == 1


def test_remove_information():
    first = prepare_c_branding(
        SOURCE,
        BuildMetadata(),
    )

    second = prepare_c_branding(
        first.content,
        BuildMetadata(),
        enabled=False,
    )

    assert second.changed
    assert second.content == SOURCE


def test_disabled_without_information():
    result = prepare_c_branding(
        SOURCE,
        BuildMetadata(),
        enabled=False,
    )

    assert not result.changed
    assert result.content == SOURCE


def test_crlf_preserved():
    source = SOURCE.replace(b"\n", b"\r\n")

    result = prepare_c_branding(
        source,
        BuildMetadata(),
    )

    assert b"\n" not in result.content.replace(
        b"\r\n", b""
    )


def test_crlf_restore():
    source = SOURCE.replace(b"\n", b"\r\n")

    first = prepare_c_branding(
        source,
        BuildMetadata(),
    )

    second = prepare_c_branding(
        first.content,
        BuildMetadata(),
        enabled=False,
    )

    assert second.content == source


def test_missing_anchor():
    with pytest.raises(BuildInfoError):
        prepare_c_branding(
            b"int main(void) { return 0; }\n",
            BuildMetadata(),
        )


def test_duplicate_anchor():
    with pytest.raises(BuildInfoError):
        prepare_c_branding(
            SOURCE + SOURCE,
            BuildMetadata(),
        )


@pytest.mark.parametrize("markers", [
    MARKER_START,
    MARKER_END,
    MARKER_END + "\n" + MARKER_START,
    MARKER_START + "\n" + MARKER_START,
    (MARKER_START + "\n" + MARKER_END + "\n") * 2,
])
def test_invalid_markers(markers):
    with pytest.raises(BuildInfoError):
        prepare_c_branding(
            SOURCE + markers.encode(),
            BuildMetadata(),
        )


@pytest.mark.parametrize("source", [
    b"",
    b"\x00",
    b"one\r\ntwo\n",
    None,
])
def test_invalid_source(source):
    with pytest.raises(BuildInfoError):
        prepare_c_branding(
            source,
            BuildMetadata(),
        )


def test_invalid_metadata():
    with pytest.raises(BuildInfoError):
        prepare_c_branding(SOURCE, None)


def test_invalid_enabled():
    with pytest.raises(BuildInfoError):
        prepare_c_branding(
            SOURCE,
            BuildMetadata(),
            enabled=1,
        )


def test_libraries_and_patches():
    result = prepare_c_branding(
        SOURCE,
        BuildMetadata(
            libraries=("SSL_3.5.0", "USB_1.0.29"),
            patches=("oscam-emu.patch",),
        ),
    )

    assert b"SSL_3.5.0" in result.content
    assert b"USB_1.0.29" in result.content
    assert b"oscam-emu.patch" in result.content


def test_original_source_unchanged():
    original = bytes(SOURCE)

    prepare_c_branding(
        SOURCE,
        BuildMetadata(),
    )

    assert SOURCE == original
