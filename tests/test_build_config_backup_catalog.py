"""Offline tests for verified configuration backup catalogs."""

import pytest

from app.services.build_engine import (
    config_backup_catalog as catalog,
)

from app.services.build_engine.config_backup import (
    save_config_backup,
)

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)


BUILD_ID = "a" * 32
OTHER_ID = "b" * 32

HEADER = "#define WEBIF 1\n"
SCRIPT = "#!/bin/sh\n"


def save(root, build_id=BUILD_ID, header=HEADER):
    return save_config_backup(
        root,
        build_id,
        header,
        SCRIPT,
    )


def test_missing_directory(tmp_path):
    root = tmp_path / "missing"

    result = catalog.list_configuration_backups(
        root, BUILD_ID
    )

    assert result["count"] == 0
    assert result["successful"] is True
    assert not root.exists()


def test_empty_directory(tmp_path):
    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    assert result["backups"] == []
    assert result["invalid_count"] == 0


def test_verified_backup(tmp_path):
    saved = save(tmp_path)

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    assert result["count"] == 1

    record = result["backups"][0]

    assert record["verified"] is True
    assert record["backup_id"] == saved["backup_id"]
    assert record["build_id"] == BUILD_ID

    assert record["config_sha256"] == (
        saved["config_h_sha256"]
    )


def test_build_isolation(tmp_path):
    save(tmp_path)
    save(tmp_path, OTHER_ID)

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    assert result["count"] == 1
    assert result["backups"][0]["build_id"] == BUILD_ID


def test_multiple_backups(tmp_path):
    save(tmp_path)
    save(tmp_path, header="//#define WEBIF 1\n")

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    assert result["count"] == 2


def test_duplicate_backup(tmp_path):
    first = save(tmp_path)
    second = save(tmp_path)

    assert first["backup_id"] == second["backup_id"]

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    assert result["count"] == 1


def test_corrupt_backup(tmp_path):
    saved = save(tmp_path)

    path = tmp_path / (
        saved["backup_id"] + ".json"
    )

    path.write_text("invalid JSON")

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    assert result["count"] == 0
    assert result["invalid_count"] == 1


def test_symlink_backup(tmp_path):
    target = tmp_path / "target"
    target.write_text("not a backup")

    link = tmp_path / ("f" * 64 + ".json")
    link.symlink_to(target)

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    assert result["count"] == 0
    assert result["invalid_count"] == 1


def test_directory_disguised_as_backup(tmp_path):
    (tmp_path / ("f" * 64 + ".json")).mkdir()

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    assert result["count"] == 0
    assert result["invalid_count"] == 1


def test_unrelated_files_ignored(tmp_path):
    (tmp_path / "notes.txt").write_text("notes")
    (tmp_path / "invalid.json").write_text("{}")

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    assert result["count"] == 0
    assert result["invalid_count"] == 0


def test_no_source_content_exposed(tmp_path):
    save(tmp_path)

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    record = result["backups"][0]

    assert "config_h" not in record
    assert "config_sh" not in record
    assert "path" not in record


def test_read_only_catalog(tmp_path):
    saved = save(tmp_path)

    path = tmp_path / (
        saved["backup_id"] + ".json"
    )

    original = path.read_bytes()

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    assert path.read_bytes() == original
    assert result["workspace_modified"] is False
    assert result["restore_supported"] is False


@pytest.mark.parametrize("value", [
    "",
    "../backup",
    "a" * 31,
    "a" * 33,
    "G" * 32,
    None,
])
def test_invalid_build_id(tmp_path, value):
    with pytest.raises(ConfigEditorError):
        catalog.list_configuration_backups(
            tmp_path, value
        )


def test_scan_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(
        catalog,
        "MAX_CATALOG_ENTRIES",
        1,
    )

    (tmp_path / "one.txt").touch()
    (tmp_path / "two.txt").touch()

    with pytest.raises(
        ConfigEditorError,
        match="scan limit",
    ):
        catalog.list_configuration_backups(
            tmp_path, BUILD_ID
        )


def test_newest_first(tmp_path):
    save(tmp_path)
    save(tmp_path, header="//#define WEBIF 1\n")

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    timestamps = [
        item["modified_at_ns"]
        for item in result["backups"]
    ]

    assert timestamps == sorted(
        timestamps,
        reverse=True,
    )


def test_invalid_backup_does_not_hide_valid(tmp_path):
    save(tmp_path)

    (tmp_path / ("f" * 64 + ".json")).write_text(
        "corrupt"
    )

    result = catalog.list_configuration_backups(
        tmp_path, BUILD_ID
    )

    assert result["count"] == 1
    assert result["invalid_count"] == 1
