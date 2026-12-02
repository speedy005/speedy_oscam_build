import subprocess

import pytest

from app.services.library_manager.sysroot import (
    discover_sysroot,
    SysrootError,
)


TARGET = "armv7a-vuplus4k-linux-gnueabihf"


@pytest.fixture(autouse=True)
def prohibit_processes(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("External process forbidden")

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(subprocess, "Popen", fail)


@pytest.fixture
def toolchain(tmp_path):
    root = tmp_path / "vuplus4k_armv7a_ok"
    sysroot = root / TARGET / "sysroot"

    for relative in (
        "lib",
        "usr/lib",
        "usr/include",
        "usr/lib/pkgconfig",
    ):
        (sysroot / relative).mkdir(
            parents=True,
            exist_ok=True,
        )

    (root / "bin").mkdir()

    return root, sysroot


def test_original_nitro_layout(toolchain):
    root, sysroot = toolchain
    result = discover_sysroot(root)

    assert result.sysroot == sysroot
    assert result.detection == "automatic"


def test_configured_sysroot(toolchain):
    root, sysroot = toolchain

    result = discover_sysroot(
        root,
        configured_sysroot=f"{TARGET}/sysroot",
    )

    assert result.sysroot == sysroot
    assert result.detection == "configured"


def test_include_directories(toolchain):
    root, sysroot = toolchain

    assert discover_sysroot(
        root
    ).include_dirs == (
        sysroot / "usr/include",
    )


def test_library_directories(toolchain):
    root, sysroot = toolchain

    assert discover_sysroot(
        root
    ).library_dirs == (
        sysroot / "usr/lib",
        sysroot / "lib",
    )


def test_pkgconfig_directories(toolchain):
    root, sysroot = toolchain

    assert discover_sysroot(
        root
    ).pkgconfig_dirs == (
        sysroot / "usr/lib/pkgconfig",
    )


def test_direct_sysroot(tmp_path):
    sysroot = tmp_path / "sysroot"
    sysroot.mkdir()

    assert discover_sysroot(
        tmp_path
    ).sysroot == sysroot


def test_no_sysroot(tmp_path):
    with pytest.raises(SysrootError):
        discover_sysroot(tmp_path)


def test_multiple_sysroots(toolchain):
    root, _ = toolchain
    (root / "sysroot").mkdir()

    with pytest.raises(SysrootError):
        discover_sysroot(root)


def test_config_resolves_ambiguity(toolchain):
    root, sysroot = toolchain
    (root / "sysroot").mkdir()

    assert discover_sysroot(
        root,
        configured_sysroot=f"{TARGET}/sysroot",
    ).sysroot == sysroot


@pytest.mark.parametrize("value", [
    "/usr",
    "/",
    "../outside",
    "target/../../outside",
    "missing",
    "bad\x00path",
    None,
    123,
])
def test_invalid_configured_path(toolchain, value):
    root, _ = toolchain

    with pytest.raises(SysrootError):
        discover_sysroot(
            root,
            configured_sysroot=value,
        )


def test_missing_root(tmp_path):
    with pytest.raises(SysrootError):
        discover_sysroot(tmp_path / "missing")


def test_file_as_root(tmp_path):
    file = tmp_path / "file"
    file.write_text("test")

    with pytest.raises(SysrootError):
        discover_sysroot(file)


def test_host_root_rejected():
    with pytest.raises(SysrootError):
        discover_sysroot("/")


def test_external_sysroot_link(tmp_path):
    root = tmp_path / "toolchain"
    root.mkdir()

    outside = tmp_path / "outside"
    outside.mkdir()

    (root / "sysroot").symlink_to(
        outside,
        target_is_directory=True,
    )

    with pytest.raises(SysrootError):
        discover_sysroot(root)


def test_external_library_link(toolchain, tmp_path):
    root, sysroot = toolchain

    outside = tmp_path / "outside"
    outside.mkdir()

    (sysroot / "lib64").symlink_to(
        outside,
        target_is_directory=True,
    )

    with pytest.raises(SysrootError):
        discover_sysroot(root)


def test_internal_library_link(toolchain):
    root, sysroot = toolchain

    (sysroot / "lib64").symlink_to(
        "lib",
        target_is_directory=True,
    )

    result = discover_sysroot(root)

    assert result.library_dirs.count(
        sysroot / "lib"
    ) == 1


def test_symlink_toolchain_root(toolchain, tmp_path):
    root, _ = toolchain

    link = tmp_path / "linked-toolchain"
    link.symlink_to(
        root,
        target_is_directory=True,
    )

    with pytest.raises(SysrootError):
        discover_sysroot(link)


@pytest.mark.parametrize("relative", [
    "lib64",
    "usr/lib64",
    "lib32",
    "usr/lib32",
])
def test_alternative_library_dirs(
    toolchain, relative
):
    root, sysroot = toolchain

    directory = sysroot / relative
    directory.mkdir(parents=True)

    assert directory in discover_sysroot(
        root
    ).library_dirs


@pytest.mark.parametrize("relative", [
    "usr/share/pkgconfig",
    "usr/lib64/pkgconfig",
    "lib64/pkgconfig",
    "lib/pkgconfig",
])
def test_alternative_pkgconfig_dirs(
    toolchain, relative
):
    root, sysroot = toolchain

    directory = sysroot / relative
    directory.mkdir(parents=True)

    assert directory in discover_sysroot(
        root
    ).pkgconfig_dirs


def test_host_environment_ignored(
    toolchain, monkeypatch
):
    root, sysroot = toolchain

    monkeypatch.setenv(
        "PKG_CONFIG_PATH",
        "/usr/lib/pkgconfig",
    )

    assert discover_sysroot(
        root
    ).pkgconfig_dirs == (
        sysroot / "usr/lib/pkgconfig",
    )


def test_read_only(toolchain):
    root, _ = toolchain

    before = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*")
    )

    discover_sysroot(root)

    after = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*")
    )

    assert before == after
