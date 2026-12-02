from hashlib import sha256
import json
import pytest

from app.services.build_info.settings import BuildInfoError
from app.services.build_info.backup import create_branding_backup
from app.services.build_info.backup_bundle import (
    BrandingBackupBundle,
    restore_bundle,
)
from app.services.build_info.backup_storage import (
    save_bundle,
    load_bundle,
    bundle_id,
    serialize_bundle,
)


IDENTITY = {
    "source_id": "speedy005",
    "revision": "test-revision",
}


@pytest.fixture
def bundle():
    return BrandingBackupBundle(
        **IDENTITY,
        backups=(
            create_branding_backup(
                "oscam.c",
                b"original C\n",
                b"branded C\n",
            ),
            create_branding_backup(
                "webif/status/status.html",
                b"original HTML\n",
                b"branded HTML\n",
            ),
        ),
    )


def test_save(tmp_path, bundle):
    identifier = save_bundle(tmp_path, bundle)

    assert len(identifier) == 64
    assert (tmp_path / (identifier + ".json")).is_file()


def test_load(tmp_path, bundle):
    identifier = save_bundle(tmp_path, bundle)

    assert load_bundle(
        tmp_path, identifier, **IDENTITY
    ) == bundle


def test_deterministic_id(bundle):
    assert bundle_id(bundle) == bundle_id(bundle)


def test_checksum(bundle):
    assert bundle_id(bundle) == sha256(
        serialize_bundle(bundle)
    ).hexdigest()


def test_repeated_save(tmp_path, bundle):
    first = save_bundle(tmp_path, bundle)
    second = save_bundle(tmp_path, bundle)

    assert first == second
    assert len(list(tmp_path.iterdir())) == 1


def test_restore_loaded_bundle(tmp_path, bundle):
    identifier = save_bundle(tmp_path, bundle)

    loaded = load_bundle(
        tmp_path, identifier, **IDENTITY
    )

    result = restore_bundle(
        loaded,
        {
            "oscam.c": b"branded C\n",
            "webif/status/status.html": b"branded HTML\n",
        },
        **IDENTITY,
    )

    assert result["oscam.c"] == b"original C\n"
    assert result["webif/status/status.html"] == b"original HTML\n"


def test_wrong_revision(tmp_path, bundle):
    identifier = save_bundle(tmp_path, bundle)

    with pytest.raises(BuildInfoError):
        load_bundle(
            tmp_path,
            identifier,
            source_id="speedy005",
            revision="wrong",
        )


def test_wrong_source(tmp_path, bundle):
    identifier = save_bundle(tmp_path, bundle)

    with pytest.raises(BuildInfoError):
        load_bundle(
            tmp_path,
            identifier,
            source_id="wrong",
            revision="test-revision",
        )


def test_corrupted_backup(tmp_path, bundle):
    identifier = save_bundle(tmp_path, bundle)

    path = tmp_path / (identifier + ".json")
    path.write_bytes(b"corrupted")

    with pytest.raises(BuildInfoError):
        load_bundle(
            tmp_path, identifier, **IDENTITY
        )


def test_corrupted_backup_not_overwritten(tmp_path, bundle):
    identifier = save_bundle(tmp_path, bundle)

    path = tmp_path / (identifier + ".json")
    path.write_bytes(b"corrupted")

    with pytest.raises(BuildInfoError):
        save_bundle(tmp_path, bundle)

    assert path.read_bytes() == b"corrupted"


def test_missing_backup(tmp_path):
    with pytest.raises(BuildInfoError):
        load_bundle(
            tmp_path, "a" * 64, **IDENTITY
        )


@pytest.mark.parametrize("identifier", [
    None, "", "../backup", "/tmp/backup",
    "A" * 64, "a" * 63, "a" * 65,
])
def test_invalid_id(tmp_path, identifier):
    with pytest.raises(BuildInfoError):
        load_bundle(
            tmp_path, identifier, **IDENTITY
        )


def test_symlink_directory(tmp_path, bundle):
    directory = tmp_path / "real"
    directory.mkdir()

    link = tmp_path / "link"
    link.symlink_to(directory, target_is_directory=True)

    with pytest.raises(BuildInfoError):
        save_bundle(link, bundle)

    assert not list(directory.iterdir())


def test_symlink_backup(tmp_path, bundle):
    target = tmp_path / "target"
    target.write_bytes(serialize_bundle(bundle))

    identifier = bundle_id(bundle)

    (tmp_path / (identifier + ".json")).symlink_to(target)

    with pytest.raises(BuildInfoError):
        load_bundle(
            tmp_path, identifier, **IDENTITY
        )


def test_missing_directory(tmp_path, bundle):
    with pytest.raises(BuildInfoError):
        save_bundle(tmp_path / "missing", bundle)


def test_no_temporary_files(tmp_path, bundle):
    save_bundle(tmp_path, bundle)

    assert not list(tmp_path.glob("*.tmp"))


def test_invalid_bundle(tmp_path):
    with pytest.raises(BuildInfoError):
        save_bundle(tmp_path, None)


def test_duplicate_json_keys(tmp_path):
    data = b'{"version":1,"version":1}'
    identifier = sha256(data).hexdigest()

    (tmp_path / (identifier + ".json")).write_bytes(data)

    with pytest.raises(BuildInfoError):
        load_bundle(
            tmp_path, identifier, **IDENTITY
        )


def test_invalid_json(tmp_path):
    data = b"not json"
    identifier = sha256(data).hexdigest()

    (tmp_path / (identifier + ".json")).write_bytes(data)

    with pytest.raises(BuildInfoError):
        load_bundle(
            tmp_path, identifier, **IDENTITY
        )


def test_invalid_structure(tmp_path):
    data = json.dumps({"version": 1}).encode()
    identifier = sha256(data).hexdigest()

    (tmp_path / (identifier + ".json")).write_bytes(data)

    with pytest.raises(BuildInfoError):
        load_bundle(
            tmp_path, identifier, **IDENTITY
        )


def test_hardlinked_backup(tmp_path, bundle):
    import os

    identifier = save_bundle(tmp_path, bundle)
    path = tmp_path / (identifier + ".json")

    os.link(path, tmp_path / "second-link")

    with pytest.raises(BuildInfoError):
        load_bundle(
            tmp_path, identifier, **IDENTITY
        )
