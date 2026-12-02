import hashlib
import io
import tarfile
from pathlib import Path

import pytest

from installer import release_archive as policy
from installer import release_extraction as module
from installer.release_archive import ReleaseArchiveError
from installer.release_extraction import staged_release


@pytest.fixture
def staging(tmp_path):
    path = tmp_path / "private-staging"
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


def make_release(tmp_path, extra=None):
    path = tmp_path / "release.tar.gz"

    with tarfile.open(path, "w:gz") as bundle:
        for name in sorted(policy.REQUIRED_FILES):
            content = (
                b"0.1.0" + bytes([10])
                if name == "VERSION"
                else b"verified content"
            )

            member = tarfile.TarInfo(
                policy.RELEASE_ROOT + "/" + name
            )

            member.size = len(content)
            member.mode = 0o644

            bundle.addfile(member, io.BytesIO(content))

        if extra is not None:
            name, kind = extra
            member = tarfile.TarInfo(name)
            member.type = kind

            if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                member.linkname = "/outside"

            bundle.addfile(member)

    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_valid_extraction(tmp_path, staging):
    archive, digest = make_release(tmp_path)

    with staged_release(
        archive, digest, staging_parent=staging
    ) as (root, report):
        assert root.is_dir()
        assert report.sha256 == digest
        assert set(report.files) == policy.REQUIRED_FILES

        for name in report.files:
            assert (root / name).is_file()

    assert not root.exists()


def test_file_content(tmp_path, staging):
    archive, digest = make_release(tmp_path)

    with staged_release(
        archive, digest, staging_parent=staging
    ) as (root, _):
        assert (root / "VERSION").read_bytes() == (
            b"0.1.0" + bytes([10])
        )


def test_private_file_permissions(tmp_path, staging):
    archive, digest = make_release(tmp_path)

    with staged_release(
        archive, digest, staging_parent=staging
    ) as (root, _):
        assert (root / "VERSION").stat().st_mode & 0o777 == 0o600


def test_launcher_permissions(tmp_path, staging):
    archive, digest = make_release(tmp_path)

    with staged_release(
        archive, digest, staging_parent=staging
    ) as (root, _):
        assert (root / "start.sh").stat().st_mode & 0o777 == 0o700


def test_cleanup_after_consumer_error(tmp_path, staging):
    archive, digest = make_release(tmp_path)

    with pytest.raises(RuntimeError):
        with staged_release(
            archive, digest, staging_parent=staging
        ):
            raise RuntimeError("Simulated consumer failure")

    assert list(staging.iterdir()) == []


def test_checksum_failure_cleanup(tmp_path, staging):
    archive, _ = make_release(tmp_path)

    with pytest.raises(ReleaseArchiveError):
        with staged_release(
            archive, "0" * 64, staging_parent=staging
        ):
            pytest.fail("Invalid archive accepted.")

    assert list(staging.iterdir()) == []


def test_original_archive_preserved(tmp_path, staging):
    archive, digest = make_release(tmp_path)
    original = archive.read_bytes()

    with staged_release(
        archive, digest, staging_parent=staging
    ):
        pass

    assert archive.read_bytes() == original


def test_existing_installation_preserved(tmp_path, staging):
    existing = tmp_path / policy.RELEASE_ROOT
    existing.mkdir()

    marker = existing / "VERSION"
    marker.write_text("existing")

    archive, digest = make_release(tmp_path)

    with staged_release(
        archive, digest, staging_parent=staging
    ):
        assert marker.read_text() == "existing"

    assert marker.read_text() == "existing"


@pytest.mark.parametrize(
    "name, kind",
    [
        ("../outside", tarfile.REGTYPE),
        ("/absolute", tarfile.REGTYPE),
        ("speedy_oscam_build/../outside", tarfile.REGTYPE),
        ("speedy_oscam_build/app/link", tarfile.SYMTYPE),
        ("speedy_oscam_build/app/link", tarfile.LNKTYPE),
        ("speedy_oscam_build/app/pipe", tarfile.FIFOTYPE),
        ("speedy_oscam_build/.env", tarfile.REGTYPE),
        ("speedy_oscam_build/VERSION", tarfile.REGTYPE),
    ],
)
def test_unsafe_archive_cleanup(
    tmp_path, staging, name, kind
):
    archive, digest = make_release(
        tmp_path, extra=(name, kind)
    )

    with pytest.raises(ReleaseArchiveError):
        with staged_release(
            archive, digest, staging_parent=staging
        ):
            pytest.fail("Unsafe archive accepted.")

    assert list(staging.iterdir()) == []
    assert not (tmp_path / "outside").exists()


@pytest.mark.parametrize("mode", [0o755, 0o777, 0o750])
def test_unsafe_staging_permissions(
    tmp_path, staging, mode
):
    archive, digest = make_release(tmp_path)
    staging.chmod(mode)

    with pytest.raises(ReleaseArchiveError):
        with staged_release(
            archive, digest, staging_parent=staging
        ):
            pytest.fail("Unsafe staging accepted.")


def test_staging_symlink_rejected(tmp_path, staging):
    archive, digest = make_release(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(staging)

    with pytest.raises(ReleaseArchiveError):
        with staged_release(
            archive, digest, staging_parent=alias
        ):
            pytest.fail("Staging symlink accepted.")


def test_relative_staging_rejected(tmp_path):
    archive, digest = make_release(tmp_path)

    with pytest.raises(ReleaseArchiveError):
        with staged_release(
            archive, digest,
            staging_parent=Path("relative"),
        ):
            pytest.fail("Relative staging accepted.")


def test_missing_staging_rejected(tmp_path):
    archive, digest = make_release(tmp_path)

    with pytest.raises(ReleaseArchiveError):
        with staged_release(
            archive, digest,
            staging_parent=tmp_path / "missing",
        ):
            pytest.fail("Missing staging accepted.")


def test_archive_symlink_rejected(tmp_path, staging):
    archive, digest = make_release(tmp_path)
    alias = tmp_path / "archive-alias"
    alias.symlink_to(archive)

    with pytest.raises(ReleaseArchiveError):
        with staged_release(
            alias, digest, staging_parent=staging
        ):
            pytest.fail("Archive symlink accepted.")

    assert list(staging.iterdir()) == []


def test_extraction_failure_cleanup(
    tmp_path, staging, monkeypatch
):
    archive, digest = make_release(tmp_path)

    def fail(*args):
        raise OSError("Simulated write failure")

    monkeypatch.setattr(
        module, "_extract_verified", fail
    )

    with pytest.raises(ReleaseArchiveError):
        with staged_release(
            archive, digest, staging_parent=staging
        ):
            pytest.fail("Failed extraction accepted.")

    assert list(staging.iterdir()) == []


def test_inventory_failure_cleanup(
    tmp_path, staging, monkeypatch
):
    archive, digest = make_release(tmp_path)
    original = module._extract_verified

    def add_unexpected(snapshot, destination, report):
        original(snapshot, destination, report)
        (destination / "unexpected").write_bytes(b"test")

    monkeypatch.setattr(
        module, "_extract_verified", add_unexpected
    )

    with pytest.raises(ReleaseArchiveError):
        with staged_release(
            archive, digest, staging_parent=staging
        ):
            pytest.fail("Unexpected file accepted.")

    assert list(staging.iterdir()) == []


def test_explicit_directory(tmp_path, staging):
    archive, digest = make_release(
        tmp_path,
        extra=(
            "speedy_oscam_build/empty",
            tarfile.DIRTYPE,
        ),
    )

    with staged_release(
        archive, digest, staging_parent=staging
    ) as (root, _):
        assert (root / "empty").is_dir()
