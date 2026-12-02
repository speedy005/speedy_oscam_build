from dataclasses import replace
import hashlib
import tarfile

import pytest

from installer import release_archive as policy
from installer.release_archive import ReleaseArchiveError
from installer.release_manifest import (
    create_manifest,
    manifest_bytes,
)
from installer.release_verification import (
    ReleaseExpectation,
    ReleaseVerificationError,
    VerifiedRelease,
    validate_expectation,
    verify_manifest_document,
    verified_release,
)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def pack(root, archive):
    with tarfile.open(archive, "w:gz") as bundle:
        bundle.add(
            root,
            arcname=policy.RELEASE_ROOT,
        )

    return digest(archive.read_bytes())


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "release"
    root.mkdir()

    for name in policy.REQUIRED_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)

        path.write_bytes(
            b"0.1.0" + bytes([10])
            if name == "VERSION"
            else b"verified release content"
        )

    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    staging.chmod(0o700)

    manifest = create_manifest(root)
    raw = manifest_bytes(manifest)

    archive = tmp_path / "release.tar.gz"
    archive_digest = pack(root, archive)

    expectation = ReleaseExpectation(
        version="0.1.0",
        archive_sha256=archive_digest,
        manifest_sha256=digest(raw),
    )

    return root, archive, raw, expectation, staging


def test_complete_verification(release):
    root, archive, raw, expected, staging = release

    with verified_release(
        archive,
        raw,
        expected,
        staging_parent=staging,
    ) as result:

        assert isinstance(result, VerifiedRelease)
        assert result.manifest.version == "0.1.0"
        assert result.expectation == expected
        assert result.archive.sha256 == (
            expected.archive_sha256
        )
        assert result.root != root

        for record in result.manifest.files:
            assert digest(
                (result.root / record.path).read_bytes()
            ) == record.sha256

    assert list(staging.iterdir()) == []


def test_manifest_document(release):
    _, _, raw, expected, _ = release

    result = verify_manifest_document(raw, expected)

    assert result.version == expected.version


def test_uppercase_checksums(release):
    _, _, _, expected, _ = release

    upper = replace(
        expected,
        archive_sha256=expected.archive_sha256.upper(),
        manifest_sha256=expected.manifest_sha256.upper(),
    )

    assert validate_expectation(upper) == expected


@pytest.mark.parametrize(
    "version",
    ["", "invalid", "01.0.0", "1.0", None],
)
def test_invalid_expected_version(release, version):
    _, _, _, expected, _ = release

    with pytest.raises(ReleaseVerificationError):
        validate_expectation(
            replace(expected, version=version)
        )


@pytest.mark.parametrize(
    "field",
    ["archive_sha256", "manifest_sha256"],
)
@pytest.mark.parametrize(
    "value",
    ["", "invalid", "z" * 64, None],
)
def test_invalid_expected_digest(release, field, value):
    _, _, _, expected, _ = release

    with pytest.raises(ReleaseVerificationError):
        validate_expectation(
            replace(expected, **{field: value})
        )


def test_invalid_expectation_type():
    with pytest.raises(ReleaseVerificationError):
        validate_expectation(None)


def test_manifest_checksum_mismatch(release):
    _, archive, raw, expected, staging = release

    expected = replace(
        expected,
        manifest_sha256="0" * 64,
    )

    with pytest.raises(
        ReleaseVerificationError,
        match="Manifest SHA256 mismatch",
    ):
        with verified_release(
            archive,
            raw,
            expected,
            staging_parent=staging,
        ):
            pytest.fail("Invalid manifest accepted.")

    assert list(staging.iterdir()) == []


def test_archive_checksum_mismatch(release):
    _, archive, raw, expected, staging = release

    expected = replace(
        expected,
        archive_sha256="0" * 64,
    )

    with pytest.raises(ReleaseArchiveError):
        with verified_release(
            archive,
            raw,
            expected,
            staging_parent=staging,
        ):
            pytest.fail("Invalid archive accepted.")

    assert list(staging.iterdir()) == []


