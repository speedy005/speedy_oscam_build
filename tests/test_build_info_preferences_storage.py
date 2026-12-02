from dataclasses import replace
import json
import os

import pytest

from app.services.build_info.settings import (
    BrandingSettings,
    BuildInfoError,
)
from app.services.build_info.preferences import (
    BrandingPreferences,
    BrandingTiming,
)
from app.services.build_info import preferences_storage as storage


def test_missing_preferences(tmp_path):
    assert storage.load_preferences(
        tmp_path
    ) == BrandingPreferences()


def test_defaults_do_not_create_file(tmp_path):
    storage.load_preferences(tmp_path)

    assert not list(tmp_path.iterdir())


def test_save_preferences(tmp_path):
    storage.save_preferences(
        tmp_path, BrandingPreferences()
    )

    assert (
        tmp_path / storage.PREFERENCES_FILE
    ).is_file()


def test_roundtrip(tmp_path):
    original = BrandingPreferences()

    storage.save_preferences(tmp_path, original)

    assert storage.load_preferences(
        tmp_path
    ) == original


def test_custom_preferences(tmp_path):
    original = BrandingPreferences(
        branding=BrandingSettings(
            camname="My OSCam",
            c_build="Custom author",
            html_build="- Custom build",
        ),
        timing=BrandingTiming.AFTER_REPO_PATCH,
        color="#ff0000",
        enable_html=False,
        automatic_metadata=False,
        include_commit=False,
    )

    storage.save_preferences(tmp_path, original)

    assert storage.load_preferences(
        tmp_path
    ) == original


@pytest.mark.parametrize(
    "timing", list(BrandingTiming)
)
def test_all_timings(tmp_path, timing):
    original = BrandingPreferences(timing=timing)

    storage.save_preferences(tmp_path, original)

    assert storage.load_preferences(
        tmp_path
    ).timing == timing


def test_update_preferences(tmp_path):
    original = BrandingPreferences()

    storage.save_preferences(tmp_path, original)

    updated = replace(
        original,
        color="#00ff00",
        timing=BrandingTiming.MANUAL,
    )

    storage.save_preferences(tmp_path, updated)

    assert storage.load_preferences(
        tmp_path
    ) == updated


def test_disabled_branding(tmp_path):
    original = BrandingPreferences(
        branding=BrandingSettings(enabled=False)
    )

    storage.save_preferences(tmp_path, original)

    assert not storage.load_preferences(
        tmp_path
    ).branding.enabled


def test_unicode(tmp_path):
    original = BrandingPreferences(
        branding=BrandingSettings(
            camname="OSCam – Grüße",
            html_build="Eigener Build",
        )
    )

    storage.save_preferences(tmp_path, original)

    assert storage.load_preferences(
        tmp_path
    ) == original


def test_no_temporary_files(tmp_path):
    storage.save_preferences(
        tmp_path, BrandingPreferences()
    )

    assert len(list(tmp_path.iterdir())) == 1


def test_private_permissions(tmp_path):
    storage.save_preferences(
        tmp_path, BrandingPreferences()
    )

    path = tmp_path / storage.PREFERENCES_FILE

    assert path.stat().st_mode & 0o077 == 0


def test_invalid_preferences(tmp_path):
    with pytest.raises(BuildInfoError):
        storage.save_preferences(tmp_path, None)


@pytest.mark.parametrize("content", [
    b"",
    b"invalid json",
    b"null",
    b"[]",
    b"\xff",
    b'{"version":1,"version":1}',
    b'{"version":999}',
])
def test_invalid_content(tmp_path, content):
    path = tmp_path / storage.PREFERENCES_FILE
    path.write_bytes(content)

    with pytest.raises(BuildInfoError):
        storage.load_preferences(tmp_path)

    assert path.read_bytes() == content


def test_oversized_file(tmp_path):
    path = tmp_path / storage.PREFERENCES_FILE

    path.write_bytes(
        b"x" * (storage.MAX_PREFERENCES_BYTES + 1)
    )

    with pytest.raises(BuildInfoError):
        storage.load_preferences(tmp_path)


def test_symlink_file(tmp_path):
    target = tmp_path / "target.json"
    target.write_bytes(b"original")

    path = tmp_path / storage.PREFERENCES_FILE
    path.symlink_to(target)

    with pytest.raises(BuildInfoError):
        storage.load_preferences(tmp_path)

    with pytest.raises(BuildInfoError):
        storage.save_preferences(
            tmp_path, BrandingPreferences()
        )

    assert target.read_bytes() == b"original"


def test_symlink_directory(tmp_path):
    target = tmp_path / "real"
    target.mkdir()

    link = tmp_path / "link"
    link.symlink_to(
        target, target_is_directory=True
    )

    with pytest.raises(BuildInfoError):
        storage.load_preferences(link)

    with pytest.raises(BuildInfoError):
        storage.save_preferences(
            link, BrandingPreferences()
        )


def test_hardlink_file(tmp_path):
    storage.save_preferences(
        tmp_path, BrandingPreferences()
    )

    path = tmp_path / storage.PREFERENCES_FILE

    os.link(path, tmp_path / "second.json")

    with pytest.raises(BuildInfoError):
        storage.load_preferences(tmp_path)

    with pytest.raises(BuildInfoError):
        storage.save_preferences(
            tmp_path, BrandingPreferences()
        )


def test_missing_directory(tmp_path):
    with pytest.raises(BuildInfoError):
        storage.load_preferences(
            tmp_path / "missing"
        )


def test_directory_instead_of_file(tmp_path):
    path = tmp_path / storage.PREFERENCES_FILE
    path.mkdir()

    with pytest.raises(BuildInfoError):
        storage.load_preferences(tmp_path)

    with pytest.raises(BuildInfoError):
        storage.save_preferences(
            tmp_path, BrandingPreferences()
        )


def test_failed_update_preserves_original(
    tmp_path, monkeypatch
):
    original = BrandingPreferences()

    storage.save_preferences(tmp_path, original)

    def fail(*args, **kwargs):
        raise OSError("Simulated replacement failure")

    monkeypatch.setattr(storage.os, "replace", fail)

    with pytest.raises(BuildInfoError):
        storage.save_preferences(
            tmp_path,
            replace(original, color="#ff0000"),
        )

    assert storage.load_preferences(
        tmp_path
    ) == original

    assert len(list(tmp_path.iterdir())) == 1


def test_failed_sync_preserves_original(
    tmp_path, monkeypatch
):
    original = BrandingPreferences()

    storage.save_preferences(tmp_path, original)

    def fail(*args, **kwargs):
        raise OSError("Simulated sync failure")

    monkeypatch.setattr(storage.os, "fsync", fail)

    with pytest.raises(BuildInfoError):
        storage.save_preferences(
            tmp_path,
            replace(original, color="#ff0000"),
        )

    assert storage.load_preferences(
        tmp_path
    ) == original

    assert len(list(tmp_path.iterdir())) == 1


def test_json_structure(tmp_path):
    original = BrandingPreferences()

    storage.save_preferences(tmp_path, original)

    path = tmp_path / storage.PREFERENCES_FILE

    assert json.loads(
        path.read_text()
    ) == original.to_dict()


def test_multiple_updates(tmp_path):
    for number in range(10):
        original = BrandingPreferences(
            branding=BrandingSettings(
                camname=f"OSCam {number}"
            )
        )

        storage.save_preferences(tmp_path, original)

        assert storage.load_preferences(
            tmp_path
        ) == original

    assert len(list(tmp_path.iterdir())) == 1
