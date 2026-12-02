import pytest

from app.services.library_manager.catalog import (
    LIBRARY_CATALOG,
    get_library,
    identify_linker_library,
    identify_pkgconfig_library,
    resolve_linker_libraries,
)


def test_unique_library_ids():
    ids = [
        entry.library_id
        for entry in LIBRARY_CATALOG
    ]

    assert len(ids) == len(set(ids))


def test_unique_linker_names():
    names = [
        name
        for entry in LIBRARY_CATALOG
        for name in entry.linker_names
    ]

    assert len(names) == len(set(names))


def test_unique_pkgconfig_names():
    names = [
        name
        for entry in LIBRARY_CATALOG
        for name in entry.pkgconfig_names
    ]

    assert len(names) == len(set(names))


@pytest.mark.parametrize("name, expected", [
    ("ssl", "openssl"),
    ("crypto", "openssl"),
    ("-lssl", "openssl"),
    ("-lcrypto", "openssl"),
    ("usb-1.0", "libusb"),
    ("pcsclite", "pcsc"),
    ("curl", "curl"),
    ("ccid", "ccid"),
    ("z", "zlib"),
    ("dvbcsa", "libdvbcsa"),
    ("mbedtls", "mbedtls"),
    ("mbedcrypto", "mbedtls"),
    ("mbedx509", "mbedtls"),
    ("pthread", "pthread"),
    ("dl", "libdl"),
    ("c", "libc"),
    ("m", "libm"),
    ("rt", "librt"),
    ("stdc++", "libstdcxx"),
    ("gcc_s", "libgcc"),
])
def test_linker_names(name, expected):
    assert identify_linker_library(
        name
    ).library_id == expected


@pytest.mark.parametrize("name, expected", [
    ("openssl.pc", "openssl"),
    ("libssl.pc", "openssl"),
    ("libcrypto.pc", "openssl"),
    ("libusb-1.0.pc", "libusb"),
    ("libpcsclite.pc", "pcsc"),
    ("libcurl.pc", "curl"),
    ("zlib.pc", "zlib"),
    ("libdvbcsa.pc", "libdvbcsa"),
    ("mbedtls.pc", "mbedtls"),
    ("mbedcrypto.pc", "mbedtls"),
])
def test_pkgconfig_names(name, expected):
    assert identify_pkgconfig_library(
        name
    ).library_id == expected


def test_original_nitro_vuplus4k_log():
    names = (
        "-lssl",
        "-lcrypto",
        "-lusb-1.0",
        "-lpcsclite",
        "-ldvbcsa",
        "-lpthread",
        "-ldl",
    )

    recognized, unknown = (
        resolve_linker_libraries(names)
    )

    assert tuple(
        entry.library_id
        for entry in recognized
    ) == (
        "openssl",
        "libusb",
        "pcsc",
        "libdvbcsa",
        "pthread",
        "libdl",
    )

    assert unknown == ()


def test_openssl_grouped():
    recognized, unknown = resolve_linker_libraries(
        ["ssl", "crypto", "ssl"]
    )

    assert len(recognized) == 1
    assert recognized[0].library_id == "openssl"
    assert unknown == ()


def test_unknown_library_preserved():
    recognized, unknown = resolve_linker_libraries(
        ["ssl", "custom", "custom"]
    )

    assert len(recognized) == 1
    assert unknown == ("custom",)


def test_no_invented_dependencies():
    recognized, unknown = resolve_linker_libraries(
        ["ssl"]
    )

    assert len(recognized) == 1
    assert unknown == ()


def test_empty_list():
    assert resolve_linker_libraries([]) == ((), ())


@pytest.mark.parametrize("name", [
    None, "", "unknown", 123,
])
def test_unknown_linker_name(name):
    assert identify_linker_library(name) is None


@pytest.mark.parametrize("name", [
    None, "", "unknown.pc", 123,
])
def test_unknown_pkgconfig_name(name):
    assert identify_pkgconfig_library(name) is None


@pytest.mark.parametrize("names", [
    None,
    "ssl",
    [None],
    [""],
    [" "],
    [123],
])
def test_invalid_list(names):
    with pytest.raises(ValueError):
        resolve_linker_libraries(names)


@pytest.mark.parametrize("name", [
    "pthread", "libdl", "libc",
    "libm", "librt", "libgcc",
    "libstdcxx",
])
def test_system_libraries(name):
    assert get_library(name).system_library


@pytest.mark.parametrize("name", [
    "openssl", "libusb", "pcsc",
    "curl", "ccid", "zlib",
    "libdvbcsa", "mbedtls",
])
def test_external_libraries(name):
    assert not get_library(name).system_library


def test_unknown_library_id():
    assert get_library("unknown") is None