def test_expected_version_mismatch(release):
    _, archive, raw, expected, staging = release

    expected = replace(expected, version="0.2.0")

    with pytest.raises(
        ReleaseVerificationError,
        match="Manifest version mismatch",
    ):
        with verified_release(
            archive,
            raw,
            expected,
            staging_parent=staging,
        ):
            pytest.fail("Wrong version accepted.")

    assert list(staging.iterdir()) == []


@pytest.mark.parametrize(
    "operation",
    ["added", "removed", "changed", "same_size", "version"],
)
def test_archive_manifest_disagreement(release, operation):
    root, archive, raw, expected, staging = release

    if operation == "added":
        (root / "extra.py").write_bytes(b"unexpected")

    elif operation == "removed":
        optional = root / "optional.py"
        optional.write_bytes(b"optional")

        raw = manifest_bytes(create_manifest(root))

        expected = replace(
            expected,
            manifest_sha256=digest(raw),
        )

        optional.unlink()

    elif operation == "changed":
        (root / "app/main.py").write_bytes(
            b"modified"
        )

    elif operation == "same_size":
        path = root / "app/main.py"
        original = path.read_bytes()
        path.write_bytes(b"X" * len(original))

    else:
        (root / "VERSION").write_bytes(
            b"0.2.0" + bytes([10])
        )

    expected = replace(
        expected,
        archive_sha256=pack(root, archive),
    )

    with pytest.raises(ReleaseVerificationError):
        with verified_release(
            archive,
            raw,
            expected,
            staging_parent=staging,
        ):
            pytest.fail("Inconsistent release accepted.")

    assert list(staging.iterdir()) == []


@pytest.mark.parametrize(
    "raw",
    [b"", None, "invalid", b"invalid JSON"],
)
def test_invalid_manifest_document(release, raw):
    _, _, _, expected, _ = release

    if isinstance(raw, bytes):
        expected = replace(
            expected,
            manifest_sha256=digest(raw),
        )

    with pytest.raises(ReleaseVerificationError):
        verify_manifest_document(raw, expected)


def test_consumer_failure_cleanup(release):
    _, archive, raw, expected, staging = release

    with pytest.raises(RuntimeError):
        with verified_release(
            archive,
            raw,
            expected,
            staging_parent=staging,
        ):
            raise RuntimeError("Simulated consumer failure")

    assert list(staging.iterdir()) == []


def test_original_files_preserved(release):
    root, archive, raw, expected, staging = release

    original_archive = archive.read_bytes()
    original_manifest = create_manifest(root)

    with verified_release(
        archive,
        raw,
        expected,
        staging_parent=staging,
    ):
        pass

    assert archive.read_bytes() == original_archive
    assert create_manifest(root) == original_manifest


def test_existing_installation_preserved(release, tmp_path):
    _, archive, raw, expected, staging = release

    installed = tmp_path / "speedy_oscam_build"
    installed.mkdir()

    marker = installed / "VERSION"
    marker.write_bytes(b"existing installation")

    with verified_release(
        archive,
        raw,
        expected,
        staging_parent=staging,
    ):
        assert marker.read_bytes() == (
            b"existing installation"
        )

    assert marker.read_bytes() == (
        b"existing installation"
    )


def test_manifest_rejected_before_extraction(
    release, monkeypatch
):
    from installer import release_verification as module

    _, archive, raw, expected, staging = release

    def forbidden(*args, **kwargs):
        pytest.fail("Extraction started too early.")

    monkeypatch.setattr(
        module,
        "staged_release",
        forbidden,
    )

    with pytest.raises(ReleaseVerificationError):
        with verified_release(
            archive,
            raw + b"modified",
            expected,
            staging_parent=staging,
        ):
            pytest.fail("Invalid release accepted.")
