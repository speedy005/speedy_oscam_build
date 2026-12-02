"""Combined update preflight regression."""

from dataclasses import replace
import hashlib

import pytest

from installer.release_archive import REQUIRED_FILES

from installer.release_manifest import (
    create_manifest,
    manifest_bytes,
    parse_manifest,
    FileRecord,
)

from updater.release_identity import ReleaseIdentity

from updater.release_manifest_binding import (
    ReleaseManifestBindingError,
)

from updater.update_preflight import (
    PRODUCTION_BLOCKERS,
    UpdatePreflightError,
    inspect_update_preflight,
    require_update_authorization,
)


def digest(content):
    return hashlib.sha256(content).hexdigest()


def identity(version, commit, document):
    return ReleaseIdentity(
        version=version,
        tag="v" + version,
        commit_sha=commit * 40,
        manifest_sha256=digest(document),
    )


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / "speedy_oscam_build"
    root.mkdir(mode=0o700)

    paths = set(REQUIRED_FILES)
    paths.add("app/preflight_fixture.py")

    for relative in sorted(paths):
        path = root / relative

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        path.write_bytes(
            b"1.0.0\n"
            if relative == "VERSION"
            else relative.encode("utf-8")
        )

    old = create_manifest(root)
    old_document = manifest_bytes(old)

    new_content = b"1.1.0\n"

    new_files = tuple(
        replace(
            item,
            size=len(new_content),
            sha256=digest(new_content),
        )
        if item.path == "VERSION"
        else item
        for item in old.files
    )

    extra = b"new release file"

    new = replace(
        old,
        version="1.1.0",
        files=new_files + (
            FileRecord(
                "app/preflight_new.py",
                len(extra),
                digest(extra),
            ),
        ),
    )

    new_document = manifest_bytes(new)

    return (
        root,
        identity(
            "1.0.0", "a", old_document
        ),
        old_document,
        identity(
            "1.1.0", "b", new_document
        ),
        new_document,
    )


def inspect(installation, **kwargs):
    result = inspect_update_preflight(
        *installation,
        **kwargs,
    )

    for field in (
        "release_authentication_verified",
        "installation_receipt_verified",
        "environment_verified",
        "runtime_reserved",
        "runtime_idle_verified",
        "backup_verified",
        "rollback_verified",
        "network_performed",
        "download_performed",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ):
        assert getattr(result, field) is False

    return result


def test_valid_static_preflight(installation):
    result = inspect(installation)

    assert result.status == "verification_required"
    assert result.reason == (
        "static_update_preflight_verified"
    )

    assert result.update_candidate is True
    assert result.static_preflight_verified is True
    assert result.manifest_binding_verified is True
    assert result.expected_files_verified is True
    assert result.program_inventory_verified is True

    assert result.blockers == PRODUCTION_BLOCKERS

    assert result.comparison.comparison.added_count == 1
    assert result.comparison.comparison.modified_count == 1

    with pytest.raises(UpdatePreflightError):
        require_update_authorization(result)


def test_no_update_skips_inventory(
    installation, monkeypatch
):
    from updater import update_preflight

    root, old, document, _, _ = installation

    def forbidden(*args, **kwargs):
        pytest.fail("Inventory must not be inspected.")

    monkeypatch.setattr(
        update_preflight,
        "inspect_installed_inventory",
        forbidden,
    )

    result = inspect(
        (root, old, document, old, document)
    )

    assert result.status == "up_to_date"
    assert result.inventory is None
    assert result.update_candidate is False
    assert result.static_preflight_verified is False


def test_older_release(installation):
    root, old, old_doc, new, new_doc = installation

    result = inspect(
        (root, new, new_doc, old, old_doc)
    )

    assert result.status == "older_release"
    assert result.inventory is None
    assert result.update_candidate is False


def test_release_conflict(installation):
    root, old, document, _, _ = installation

    conflict = replace(
        old,
        commit_sha="c" * 40,
    )

    result = inspect(
        (root, old, document, conflict, document)
    )

    assert result.status == "blocked"
    assert result.reason == "release_conflict"
    assert result.inventory is None


def test_wrong_manifest_binding(installation):
    root, old, old_doc, new, new_doc = installation

    with pytest.raises(ReleaseManifestBindingError):
        inspect(
            (
                root,
                old,
                old_doc,
                replace(
                    new,
                    manifest_sha256="f" * 64,
                ),
                new_doc,
            )
        )


@pytest.mark.parametrize(
    "damage,reason",
    [
        (
            "modified",
            "release_integrity_not_verified",
        ),
        (
            "unexpected_file",
            "unexpected_program_entries",
        ),
        (
            "unexpected_directory",
            "unexpected_program_entries",
        ),
        (
            "symlink",
            "unsafe_program_entries",
        ),
    ],
)
def test_blocked_local_inventory(
    installation, damage, reason
):
    root = installation[0]

    if damage == "modified":
        (root / "app/preflight_fixture.py").write_bytes(
            b"modified"
        )

    elif damage == "unexpected_file":
        (root / "unexpected.py").write_bytes(
            b"preserve"
        )

    elif damage == "unexpected_directory":
        (root / "unexpected").mkdir()

    else:
        (root / "unexpected").symlink_to(
            root / "VERSION"
        )

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == reason
    assert result.static_preflight_verified is False
    assert result.blockers == (reason,)


def test_missing_file_requires_repair(installation):
    root = installation[0]

    (root / "app/preflight_fixture.py").unlink()

    result = inspect(installation)

    assert result.status == "repair_required"
    assert result.reason == "missing_release_files"
    assert result.static_preflight_verified is False


