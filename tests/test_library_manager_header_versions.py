import subprocess

import pytest

from app.services.library_manager.header_versions import (
    detect_header_version,
    parse_defines,
    HeaderVersionError,
    MAX_HEADER_BYTES,
)


@pytest.fixture(autouse=True)
def prohibit_processes(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("External process forbidden")

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(subprocess, "Popen", fail)


@pytest.mark.parametrize("version", [
    "3.5.0",
    "3.5.5",
    "3.6.5",
    "3.7.0-dev",
])
def test_openssl_string(version):
    assert detect_header_version(
        "openssl",
        f'#define OPENSSL_VERSION_STR "{version}"',
    ) == version


def test_openssl_numeric():
    assert detect_header_version(
        "openssl",
        "#define OPENSSL_VERSION_MAJOR 3\n"
        "#define OPENSSL_VERSION_MINOR 6\n"
        "#define OPENSSL_VERSION_PATCH 5\n",
    ) == "3.6.5"


@pytest.mark.parametrize("version", [
    "1.0.2u",
    "1.1.1w",
    "1.1.0",
])
def test_legacy_openssl(version):
    assert detect_header_version(
        "openssl",
        f'#define OPENSSL_VERSION_TEXT '
        f'"OpenSSL {version} 11 Sep 2023"',
    ) == version


def test_libressl_not_openssl():
    assert detect_header_version(
        "openssl",
        '#define OPENSSL_VERSION_TEXT '
        '"LibreSSL 3.9.2"',
    ) is None


def test_curl():
    assert detect_header_version(
        "curl",
        '#define LIBCURL_VERSION "8.14.1"',
    ) == "8.14.1"


def test_curl_numeric():
    assert detect_header_version(
        "curl",
        "#define LIBCURL_VERSION_MAJOR 8\n"
        "#define LIBCURL_VERSION_MINOR 14\n"
        "#define LIBCURL_VERSION_PATCH 1\n",
    ) == "8.14.1"


def test_zlib():
    assert detect_header_version(
        "zlib",
        '#define ZLIB_VERSION "1.3.1"',
    ) == "1.3.1"


def test_mbedtls():
    assert detect_header_version(
        "mbedtls",
        '#define MBEDTLS_VERSION_STRING "3.6.0"',
    ) == "3.6.0"


def test_mbedtls_numeric():
    assert detect_header_version(
        "mbedtls",
        "#define MBEDTLS_VERSION_MAJOR 3\n"
        "#define MBEDTLS_VERSION_MINOR 6\n"
        "#define MBEDTLS_VERSION_PATCH 0\n",
    ) == "3.6.0"


def test_libusb_api_not_package_version():
    assert detect_header_version(
        "libusb",
        "#define LIBUSB_API_VERSION 0x0100010A",
    ) is None


@pytest.mark.parametrize("library", [
    "pcsc", "ccid", "libdvbcsa", "unknown",
])
def test_unknown_version(library):
    assert detect_header_version(
        library,
        '#define VERSION "1.0.0"',
    ) is None


def test_block_comment():
    assert detect_header_version(
        "zlib",
        '/* #define ZLIB_VERSION "9.9.9" */\n'
        '#define ZLIB_VERSION "1.3.1"',
    ) == "1.3.1"


def test_line_comment():
    assert detect_header_version(
        "zlib",
        '// #define ZLIB_VERSION "9.9.9"\n'
        '#define ZLIB_VERSION "1.3.1"',
    ) == "1.3.1"


def test_inline_comment():
    assert detect_header_version(
        "zlib",
        '#define ZLIB_VERSION "1.3.1" /* version */',
    ) == "1.3.1"


def test_whitespace():
    assert detect_header_version(
        "zlib",
        '  # define  ZLIB_VERSION  "1.3.1" ',
    ) == "1.3.1"


def test_crlf():
    assert detect_header_version(
        "zlib",
        '#define ZLIB_VERSION "1.3.1"\r\n',
    ) == "1.3.1"


def test_conflicting_defines():
    assert detect_header_version(
        "zlib",
        '#define ZLIB_VERSION "1.2.0"\n'
        '#define ZLIB_VERSION "1.3.1"\n',
    ) is None


def test_identical_defines():
    assert detect_header_version(
        "zlib",
        '#define ZLIB_VERSION "1.3.1"\n'
        '#define ZLIB_VERSION "1.3.1"\n',
    ) == "1.3.1"


def test_missing_numeric_component():
    assert detect_header_version(
        "openssl",
        "#define OPENSSL_VERSION_MAJOR 3\n"
        "#define OPENSSL_VERSION_MINOR 6\n",
    ) is None


def test_macro_expression_not_executed():
    assert detect_header_version(
        "openssl",
        "#define OPENSSL_VERSION_MAJOR (1+2)\n"
        "#define OPENSSL_VERSION_MINOR 6\n"
        "#define OPENSSL_VERSION_PATCH 5\n",
    ) is None


@pytest.mark.parametrize("value", [
    '""',
    '"unknown"',
    '"$(command)"',
    '"3.6.5 extra"',
    "VERSION_MACRO",
])
def test_invalid_version(value):
    assert detect_header_version(
        "zlib",
        f"#define ZLIB_VERSION {value}",
    ) is None


@pytest.mark.parametrize("text", [
    None,
    b"header",
    123,
    "test\x00",
    "x" * (MAX_HEADER_BYTES + 1),
])
def test_invalid_header(text):
    with pytest.raises(HeaderVersionError):
        parse_defines(text)


def test_empty_header():
    assert parse_defines("") == {}


def test_function_macro_ignored():
    assert parse_defines(
        "#define FUNCTION(x) (x)"
    ) == {}
