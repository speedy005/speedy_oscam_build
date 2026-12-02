from pathlib import Path
import subprocess

import pytest

from app.services.build_info.nitro_log_parser import (
    parse_nitro_build_log,
)
from app.services.build_info.settings import BuildInfoError


FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "nitro_build_vuplus4k.log"
)


@pytest.fixture(autouse=True)
def prohibit_processes(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("External process forbidden")

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(subprocess, "Popen", fail)


@pytest.fixture
def report():
    return parse_nitro_build_log(
        FIXTURE.read_text(encoding="utf-8")
    )


def test_version(report):
    assert report.version == "2.26.11-11991-802"


def test_commit(report):
    assert report.commit == "efe064ec"


def test_target(report):
    assert report.target.startswith(
        "armv7a-vuplus4k-linux-gnueabihf"
    )


def test_build_date(report):
    assert report.build_date == "19.11.2026 20:13:05"


def test_compiler(report):
    assert report.compiler_version == "13.2.0"


def test_target_openssl(report):
    assert report.target_openssl == "3.6.5"


def test_signing_openssl(report):
    assert report.signing_openssl == "3.5.5"


def test_openssl_versions_separate(report):
    assert report.target_openssl != report.signing_openssl


def test_compiler_flags(report):
    assert report.compiler_flags == (
        "-O2 -ggdb -pipe -ffunction-sections "
        "-fdata-sections -fomit-frame-pointer "
        "-fno-schedule-insns"
    )


def test_cflags(report):
    assert "-mfpu=neon" in report.settings["CFLAGS"]


def test_linker_flags(report):
    assert report.settings["LDFLAGS"] == (
        "-Wl,--gc-sections"
    )


def test_linker_libraries(report):
    assert report.linker_libraries == (
        "ssl", "crypto", "usb-1.0",
        "pcsclite", "dvbcsa", "pthread", "dl",
    )


def test_neon(report):
    assert report.neon_configured


def test_emu(report):
    assert "WITH_EMU" in report.addons


def test_webif(report):
    assert "WEBIF" in report.addons


def test_protocols(report):
    assert "STREAMRELAY" in (
        report.configuration["Protocols"]
    )


def test_readers(report):
    assert "NAGRA" in report.configuration["Readers"]


def test_cardreaders(report):
    assert "PCSC" in report.configuration["CardRdrs"]


def test_duration(report):
    assert report.duration_seconds == 98


def test_signatures(report):
    assert report.verified_signatures == 2


def test_debug_deleted(report):
    assert report.debug_deleted


def test_wiki_update(report):
    assert report.wiki_update_reported


def test_archive(report):
    assert len(report.archives) == 1
    assert report.archives[0].endswith(".tar.gz")


def test_compiled_files(report):
    assert report.compiled_files == (
        "module-webif.c",
        "oscam-signing.c",
        "oscam.c",
    )


@pytest.mark.parametrize("phase", [
    "HOSTCC", "GEN", "WIKI",
    "CC", "LINK", "SIGN", "STRIP",
])
def test_build_phases(report, phase):
    assert any(
        name == phase
        for name, _ in report.phases
    )


def test_empty_log():
    report = parse_nitro_build_log("")

    assert report.version == ""
    assert report.duration_seconds is None
    assert report.verified_signatures == 0
    assert report.archives == ()


def test_partial_log():
    report = parse_nitro_build_log("CC oscam.c\n")

    assert report.compiled_files == ("oscam.c",)
    assert report.duration_seconds is None


def test_ansi_colors():
    report = parse_nitro_build_log(
        "\x1b[32mCC oscam.c\x1b[0m\n"
    )

    assert report.compiled_files == ("oscam.c",)


def test_crlf():
    report = parse_nitro_build_log(
        "CC oscam.c\r\nSTRIP oscam\r\n"
    )

    assert len(report.phases) == 2


@pytest.mark.parametrize("text, seconds", [
    ("| TIME > [ 38 secs ]", 38),
    ("| TIME > [ 2 min(s) ]", 120),
    ("| TIME > [ 1 min(s) 38 secs ]", 98),
    ("| TIME > [ 1 hour(s) 2 min(s) 3 secs ]", 3723),
])
def test_time_formats(text, seconds):
    assert parse_nitro_build_log(
        text
    ).duration_seconds == seconds


@pytest.mark.parametrize("value", [
    None, b"log", 123, "test\x00",
])
def test_invalid_log(value):
    with pytest.raises(BuildInfoError):
        parse_nitro_build_log(value)


def test_conflicting_settings():
    with pytest.raises(BuildInfoError):
        parse_nitro_build_log(
            "| CC_OPTS = -O2\n"
            "| CC_OPTS = -O3\n"
        )


def test_multiple_builds():
    text = FIXTURE.read_text(encoding="utf-8")

    with pytest.raises(BuildInfoError):
        parse_nitro_build_log(text + "\n" + text)


def test_failed_signature():
    report = parse_nitro_build_log(
        "SIGN Verification failed\n"
    )

    assert report.verified_signatures == 0


def test_archive_not_confirmed():
    report = parse_nitro_build_log(
        "oscam.tar.gz\n"
    )

    assert report.archives == ()


def test_unknown_library_versions():
    report = parse_nitro_build_log(
        "| LIBS = -lusb-1.0 -lpcsclite\n"
    )

    assert report.target_openssl == ""
    assert report.signing_openssl == ""


def test_no_neon():
    assert not parse_nitro_build_log(
        "| Addons : WEBIF\n"
    ).neon_configured


def test_config_section_header():
    report = parse_nitro_build_log(
        "| Config:\n"
        "| Config : build/arm/config.mak\n"
    )

    assert report.configuration["Config"] == (
        "build/arm/config.mak"
    )


def test_conflicting_config_paths():
    with pytest.raises(BuildInfoError):
        parse_nitro_build_log(
            "| Config : build/arm/config.mak\n"
            "| Config : build/mips/config.mak\n"
        )
