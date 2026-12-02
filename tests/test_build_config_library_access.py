"""Offline integration tests for protected library inventory."""

from contextlib import contextmanager
from pathlib import Path

import pytest

from app.services.build_engine import (
    config_library_access as service,
)

from app.services.build_engine.config_toolchain import (
    inspect_recipe_context,
)


COMMAND = [
    "make",
    "all",
    "CROSS=arm-linux-gnueabihf-",
    "CROSS_DIR=/example/bin/",
    "USE_SSL=1",
]

LIBRARIES = {
    "external_libraries": ["libssl", "libcrypto"],
}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "sysroot"
    root.mkdir()

    events = []
    calls = []

    @contextmanager
    def guard(path):
        events.append("locked")
        try:
            yield path
        finally:
            events.append("released")

    def inventory(sysroot, required, **options):
        assert events[-1] == "locked"

        calls.append((sysroot, required, options))

        return {
            "status": "inspected",
            "records": [],
            "link_verified": False,
        }

    monkeypatch.setattr(
        service,
        "toolchain_build_access",
        guard,
    )

    monkeypatch.setattr(
        service,
        "create_build_recipe",
        lambda _: COMMAND,
    )

    monkeypatch.setattr(
        service,
        "prebuild_layout_options",
        lambda *_: {
            "sysroot": root,
            "include_dirs": ("usr/include",),
            "pkgconfig_dirs": ("usr/lib/pkgconfig",),
        },
    )

    monkeypatch.setattr(
        service,
        "multiarch_directories",
        lambda *_: (
            ("usr/lib/arm-linux-gnueabihf",),
            (),
            (),
        ),
    )

    monkeypatch.setattr(
        service,
        "inspect_required_libraries",
        inventory,
    )

    context = inspect_recipe_context(
        "example-arm",
        COMMAND,
    )

    return context, root, events, calls


def inspect(setup):
    return service.inspect_studio_library_inventory(
        setup[0],
        LIBRARIES,
    )


def test_inventory_integrated(setup):
    result = inspect(setup)

    assert result["status"] == "inspected"


def test_lock_scope(setup):
    inspect(setup)

    assert setup[2] == ["locked", "released"]


def test_sysroot_forwarded(setup):
    inspect(setup)

    assert setup[3][0][0] == setup[1]


def test_required_libraries_forwarded(setup):
    inspect(setup)

    assert setup[3][0][1] == [
        "libssl",
        "libcrypto",
    ]


def test_target_forwarded(setup):
    inspect(setup)

    target = setup[3][0][2]["target"]

    assert target["machine"] == 40
    assert target["bits"] == 32
    assert target["flags"] == 0x400


def test_multiarch_first(setup):
    inspect(setup)

    directories = setup[3][0][2]["library_dirs"]

    assert directories[0] == (
        "usr/lib/arm-linux-gnueabihf"
    )


def test_default_directories_preserved(setup):
    inspect(setup)

    assert "usr/lib" in (
        setup[3][0][2]["library_dirs"]
    )


def test_include_directories(setup):
    inspect(setup)

    assert setup[3][0][2]["include_dirs"] == (
        "usr/include",
    )


def test_pkgconfig_directories(setup):
    inspect(setup)

    assert setup[3][0][2]["pkgconfig_dirs"] == (
        "usr/lib/pkgconfig",
    )


def test_recipe_checksum(setup):
    result = inspect(setup)

    assert (
        result["recipe_sha256"]
        == setup[0]["recipe_sha256"]
    )


def test_unresolved_profile(setup):
    setup[0]["profile_resolved"] = False

    result = inspect(setup)

    assert result["status"] == "unavailable"
    assert setup[2] == []
    assert setup[3] == []


def test_missing_sysroot(setup, monkeypatch):
    monkeypatch.setattr(
        service,
        "prebuild_layout_options",
        lambda *_: {},
    )

    result = inspect(setup)

    assert result["status"] == "unavailable"
    assert setup[3] == []
    assert setup[2][-1] == "released"


def test_changed_recipe(setup, monkeypatch):
    monkeypatch.setattr(
        service,
        "create_build_recipe",
        lambda _: COMMAND + ["USE_LIBUSB=1"],
    )

    result = inspect(setup)

    assert result["status"] == "unavailable"
    assert "changed" in result["reason"]
    assert setup[3] == []


def test_recipe_changed_during_scan(setup, monkeypatch):
    commands = iter([
        COMMAND,
        COMMAND + ["USE_LIBUSB=1"],
    ])

    monkeypatch.setattr(
        service,
        "create_build_recipe",
        lambda _: next(commands),
    )

    result = inspect(setup)

    assert result["status"] == "unavailable"
    assert "during inspection" in result["reason"]
    assert setup[2][-1] == "released"


def test_maintenance_busy(setup, monkeypatch):
    @contextmanager
    def blocked(_):
        raise service.ToolchainBuildAccessError(
            "Maintenance active."
        )
        yield

    monkeypatch.setattr(
        service,
        "toolchain_build_access",
        blocked,
    )

    result = inspect(setup)

    assert result["status"] == "unavailable"
    assert setup[3] == []


def test_read_error_releases_lock(setup, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("Read failed.")

    monkeypatch.setattr(
        service,
        "inspect_required_libraries",
        fail,
    )

    assert inspect(setup)["status"] == "unavailable"
    assert setup[2][-1] == "released"


def test_unavailable_is_not_missing(setup):
    setup[0]["profile_resolved"] = False

    result = inspect(setup)

    assert len(result["records"]) == 2

    assert all(
        item["status"] == "unavailable"
        for item in result["records"]
    )


def test_no_host_fallback(setup):
    setup[0]["profile_resolved"] = False

    result = inspect(setup)

    assert result["host_fallback"] is False
    assert result["compiler_executed"] is False
    assert result["link_verified"] is False
    assert result["abi_verified"] is False


def test_native_without_dedicated_sysroot(
    setup,
    monkeypatch,
):
    context = inspect_recipe_context(
        "native",
        COMMAND,
    )

    monkeypatch.setattr(
        service,
        "prebuild_layout_options",
        lambda *_: {},
    )

    result = service.inspect_studio_library_inventory(
        context,
        LIBRARIES,
    )

    assert result["status"] == "unavailable"
    assert setup[2] == []
    assert setup[3] == []


ROOT = Path("app/frontend")

JS = (
    ROOT / "js/configuration-studio.js"
).read_text(encoding="utf-8")

CSS = (
    ROOT / "css/configuration-studio.css"
).read_text(encoding="utf-8")

STUDIO = Path(
    "app/services/build_engine/config_studio.py"
).read_text(encoding="utf-8")


def test_backend_inspection_wired():
    assert (
        "toolchain,\n        libraries,"
        in STUDIO
    )


def test_backend_preview_wired():
    assert (
        "toolchain,\n        candidate_libraries,"
        in STUDIO
    )


def test_frontend_inventory_renderer():
    assert "function renderLibraryInventory(data)" in JS


def test_frontend_inspection_inventory():
    assert (
        "data.libraries.inventory = data.library_inventory;"
        in JS
    )


def test_frontend_preview_inventory():
    assert (
        "result.candidate_libraries.inventory ="
        in JS
    )


def test_frontend_safe_rendering():
    assert "innerHTML" not in JS
    assert "insertAdjacentHTML" not in JS


def test_inventory_status_styles():
    for status in (
        "detected",
        "not_found",
        "architecture_mismatch",
        "review_required",
        "unavailable",
    ):
        assert ".cs-status-" + status in CSS


def test_no_link_verification_claim():
    assert "Link compatibility not verified." in JS
