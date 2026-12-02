"""Offline tests for configuration backups."""

import json
import os

import pytest

from app.services.build_engine.config_editor import (
    ConfigEditorError,
    MAX_CONFIG_BYTES,
)

from app.services.build_engine.config_backup import (
    make_backup,
    save_config_backup,
    load_config_backup,
    verify_backup,
    MAX_BACKUP_BYTES,
)


BUILD_ID = "a" * 32

HEADER = (
    "#define WEBIF 1\n"
    "//#define WITH_EMU 1\n"
)

SCRIPT = (
    'addons="WEBIF WITH_EMU"\n'
    'protocols=""\n'
    'readers=""\n'
    'card_readers=""\n'
)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "configuration-backups"


def save(root, header=HEADER, script=SCRIPT, build_id=BUILD_ID):
    return save_config_backup(
        root,
        build_id,
        header,
        script,
    )


def test_create_backup(root):
    result = save(root)

    assert result["verified"] is True
    assert result["reused"] is False
    assert len(result["backup_id"]) == 64


def test_backup_file_exists(root):
    result = save(root)

    assert (
        root / f'{result["backup_id"]}.json'
    ).is_file()


def test_load_backup(root):
    result = save(root)

    data = load_config_backup(
        root,
        result["backup_id"],
    )

    assert data["config_h"] == HEADER
    assert data["config_sh"] == SCRIPT


def test_build_identity(root):
    result = save(root)

    assert result["build_id"] == BUILD_ID


def test_identical_backup_reused(root):
    first = save(root)
    second = save(root)

    assert second["reused"] is True
    assert first["backup_id"] == second["backup_id"]


def test_no_duplicate_files(root):
    save(root)
    save(root)

    assert len(list(root.iterdir())) == 1


def test_changed_header_new_backup(root):
    first = save(root)
    second = save(root, header=HEADER + "\n")

    assert first["backup_id"] != second["backup_id"]


def test_changed_script_new_backup(root):
    first = save(root)
    second = save(root, script=SCRIPT + "\n")

    assert first["backup_id"] != second["backup_id"]


def test_different_build_new_backup(root):
    first = save(root)
    second = save(root, build_id="b" * 32)

    assert first["backup_id"] != second["backup_id"]


def test_workspace_not_modified(root):
    assert save(root)["workspace_modified"] is False


def test_crlf_preserved(root):
    header = HEADER.replace("\n", "\r\n")
    result = save(root, header=header)

    data = load_config_backup(
        root,
        result["backup_id"],
    )

    assert data["config_h"] == header


@pytest.mark.parametrize("build_id", [
    "",
    "../workspace",
    "A" * 32,
    "a" * 31,
    None,
])
def test_invalid_build_id(root, build_id):
    with pytest.raises(ConfigEditorError):
        save(root, build_id=build_id)


@pytest.mark.parametrize("backup_id", [
    "",
    "../backup",
    "A" * 64,
    "a" * 63,
    None,
])
def test_invalid_backup_id(root, backup_id):
    with pytest.raises(ConfigEditorError):
        load_config_backup(root, backup_id)


@pytest.mark.parametrize("field", [
    "config_h",
    "config_sh",
    "config_h_sha256",
    "config_sh_sha256",
    "build_id",
])
def test_tampered_backup(root, field):
    result = save(root)
    backup_id = result["backup_id"]

    path = root / f"{backup_id}.json"
    data = json.loads(path.read_text())
    data[field] = "b" * 32

    path.write_text(json.dumps(data))

    with pytest.raises(ConfigEditorError):
        load_config_backup(root, backup_id)


def test_corrupt_backup_not_overwritten(root):
    result = save(root)
    path = root / f'{result["backup_id"]}.json'

    path.write_text("corrupted")

    with pytest.raises(ConfigEditorError):
        save(root)

    assert path.read_text() == "corrupted"


def test_symlink_directory(root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()

    root.symlink_to(
        outside,
        target_is_directory=True,
    )

    with pytest.raises(ConfigEditorError):
        save(root)

    assert not list(outside.iterdir())


def test_symlink_backup(root, tmp_path):
    result = save(root)
    path = root / f'{result["backup_id"]}.json'

    outside = tmp_path / "external.json"
    outside.write_bytes(path.read_bytes())

    path.unlink()
    path.symlink_to(outside)

    with pytest.raises(OSError):
        load_config_backup(
            root,
            result["backup_id"],
        )


def test_hardlink_backup(root, tmp_path):
    result = save(root)
    path = root / f'{result["backup_id"]}.json'

    os.link(path, tmp_path / "linked.json")

    with pytest.raises(ConfigEditorError):
        load_config_backup(
            root,
            result["backup_id"],
        )


def test_directory_as_backup(root):
    root.mkdir()
    backup_id = "a" * 64

    (root / f"{backup_id}.json").mkdir()

    with pytest.raises(ConfigEditorError):
        load_config_backup(root, backup_id)


def test_fifo_backup(root):
    root.mkdir()
    backup_id = "a" * 64

    os.mkfifo(root / f"{backup_id}.json")

    with pytest.raises(ConfigEditorError):
        load_config_backup(root, backup_id)


def test_oversized_configuration(root):
    with pytest.raises(ConfigEditorError):
        save(
            root,
            header="x" * (MAX_CONFIG_BYTES + 1),
        )


def test_oversized_backup(root):
    root.mkdir()
    backup_id = "a" * 64

    with (root / f"{backup_id}.json").open("wb") as stream:
        stream.truncate(MAX_BACKUP_BYTES + 1)

    with pytest.raises(ConfigEditorError):
        load_config_backup(root, backup_id)


def test_nul_rejected(root):
    with pytest.raises(ConfigEditorError):
        save(root, header="invalid\x00")


def test_missing_backup(root):
    root.mkdir()

    with pytest.raises(FileNotFoundError):
        load_config_backup(root, "a" * 64)


@pytest.mark.parametrize("version", [
    0,
    2,
    True,
    "1",
])
def test_invalid_schema_version(version):
    data = make_backup(BUILD_ID, HEADER, SCRIPT)
    data["schema_version"] = version

    with pytest.raises(ConfigEditorError):
        verify_backup(data, "a" * 64)


def test_unknown_fields():
    data = make_backup(BUILD_ID, HEADER, SCRIPT)
    data["unexpected"] = True

    with pytest.raises(ConfigEditorError):
        verify_backup(data, "a" * 64)


def test_missing_fields():
    data = make_backup(BUILD_ID, HEADER, SCRIPT)
    del data["config_sh"]

    with pytest.raises(ConfigEditorError):
        verify_backup(data, "a" * 64)


def test_temporary_files_removed(root):
    save(root)
    save(root)

    assert not list(root.glob(".config-backup-*"))
