"""Local target release verification tests."""

from dataclasses import replace
import hashlib
import tarfile

import pytest

from installer.release_archive import REQUIRED_FILES

from installer.release_manifest import (
    create_manifest,
    manifest_bytes,
)

from installer.release_verification import (
    ReleaseExpectation,
    verified_release,
)

from updater.release_exchange_plan import (
    create_release_exchange_plan,
)

from updater.update_target_release import (
    UpdateTargetReleaseError,
    verify_update_target,
    reverify_update_target,
    require_target_exchange_authorization,
)

from tests.test_build_update_release_exchange_plan import (
    make_record,
)


@pytest.fixture
def target_fixture(tmp_path):
    old_root = tmp_path / "old"
    new_root = tmp_path / "new"
    staging = tmp_path / "staging"

    for root in (old_root, new_root, staging):
        root.mkdir(mode=0o700)

    for root, version in (
        (old_root, "1.0.0"),
        (new_root, "1.1.0"),
    ):
        for relative in REQUIRED_FILES:
            path = root / relative

            path.parent.mkdir(
                parents=True, exist_ok=True
            )

            path.write_bytes(
                (version + "\n").encode()
                if relative == "VERSION"
                else b"unchanged"
            )

    (old_root / "app/changed.py").write_bytes(b"old")
    (new_root / "app/changed.py").write_bytes(b"new")

    (old_root / "app/removed.py").write_bytes(b"remove")
    (new_root / "app/added.py").write_bytes(b"add")

    old = manifest_bytes(create_manifest(old_root))
    new = manifest_bytes(create_manifest(new_root))

    record = make_record(tmp_path, old, new)

    plan = create_release_exchange_plan(
        record, old, new
    )

    archive = tmp_path / "release.tar.gz"

    with tarfile.open(archive, "w:gz") as bundle:
        bundle.add(
            new_root,
            arcname="speedy_oscam_build",
        )

    expectation = ReleaseExpectation(
        version="1.1.0",
        archive_sha256=hashlib.sha256(
            archive.read_bytes()
        ).hexdigest(),
        manifest_sha256=hashlib.sha256(
            new
        ).hexdigest(),
    )

    with verified_release(
        archive,
        new,
        expectation,
        staging_parent=staging,
    ) as release:

        release.root.chmod(0o700)

        yield plan, record, old, new, release


def test_real_target_verification(target_fixture):
    result = verify_update_target(*target_fixture)

    plan, record, _, _, release = target_fixture

    assert result.transaction_id == record.transaction_id
    assert result.version == "1.1.0"
    assert result.target_root == release.root

    assert result.verified_files == len(
        release.manifest.files
    )

    assert result.incoming_files == 3
    assert result.incoming_bytes == plan.incoming_bytes

    assert result.target_files_verified is True
    assert result.manifest_binding_verified is True
    assert result.preparation_only is True

    for field in (
        "archive_reverified",
        "installed_files_verified",
        "backup_reverified",
        "runtime_reserved",
        "release_authentication_verified",
        "exchange_authorized",
        "exchange_performed",
        "network_performed",
        "production_authorized",
    ):
        assert getattr(result, field) is False


def test_target_reverification(target_fixture):
    evidence = verify_update_target(*target_fixture)

    assert reverify_update_target(
        evidence, *target_fixture
    ) == evidence


def test_verification_read_only(target_fixture):
    release = target_fixture[-1]

    def snapshot():
        return {
            path.relative_to(release.root): (
                path.read_bytes(),
                path.stat().st_mode,
                path.stat().st_ino,
                path.stat().st_mtime_ns,
            )
            for path in release.root.rglob("*")
            if path.is_file()
        }

    before = snapshot()

    verify_update_target(*target_fixture)

    assert snapshot() == before


@pytest.mark.parametrize(
    "relative",
    [
        "app/added.py",
        "app/changed.py",
        "app/main.py",
        "VERSION",
    ],
)
def test_modified_target_rejected(
    target_fixture, relative
):
    release = target_fixture[-1]

    (release.root / relative).write_bytes(b"modified")

    with pytest.raises(UpdateTargetReleaseError):
        verify_update_target(*target_fixture)


