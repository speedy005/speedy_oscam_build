import pytest

from app.services.build_info.settings import BuildInfoError

from app.services.build_info.metadata import (
    BuildMetadata,
)

from app.services.build_info.c_generator import (
    MARKER_START,
    MARKER_END,
    escape_c_string,
    generate_information_block,
)


def test_default_metadata():
    metadata = BuildMetadata()

    assert metadata.build_text == "by speedy005"
    assert metadata.libraries == ()
    assert metadata.patches == ()
    assert metadata.toolchain == ""


def test_complete_metadata():
    metadata = BuildMetadata(
        compiler_flags="-ggdb -pipe",
        compiler_option="-O2",
        compression="nein",
        toolchain="arm_7a",
        libraries=("SSL_3.5.0", "LIB_USB_1.0.29"),
        patches=("oscam-emu.patch",),
        neon="ja / 128",
    )

    rows = metadata.information_rows()

    assert ("Toolchain", "arm_7a") in rows
    assert ("Bibliothek", "SSL_3.5.0") in rows
    assert ("Patch", "oscam-emu.patch") in rows
    assert ("Neon", "ja / 128") in rows


def test_unknown_information_not_invented():
    assert BuildMetadata().information_rows() == (
        ("Build", "by speedy005"),
    )


def test_custom_lines():
    metadata = BuildMetadata(
        extra_lines=(("Builder", "Speedy"),)
    )

    assert ("Builder", "Speedy") in (
        metadata.information_rows()
    )


def test_empty_metadata():
    metadata = BuildMetadata(build_text="")

    assert metadata.information_rows() == ()


def test_serialization():
    metadata = BuildMetadata(toolchain="arm_7a")

    assert metadata.to_dict()["toolchain"] == "arm_7a"


@pytest.mark.parametrize("value", [
    None,
    123,
    "test\n",
    "test\r",
    "test\x00",
    "test\x7f",
    "test\x85",
    "\ud800",
    "x" * 4097,
])
def test_invalid_build_text(value):
    with pytest.raises(BuildInfoError):
        BuildMetadata(build_text=value)


@pytest.mark.parametrize("value", [
    [],
    ("",),
    (" ",),
    (123,),
    ("test\n",),
    ("x" * 513,),
    ("lib",) * 101,
])
def test_invalid_libraries(value):
    with pytest.raises(BuildInfoError):
        BuildMetadata(libraries=value)


@pytest.mark.parametrize("value", [
    [],
    ("invalid",),
    (("", "value"),),
    (("label", "value\n"),),
    (("x" * 65, "value"),),
    (("label", "x" * 513),),
])
def test_invalid_extra_lines(value):
    with pytest.raises(BuildInfoError):
        BuildMetadata(extra_lines=value)


def test_generated_markers():
    result = generate_information_block(BuildMetadata())

    assert result.count(MARKER_START.encode()) == 1
    assert result.count(MARKER_END.encode()) == 1


def test_generated_build_text():
    result = generate_information_block(BuildMetadata())

    assert b"by speedy005" in result
    assert b'fprintf(fp, "%s\\n",' in result


def test_generated_toolchain():
    result = generate_information_block(
        BuildMetadata(toolchain="arm_7a")
    )

    assert b"Toolchain" in result
    assert b"arm_7a" in result


def test_generated_multiple_libraries():
    result = generate_information_block(
        BuildMetadata(libraries=("SSL", "USB", "PCSC"))
    )

    assert result.count(b"Bibliothek") == 3


def test_percent_safe():
    result = generate_information_block(
        BuildMetadata(build_text="100% %n %s")
    )

    assert b'fprintf(fp, "%s\\n",' in result
    assert b"100% %n %s" in result


def test_escape_quotes():
    assert escape_c_string('a"b') == r'a\"b'


def test_escape_backslash():
    assert escape_c_string(r'a\b') == r'a\\b'


def test_escape_question_mark():
    assert escape_c_string("??/") == r"\?\?/"


def test_escape_unicode():
    assert escape_c_string("ü") == r"\303\274"


def test_unicode_generated_ascii():
    result = generate_information_block(
        BuildMetadata(build_text="Grüße")
    )

    assert result.isascii()


def test_crlf():
    result = generate_information_block(
        BuildMetadata(),
        newline="\r\n",
    )

    assert b"\n" not in result.replace(b"\r\n", b"")


def test_indentation():
    result = generate_information_block(
        BuildMetadata(),
        indent="    ",
    )

    assert all(
        line.startswith(b"    ")
        for line in result.splitlines()
    )


@pytest.mark.parametrize("indent", [
    None,
    "abc",
    "\n",
    " " * 65,
])
def test_invalid_indentation(indent):
    with pytest.raises(BuildInfoError):
        generate_information_block(
            BuildMetadata(),
            indent=indent,
        )


def test_invalid_newline():
    with pytest.raises(BuildInfoError):
        generate_information_block(
            BuildMetadata(),
            newline="\r",
        )


def test_invalid_metadata():
    with pytest.raises(BuildInfoError):
        generate_information_block(None)


def test_deterministic_generation():
    metadata = BuildMetadata(toolchain="arm_7a")

    assert (
        generate_information_block(metadata)
        == generate_information_block(metadata)
    )