def test_cache_blocks_static_preflight(installation):
    root = installation[0]

    cache = root / "app/__pycache__"
    cache.mkdir()

    path = (
        cache
        / "preflight_fixture.cpython-314.pyc"
    )

    path.write_bytes(b"unverified")

    result = inspect(installation)

    assert result.status == "verification_required"
    assert result.reason == (
        "program_inventory_not_verified"
    )

    assert result.static_preflight_verified is False
    assert path.read_bytes() == b"unverified"


@pytest.mark.parametrize(
    "relative",
    [".venv", "backups"],
)
def test_separate_roots_preserved(
    installation, relative
):
    root = installation[0]

    directory = root / relative
    directory.mkdir()

    path = directory / "preserve.txt"
    path.write_bytes(b"preserve")

    result = inspect(installation)

    assert result.static_preflight_verified is True
    assert result.environment_verified is False
    assert result.backup_verified is False
    assert path.read_bytes() == b"preserve"


@pytest.mark.parametrize(
    "field",
    [
        "update_authorized",
        "update_performed",
        "production_authorized",
        "release_authentication_verified",
    ],
)
def test_invalid_inventory_evidence(
    installation, monkeypatch, field
):
    from updater import update_preflight

    original = (
        update_preflight.inspect_installed_inventory
    )

    def forged(*args, **kwargs):
        return replace(
            original(*args, **kwargs),
            **{field: True},
        )

    monkeypatch.setattr(
        update_preflight,
        "inspect_installed_inventory",
        forged,
    )

    with pytest.raises(
        UpdatePreflightError,
        match="Invalid installed inventory evidence",
    ):
        inspect(installation)


@pytest.mark.parametrize(
    "field",
    [
        "expected_files_verified",
        "installed_version_verified",
        "program_inventory_verified",
    ],
)
def test_incomplete_inventory_evidence(
    installation, monkeypatch, field
):
    from updater import update_preflight

    original = (
        update_preflight.inspect_installed_inventory
    )

    def incomplete(*args, **kwargs):
        return replace(
            original(*args, **kwargs),
            **{field: False},
        )

    monkeypatch.setattr(
        update_preflight,
        "inspect_installed_inventory",
        incomplete,
    )

    result = inspect(installation)

    assert result.static_preflight_verified is False
    assert result.reason == (
        "program_inventory_not_verified"
    )


@pytest.mark.parametrize(
    "channel",
    ["stable", "preview"],
)
def test_release_channel(installation, channel):
    result = inspect(
        installation,
        channel=channel,
    )

    assert result.status == "verification_required"
    assert result.update_candidate is True
    assert result.static_preflight_verified is True
    assert result.blockers == PRODUCTION_BLOCKERS

    with pytest.raises(UpdatePreflightError):
        require_update_authorization(result)


@pytest.mark.parametrize(
    "version",
    [
        "1.1.0a1",
        "1.1.0b1",
        "1.1.0rc1",
    ],
)
def test_prerelease_manifest_rejected(
    installation, version
):
    from installer.release_manifest import ManifestError

    manifest = parse_manifest(installation[4])

    content = version.encode("ascii") + b"\n"

    files = tuple(
        replace(
            item,
            size=len(content),
            sha256=digest(content),
        )
        if item.path == "VERSION"
        else item
        for item in manifest.files
    )

    with pytest.raises(
        ManifestError,
        match="Invalid release version",
    ):
        manifest_bytes(
            replace(
                manifest,
                version=version,
                files=files,
            )
        )


@pytest.mark.parametrize(
    "version",
    [
        "1.1.0a1",
        "1.1.0b1",
        "1.1.0rc1",
    ],
)
@pytest.mark.parametrize(
    "channel,expected_status",
    [
        ("stable", "prerelease_excluded"),
        ("preview", "update_available"),
    ],
)
def test_prerelease_identity_detection(
    version, channel, expected_status
):
    from updater.release_identity import (
        compare_release_identities,
    )

    installed = ReleaseIdentity(
        version="1.0.0",
        tag="v1.0.0",
        commit_sha="a" * 40,
        manifest_sha256="a" * 64,
    )

    available = ReleaseIdentity(
        version=version,
        tag="v" + version,
        commit_sha="b" * 40,
        manifest_sha256="b" * 64,
    )

    result = compare_release_identities(
        installed,
        available,
        channel=channel,
    )

    assert result.status == expected_status

    assert result.update_authorized is False
    assert result.update_performed is False
    assert result.production_authorized is False
    assert result.release_authentication_verified is False
    assert result.network_performed is False
    assert result.download_performed is False


@pytest.mark.parametrize(
    "value",
    [None, {}, True],
)
def test_invalid_authorization_input(value):
    with pytest.raises(UpdatePreflightError):
        require_update_authorization(value)


def test_forged_production_authorization_blocked(
    installation,
):
    result = inspect(installation)

    forged = replace(
        result,
        blockers=(),
        release_authentication_verified=True,
        installation_receipt_verified=True,
        environment_verified=True,
        runtime_reserved=True,
        runtime_idle_verified=True,
        backup_verified=True,
        rollback_verified=True,
        update_authorized=True,
        production_authorized=True,
    )

    with pytest.raises(
        UpdatePreflightError,
        match="Production update capability unavailable",
    ):
        require_update_authorization(forged)


def test_read_only_preflight(installation):
    root = installation[0]

    def snapshot():
        return {
            path.relative_to(root).as_posix(): (
                path.read_bytes(),
                path.stat().st_mode,
                path.stat().st_mtime_ns,
            )
            for path in root.rglob("*")
            if path.is_file()
        }

    before = snapshot()

    inspect(installation)

    assert snapshot() == before