def test_missing_target_file(target_fixture):
    release = target_fixture[-1]

    (release.root / "app/added.py").unlink()

    with pytest.raises(UpdateTargetReleaseError):
        verify_update_target(*target_fixture)


def test_unexpected_target_file(target_fixture):
    release = target_fixture[-1]

    (release.root / "unexpected.py").write_bytes(b"x")

    with pytest.raises(UpdateTargetReleaseError):
        verify_update_target(*target_fixture)


def test_target_symlink_rejected(target_fixture):
    release = target_fixture[-1]

    path = release.root / "app/added.py"
    path.unlink()

    path.symlink_to(release.root / "app/main.py")

    with pytest.raises(UpdateTargetReleaseError):
        verify_update_target(*target_fixture)


def test_target_hardlink_rejected(target_fixture):
    release = target_fixture[-1]

    path = release.root / "app/added.py"

    (release.root / "alias.py").hardlink_to(path)

    with pytest.raises(UpdateTargetReleaseError):
        verify_update_target(*target_fixture)


@pytest.mark.parametrize("mode", [0o666, 0o4755, 0o2775])
def test_unsafe_file_permissions(target_fixture, mode):
    release = target_fixture[-1]
    path = release.root / "app/added.py"

    path.chmod(mode)

    with pytest.raises(UpdateTargetReleaseError):
        verify_update_target(*target_fixture)


def test_unsafe_directory_permissions(target_fixture):
    release = target_fixture[-1]

    (release.root / "app").chmod(0o777)

    with pytest.raises(UpdateTargetReleaseError):
        verify_update_target(*target_fixture)


def test_nonprivate_target_root(target_fixture):
    release = target_fixture[-1]

    release.root.chmod(0o755)

    with pytest.raises(UpdateTargetReleaseError):
        verify_update_target(*target_fixture)


def test_wrong_target_expectation(target_fixture):
    plan, record, old, new, release = target_fixture

    changed = replace(
        release,
        expectation=replace(
            release.expectation,
            manifest_sha256="f" * 64,
        ),
    )

    with pytest.raises(UpdateTargetReleaseError):
        verify_update_target(
            plan, record, old, new, changed
        )


def test_wrong_archive_evidence(target_fixture):
    plan, record, old, new, release = target_fixture

    changed = replace(
        release,
        archive=replace(
            release.archive,
            extracted_bytes=0,
        ),
    )

    with pytest.raises(UpdateTargetReleaseError):
        verify_update_target(
            plan, record, old, new, changed
        )


@pytest.mark.parametrize(
    "field",
    ["program_root", "runtime_root", "archive_root"],
)
def test_protected_root_overlap(target_fixture, field):
    _, record, old, new, release = target_fixture

    root = release.root

    if field == "program_root":
        # Preserve the required installation directory name.
        assert root.name == "speedy_oscam_build"

    changed = replace(
        record,
        **{field: str(root)},
    )

    plan = create_release_exchange_plan(
        changed, old, new
    )

    with pytest.raises(UpdateTargetReleaseError):
        verify_update_target(
            plan, changed, old, new, release
        )


def test_stale_target_evidence(target_fixture):
    evidence = verify_update_target(*target_fixture)

    release = target_fixture[-1]

    (release.root / "app/added.py").write_bytes(b"stale")

    with pytest.raises(UpdateTargetReleaseError):
        reverify_update_target(
            evidence, *target_fixture
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("verified_files", 999),
        ("incoming_bytes", 0),
        ("target_files_verified", 1),
        ("preparation_only", False),
        ("backup_reverified", True),
        ("runtime_reserved", True),
        ("exchange_authorized", True),
        ("exchange_performed", True),
        ("production_authorized", True),
    ],
)
def test_modified_evidence(
    target_fixture, field, value
):
    evidence = verify_update_target(*target_fixture)

    changed = replace(evidence, **{field: value})

    with pytest.raises(UpdateTargetReleaseError):
        reverify_update_target(
            changed, *target_fixture
        )


@pytest.mark.parametrize("authorized", [False, True])
def test_production_exchange_blocked(
    target_fixture, authorized
):
    evidence = verify_update_target(*target_fixture)

    changed = replace(
        evidence,
        exchange_authorized=authorized,
        production_authorized=authorized,
    )

    with pytest.raises(UpdateTargetReleaseError):
        require_target_exchange_authorization(changed)
