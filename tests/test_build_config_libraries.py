"""Offline tests for OSCam library requirements."""

import pytest

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

from app.services.build_engine.config_libraries import (
    inspect_library_requirements,
)


def inspect(*modules, flags=()):
    content = "".join(
        f"#define {module} 1\n"
        for module in modules
    )

    return inspect_library_requirements(
        content,
        flags,
    )


@pytest.mark.parametrize("module,flag", [
    ("MODULE_STREAMRELAY", "USE_LIBDVBCSA"),
    ("WITH_SIGNING", "USE_SSL"),
    ("WITH_SIGNING", "USE_LIBCRYPTO"),
    ("CARDREADER_STAPI", "USE_STAPI"),
    ("CARDREADER_STAPI5", "USE_STAPI5"),
])
def test_required_flags(module, flag):
    assert flag in inspect(module)["required_flags"]


@pytest.mark.parametrize("flag,library", [
    ("USE_SSL", "libssl"),
    ("USE_SSL", "libcrypto"),
    ("USE_LIBCRYPTO", "libcrypto"),
    ("USE_LIBUSB", "libusb-1.0"),
    ("USE_PCSC", "libpcsclite"),
    ("USE_LIBDVBCSA", "libdvbcsa"),
])
def test_external_libraries(flag, library):
    result = inspect(flags=[flag])
    assert library in result["external_libraries"]


@pytest.mark.parametrize("module,library", [
    ("MODULE_GBOX", "MINILZO"),
    ("WITH_COMPRESS_WEBIF", "MINILZO"),
    ("MODULE_CCCAM", "RC6"),
    ("MODULE_CCCAM", "SHA1"),
    ("MODULE_CCCAM", "IDEA"),
    ("READER_DRE", "DES"),
    ("MODULE_SCAM", "DES"),
    ("READER_VIACCESS", "DES"),
    ("READER_NAGRA", "DES"),
    ("READER_NAGRA_MERLIN", "DES"),
    ("READER_VIDEOGUARD", "DES"),
    ("READER_CONAX", "DES"),
    ("READER_TONGFANG", "DES"),
    ("READER_SECA", "IDEA"),
    ("READER_CRYPTOWORKS", "BIGNUM"),
    ("READER_NAGRA_MERLIN", "MDC2"),
    ("READER_NAGRA_MERLIN", "FAST_AES"),
    ("READER_NAGRA_MERLIN", "SHA256"),
    ("WITH_SIGNING", "SHA256"),
])
def test_internal_libraries(module, library):
    result = inspect(module)
    assert library in result["internal_libraries"]


def test_default_internal_aes():
    assert "AES" in inspect()["internal_libraries"]


@pytest.mark.parametrize("library", [
    "AES",
    "SHA1",
    "BIGNUM",
])
def test_crypto_replaces_internal_library(library):
    result = inspect(
        "MODULE_CCCAM",
        "READER_CONAX",
        flags=["USE_LIBCRYPTO"],
    )

    assert library not in result["internal_libraries"]


def test_ssl_requires_crypto():
    result = inspect(flags=["USE_SSL"])

    assert "USE_LIBCRYPTO" in result["required_flags"]
    assert "AES" not in result["internal_libraries"]


def test_streamrelay_library():
    result = inspect("MODULE_STREAMRELAY")
    assert "libdvbcsa" in result["external_libraries"]


def test_signing_libraries():
    result = inspect("WITH_SIGNING")

    assert result["external_libraries"] == [
        "libcrypto",
        "libssl",
    ]


@pytest.mark.parametrize("flag,module", [
    ("USE_LIBUSB", "CARDREADER_SMART"),
    ("USE_PCSC", "CARDREADER_PCSC"),
])
def test_derived_cardreaders(flag, module):
    result = inspect(flags=[flag])
    assert module in result["derived_modules"]


@pytest.mark.parametrize("flag,reader", [
    ("USE_AZBOX", "AZBOX"),
    ("USE_COOLAPI", "COOLAPI"),
    ("USE_SU980", "COOLAPI"),
    ("USE_COOLAPI2", "COOLAPI2"),
    ("USE_AMSMC", "AMSMC"),
])
def test_internal_cardreaders(flag, reader):
    result = inspect(
        "CARDREADER_INTERNAL",
        flags=[flag],
    )

    assert (
        "CARDREADER_INTERNAL_" + reader
    ) in result["derived_modules"]


def test_default_sci_reader():
    result = inspect("CARDREADER_INTERNAL")

    assert (
        "CARDREADER_INTERNAL_SCI"
        in result["derived_modules"]
    )


def test_internal_reader_disabled():
    result = inspect(flags=["USE_AZBOX"])

    assert (
        "CARDREADER_INTERNAL_AZBOX"
        not in result["derived_modules"]
    )


@pytest.mark.parametrize("module", [
    "READER_NAGRA",
    "READER_NAGRA_MERLIN",
])
def test_nagra_common(module):
    assert (
        "READER_NAGRA_COMMON"
        in inspect(module)["derived_modules"]
    )


def test_additional_flags():
    result = inspect(
        "MODULE_STREAMRELAY",
        flags=["USE_SSL"],
    )

    assert result["additional_flags"] == [
        "USE_LIBCRYPTO",
        "USE_LIBDVBCSA",
    ]


def test_existing_flag_not_additional():
    result = inspect(
        "MODULE_STREAMRELAY",
        flags=["USE_LIBDVBCSA"],
    )

    assert result["additional_flags"] == []


def test_flag_reason():
    result = inspect("MODULE_STREAMRELAY")

    assert result["flag_reasons"]["USE_LIBDVBCSA"] == [
        "MODULE_STREAMRELAY",
    ]


def test_disabled_module():
    result = inspect_library_requirements(
        "//#define MODULE_STREAMRELAY 1\n"
    )

    assert "libdvbcsa" not in result["external_libraries"]


def test_duplicate_flags():
    result = inspect(
        flags=["USE_SSL", "USE_SSL"]
    )

    assert result["configured_flags"] == ["USE_SSL"]


@pytest.mark.parametrize("flags", [
    None,
    "USE_SSL",
    {"USE_SSL": True},
    ["INVALID"],
    ["USE_SSL=1"],
    ["USE_SSL;command"],
    [True],
    ["USE_SSL"] * 513,
])
def test_invalid_flags(flags):
    with pytest.raises(ConfigEditorError):
        inspect(flags=flags)


def test_no_availability_claim():
    result = inspect("MODULE_STREAMRELAY")

    assert result["toolchain_verified"] is False
    assert result["library_availability_verified"] is False


def test_no_publication_claim():
    result = inspect()

    assert result["rules_complete"] is False
    assert result["workspace_modified"] is False


def test_no_preprocessor_claim():
    assert (
        inspect()["conditional_options_evaluated"]
        is False
    )
