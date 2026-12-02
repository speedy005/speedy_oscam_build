import subprocess

import pytest

from app.services.build_info.automatic import (
    collect_build_metadata,
    extract_recipe_options,
    extract_optimization,
)
from app.services.build_info.settings import BuildInfoError
from app.services.patch_manager.marker import (
    AppliedPatch,
    PatchMarker,
)


COMMAND = [
    "make",
    "all",
    "CROSS=arm-linux-gnueabi-",
    "EXTRA_CC_OPTS=-O2 -pipe",
    "EXTRA_CFLAGS=-ggdb -ffunction-sections",
    "EXTRA_LDFLAGS=-Wl,--gc-sections",
    "USE_LIBUSB=1",
    "USE_SSL=1",
]


@pytest.fixture(autouse=True)
def prohibit_processes(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("External process forbidden")

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(subprocess, "Popen", fail)


def collect(**options):
    arguments = {
        "toolchain_id": "arm_7a",
        "command": COMMAND,
        "config_text": "#define WITH_ARM_NEON 1\n",
    }

    arguments.update(options)

    return collect_build_metadata(**arguments)


def test_toolchain():
    assert collect().toolchain == "arm_7a"


def test_compiler_flags():
    assert collect().compiler_flags == (
        "-O2 -pipe -ggdb -ffunction-sections"
    )


def test_optimization():
    assert collect().compiler_option == "-O2"


@pytest.mark.parametrize("flag", [
    "-O", "-O0", "-O1", "-O2", "-O3",
    "-Os", "-Oz", "-Og", "-Ofast",
])
def test_optimization_variants(flag):
    assert extract_optimization(
        f"-pipe {flag} -ggdb"
    ) == flag


def test_unknown_optimization():
    assert extract_optimization("-pipe") == ""


def test_conflicting_optimization():
    assert extract_optimization("-O2 -O3") == ""


def test_duplicate_optimization():
    assert extract_optimization("-O2 -O2") == "-O2"


def test_invalid_flags():
    with pytest.raises(BuildInfoError):
        extract_optimization('"unfinished')


def test_neon_enabled():
    assert collect().neon == "ja (konfiguriert)"


@pytest.mark.parametrize("config", [
    "",
    "#define WITH_ARM_NEON 0",
    "// #define WITH_ARM_NEON 1",
    "#undef WITH_ARM_NEON",
])
def test_neon_not_confirmed(config):
    assert collect(config_text=config).neon == ""


@pytest.mark.parametrize("enabled, expected", [
    (True, "ja (konfiguriert)"),
    (False, "nein (konfiguriert)"),
    (None, ""),
])
def test_compression(enabled, expected):
    assert collect(
        compression_enabled=enabled
    ).compression == expected


def test_invalid_compression():
    with pytest.raises(BuildInfoError):
        collect(compression_enabled="yes")


def test_applied_patches():
    marker = PatchMarker((
        AppliedPatch("oscam-emu.patch", "a" * 64),
        AppliedPatch("custom.patch", "b" * 64),
    ))

    assert collect(patch_marker=marker).patches == (
        "oscam-emu.patch",
        "custom.patch",
    )


def test_no_patch():
    assert collect().patches == ()


def test_invalid_patch_marker():
    with pytest.raises(BuildInfoError):
        collect(patch_marker="oscam-emu.patch")


def test_library_metadata():
    libraries = (
        "SSL_3.5.0",
        "LIB_USB_1.0.29",
    )

    assert collect(libraries=libraries).libraries == libraries


def test_no_invented_libraries():
    assert collect().libraries == ()


def test_build_author():
    assert collect(
        build_text="Custom author"
    ).build_text == "Custom author"


def test_linker_flags():
    assert (
        "Linker-Flags",
        "-Wl,--gc-sections",
    ) in collect().extra_lines


def test_compiler_prefix():
    assert (
        "Compiler-Praefix",
        "arm-linux-gnueabi-",
    ) in collect().extra_lines


def test_use_flags():
    assert (
        "Build-Optionen",
        "USE_LIBUSB USE_SSL",
    ) in collect().extra_lines


def test_missing_flags():
    result = collect(command=["make", "all"])

    assert result.compiler_flags == ""
    assert result.compiler_option == ""


@pytest.mark.parametrize("command", [
    None,
    [],
    "make all",
    ["gcc"],
    ["make", None],
    ["make", "BAD-KEY=value"],
    ["make", "CROSS=a", "CROSS=b"],
])
def test_invalid_recipe(command):
    with pytest.raises(BuildInfoError):
        extract_recipe_options(command)


def test_identical_recipe_variables():
    assert extract_recipe_options([
        "make", "USE_SSL=1", "USE_SSL=1",
    ]) == {"USE_SSL": "1"}


@pytest.mark.parametrize("toolchain", [
    None, "", " ", "test\n",
])
def test_invalid_toolchain(toolchain):
    with pytest.raises(BuildInfoError):
        collect(toolchain_id=toolchain)


@pytest.mark.parametrize("config", [
    None, b"test", "test\x00",
])
def test_invalid_configuration(config):
    with pytest.raises(BuildInfoError):
        collect(config_text=config)


def test_recipe_unchanged():
    original = COMMAND.copy()

    collect()

    assert COMMAND == original
