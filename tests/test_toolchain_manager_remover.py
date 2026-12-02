"""Safety tests for toolchain removal."""

import pytest

from app.services.toolchain_manager import remover


@pytest.fixture
def isolated_toolchains(tmp_path, monkeypatch):
    root = tmp_path / "toolchains"
    root.mkdir()

    monkeypatch.setattr(remover, "TOOLCHAIN_DIR", root)
    monkeypatch.setattr(
        remover,
        "list_toolchains",
        lambda: [
            {"id": "test_arm"},
            {"id": "test_mips"},
        ],
    )

    return root


def test_confirmation_required(isolated_toolchains):
    target = isolated_toolchains / "test_arm"
    target.mkdir()

    with pytest.raises(ValueError, match="bestätigt"):
        remover.remove_toolchain("test_arm")

    assert target.is_dir()


def test_unknown_toolchain_rejected(isolated_toolchains):
    with pytest.raises(ValueError, match="Unbekannte"):
        remover.remove_toolchain("unknown", confirmed=True)


def test_native_toolchain_protected(isolated_toolchains):
    with pytest.raises(ValueError, match="native"):
        remover.remove_toolchain("native", confirmed=True)


@pytest.mark.parametrize(
    "toolchain_id",
    ["../test_arm", "/tmp/test_arm", ".", "..", ""],
)
def test_invalid_ids_rejected(isolated_toolchains, toolchain_id):
    with pytest.raises(ValueError):
        remover.remove_toolchain(toolchain_id, confirmed=True)


def test_missing_toolchain(isolated_toolchains):
    result = remover.remove_toolchain("test_arm", confirmed=True)

    assert result == {
        "toolchain_id": "test_arm",
        "removed": False,
        "reason": "not_installed",
    }


def test_remove_installed_toolchain(isolated_toolchains):
    target = isolated_toolchains / "test_arm"
    target.mkdir()
    (target / "example.txt").write_text("test", encoding="utf-8")

    result = remover.remove_toolchain("test_arm", confirmed=True)

    assert result["removed"] is True
    assert not target.exists()
    assert isolated_toolchains.is_dir()


def test_target_symlink_rejected(isolated_toolchains, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep", encoding="utf-8")

    (isolated_toolchains / "test_arm").symlink_to(
        outside,
        target_is_directory=True,
    )

    with pytest.raises(ValueError, match="Symlink"):
        remover.remove_toolchain("test_arm", confirmed=True)

    assert marker.read_text(encoding="utf-8") == "keep"


def test_root_symlink_rejected(tmp_path, monkeypatch):
    real_root = tmp_path / "real"
    real_root.mkdir()

    linked_root = tmp_path / "linked"
    linked_root.symlink_to(real_root, target_is_directory=True)

    monkeypatch.setattr(remover, "TOOLCHAIN_DIR", linked_root)
    monkeypatch.setattr(
        remover,
        "list_toolchains",
        lambda: [{"id": "test_arm"}],
    )

    with pytest.raises(ValueError, match="Stammverzeichnis"):
        remover.remove_toolchain("test_arm", confirmed=True)


def test_non_directory_target_rejected(isolated_toolchains):
    (isolated_toolchains / "test_arm").write_text(
        "not a directory",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="kein Verzeichnis"):
        remover.remove_toolchain("test_arm", confirmed=True)
