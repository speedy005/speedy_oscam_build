"""Offline tests for configured prebuild target layouts."""

import pytest

from app.services.build_engine import (
    target_layout as service,
)

from tests.test_build_branding_hook import (
    environment,
)


@pytest.mark.parametrize(
    "prefix,triplet",
    [
        ("arm-linux-gnueabihf-",
         "arm-linux-gnueabihf"),
        ("armv7a-vuplus4k-linux-gnueabihf-",
         "arm-linux-gnueabihf"),
        ("arm-linux-gnueabi-",
         "arm-linux-gnueabi"),
        ("armeb-linux-gnueabihf-",
         "armeb-linux-gnueabihf"),
        ("aarch64-linux-gnu-",
         "aarch64-linux-gnu"),
        ("aarch64_be-linux-gnu-",
         "aarch64_be-linux-gnu"),
        ("mips-linux-gnu-",
         "mips-linux-gnu"),
        ("mipsel-linux-gnu-",
         "mipsel-linux-gnu"),
        ("powerpc-linux-gnu-",
         "powerpc-linux-gnu"),
        ("powerpc64-linux-gnu-",
         "powerpc64-linux-gnu"),
        ("powerpc64le-linux-gnu-",
         "powerpc64le-linux-gnu"),
        ("sh4-linux-gnu-",
         "sh4-linux-gnu"),
        ("i686-linux-gnu-",
         "i386-linux-gnu"),
        ("x86_64-linux-gnu-",
         "x86_64-linux-gnu"),
        ("riscv64-linux-gnu-",
         "riscv64-linux-gnu"),
    ],
)
def test_configured_target(
    tmp_path, prefix, triplet
):
    target = service.configured_target(
        ["make", "all", f"CROSS={prefix}"]
    )

    assert target is not None

    pc = f"usr/lib/{triplet}/pkgconfig"
    inc = f"usr/include/{triplet}"

    for relative in (pc, inc):
        (tmp_path / relative).mkdir(
            parents=True
        )

    _, pcs, includes = (
        service.multiarch_directories(
            tmp_path, target
        )
    )

    assert pcs == (pc,)
    assert includes == (inc,)


@pytest.mark.parametrize(
    "command",
    [
        ["make", "all"],
        ["CROSS="],
        ["CROSS=unknown-linux-gnu-"],
        ["CROSS=arm-linux-gnu-"],
        ["CROSS=arm-linux-musleabihf-"],
        ["CROSS=mips64-linux-gnuabi64-"],
        [
            "CROSS=arm-linux-gnueabi-",
            "CROSS=arm-linux-gnueabihf-",
        ],
        ["CROSS=../../arm-linux-gnueabi-"],
    ],
)
def test_unknown_target(command):
    assert service.configured_target(
        command
    ) is None


@pytest.fixture
def sysroot(tmp_path, monkeypatch):
    toolchains = tmp_path / "toolchains"
    root = toolchains / "test-arm" / "sysroot"

    root.mkdir(parents=True)

    monkeypatch.setattr(
        service.config,
        "TOOLCHAIN_DIR",
        toolchains,
    )

    monkeypatch.setattr(
        service.config,
        "NATIVE_LIBRARY_SYSROOT",
        "",
    )

    return root


def test_native_without_sysroot(sysroot):
    assert service.prebuild_layout_options(
        "native", ["make", "all"]
    ) == {}


def test_native_configured(
    sysroot, monkeypatch
):
    monkeypatch.setattr(
        service.config,
        "NATIVE_LIBRARY_SYSROOT",
        str(sysroot),
    )

    result = service.prebuild_layout_options(
        "native", ["make", "all"]
    )

    assert result["sysroot"] == sysroot


@pytest.mark.parametrize(
    "configured",
    [
        "/",
        "/usr",
        "/usr/lib",
        "/lib",
        "/lib64",
        "/etc",
        "relative/sysroot",
    ],
)
def test_unsafe_native_root(
    sysroot, monkeypatch, configured
):
    monkeypatch.setattr(
        service.config,
        "NATIVE_LIBRARY_SYSROOT",
        configured,
    )

    with pytest.raises((ValueError, OSError)):
        service.prebuild_layout_options(
            "native", ["make", "all"]
        )


def test_foreign_multiarch_ignored(sysroot):
    correct = (
        "usr/lib/arm-linux-gnueabihf/pkgconfig"
    )

    foreign = (
        "usr/lib/x86_64-linux-gnu/pkgconfig"
    )

    for relative in (correct, foreign):
        (sysroot / relative).mkdir(
            parents=True
        )

    result = service.prebuild_layout_options(
        "test-arm",
        ["CROSS=arm-linux-gnueabihf-"],
    )

    assert correct in result["pkgconfig_dirs"]
    assert foreign not in result["pkgconfig_dirs"]


def test_cross_ignores_native_setting(
    sysroot, monkeypatch
):
    monkeypatch.setattr(
        service.config,
        "NATIVE_LIBRARY_SYSROOT",
        "/",
    )

    result = service.prebuild_layout_options(
        "test-arm",
        ["CROSS=arm-linux-gnueabihf-"],
    )

    assert result["sysroot"] == sysroot


def test_hook_multiarch(environment, sysroot):
    from app.services.build_engine import (
        branding_hook,
    )

    environment.session["toolchain"] = "test-arm"

    pc = "usr/lib/arm-linux-gnueabihf/pkgconfig"

    (sysroot / pc).mkdir(parents=True)

    branding_hook.apply_prebuild_branding(
        environment.coordinator,
        "a" * 32,
        [
            "make",
            "all",
            "CROSS=arm-linux-gnueabihf-",
        ],
    )

    options = environment.prepare.call_args.kwargs

    assert options["sysroot"] == sysroot
    assert pc in options["pkgconfig_dirs"]


def test_hook_native(
    environment, sysroot, monkeypatch
):
    from app.services.build_engine import (
        branding_hook,
    )

    monkeypatch.setattr(
        service.config,
        "NATIVE_LIBRARY_SYSROOT",
        str(sysroot),
    )

    branding_hook.apply_prebuild_branding(
        environment.coordinator,
        "a" * 32,
        ["make", "all"],
    )

    assert environment.prepare.call_args.kwargs[
        "sysroot"
    ] == sysroot
