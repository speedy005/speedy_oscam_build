import subprocess

import pytest

from app.services.library_manager.pkgconfig import (
    parse_pkgconfig,
    PkgConfigError,
    MAX_PC_BYTES,
)


OPENSSL_PC = """\
prefix=/usr
exec_prefix=${prefix}
libdir=${exec_prefix}/lib
includedir=${prefix}/include

Name: OpenSSL
Description: Secure Sockets Layer
Version: 3.6.5
Libs: -L${libdir} -lssl -lcrypto
Libs.private: -ldl -pthread
Cflags: -I${includedir}
Requires: libssl libcrypto
Requires.private: zlib >= 1.2.0
"""


@pytest.fixture(autouse=True)
def prohibit_processes(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("External process forbidden")

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(subprocess, "Popen", fail)


def test_openssl_name():
    assert parse_pkgconfig(
        OPENSSL_PC
    ).name == "OpenSSL"


def test_openssl_version():
    assert parse_pkgconfig(
        OPENSSL_PC
    ).version == "3.6.5"


def test_description():
    assert parse_pkgconfig(
        OPENSSL_PC
    ).description == "Secure Sockets Layer"


def test_libs():
    assert parse_pkgconfig(
        OPENSSL_PC
    ).libs == "-L/usr/lib -lssl -lcrypto"


def test_private_libs():
    assert parse_pkgconfig(
        OPENSSL_PC
    ).libs_private == "-ldl -pthread"


def test_cflags():
    assert parse_pkgconfig(
        OPENSSL_PC
    ).cflags == "-I/usr/include"


def test_requires():
    assert parse_pkgconfig(
        OPENSSL_PC
    ).requires == "libssl libcrypto"


def test_private_requires():
    assert parse_pkgconfig(
        OPENSSL_PC
    ).requires_private == "zlib >= 1.2.0"


def test_variables():
    variables = dict(
        parse_pkgconfig(OPENSSL_PC).variables
    )

    assert variables["prefix"] == "/usr"
    assert variables["libdir"] == "/usr/lib"
    assert variables["includedir"] == "/usr/include"


@pytest.mark.parametrize("name, version", [
    ("libusb", "1.0.29"),
    ("PCSC", "2.3.3"),
    ("Curl", "8.14.1"),
    ("CCID", "1.6.2"),
    ("Zlib", "1.3.1"),
    ("libdvbcsa", "1.1.0"),
    ("mbedTLS", "3.6.0"),
])
def test_library_versions(name, version):
    result = parse_pkgconfig(
        f"Name: {name}\nVersion: {version}\n"
    )

    assert result.name == name
    assert result.version == version


def test_forward_reference():
    result = parse_pkgconfig(
        "libdir=${prefix}/lib\n"
        "prefix=/target\n"
        "Name: Test\n"
        "Version: 1.0\n"
        "Libs: -L${libdir}\n"
    )

    assert result.libs == "-L/target/lib"


def test_comments():
    result = parse_pkgconfig(
        "# Test comment\n"
        "\n"
        "Name: Test\n"
        "Version: 1.0\n"
    )

    assert result.version == "1.0"


def test_continuation():
    result = parse_pkgconfig(
        "Name: Test\n"
        "Version: 1.0\n"
        "Libs: -lssl \\\n"
        "-lcrypto\n"
    )

    assert result.libs == "-lssl -lcrypto"


def test_crlf():
    result = parse_pkgconfig(
        OPENSSL_PC.replace("\n", "\r\n")
    )

    assert result.version == "3.6.5"


def test_optional_fields():
    result = parse_pkgconfig(
        "Name: Test\nVersion: 1.0\n"
    )

    assert result.libs == ""
    assert result.cflags == ""
    assert result.requires == ""


@pytest.mark.parametrize("text", [
    None,
    b"test",
    "",
    "Name: Test",
    "Version: 1.0",
    "Name:\nVersion: 1.0",
    "Name: Test\nVersion:",
    "Name: Test\nVersion: 1.0\x00",
    "x" * (MAX_PC_BYTES + 1),
])
def test_invalid_content(text):
    with pytest.raises(PkgConfigError):
        parse_pkgconfig(text)


def test_duplicate_variable():
    with pytest.raises(PkgConfigError):
        parse_pkgconfig(
            OPENSSL_PC + "\nprefix=/other\n"
        )


def test_duplicate_field():
    with pytest.raises(PkgConfigError):
        parse_pkgconfig(
            OPENSSL_PC + "\nVersion: 2.0\n"
        )


def test_unknown_variable():
    with pytest.raises(PkgConfigError):
        parse_pkgconfig(
            OPENSSL_PC + "\nCustom: ${unknown}\n"
        )


def test_self_reference():
    with pytest.raises(PkgConfigError):
        parse_pkgconfig(
            OPENSSL_PC + "\na=${a}\n"
        )


def test_circular_reference():
    with pytest.raises(PkgConfigError):
        parse_pkgconfig(
            OPENSSL_PC + "\na=${b}\nb=${a}\n"
        )


def test_invalid_reference():
    with pytest.raises(PkgConfigError):
        parse_pkgconfig(
            OPENSSL_PC + "\nCustom: ${bad-name}\n"
        )


def test_invalid_line():
    with pytest.raises(PkgConfigError):
        parse_pkgconfig(
            OPENSSL_PC + "\ninvalid line\n"
        )


def test_incomplete_continuation():
    with pytest.raises(PkgConfigError):
        parse_pkgconfig(
            OPENSSL_PC + "\nCustom: test\\"
        )


def test_expansion_limit():
    with pytest.raises(PkgConfigError):
        parse_pkgconfig(
            OPENSSL_PC
            + "\na=" + "x" * 40000
            + "\nb=${a}${a}\n"
        )


def test_shell_text_not_executed():
    result = parse_pkgconfig(
        "Name: Test\n"
        "Version: 1.0\n"
        "Description: $(echo test)\n"
    )

    assert result.description == "$(echo test)"


def test_no_environment_expansion():
    result = parse_pkgconfig(
        "Name: Test\n"
        "Version: 1.0\n"
        "Description: $HOME\n"
    )

    assert result.description == "$HOME"


def test_unknown_field():
    result = parse_pkgconfig(
        OPENSSL_PC + "\nCustom: example\n"
    )

    assert result.version == "3.6.5"
