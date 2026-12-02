"""Independent repository management regression tests."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.api.schemas.source import SourceCreate, SourceInfo
from app.services.source_manager import catalog


APP = Path("app")
JS = (APP / "frontend/js/app.js").read_text(encoding="utf-8")
HTML = (APP / "frontend/index.html").read_text(encoding="utf-8")
CONFIG = (APP / "core/config.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("legacy", [
    "nitroSources",
    "loadS3SourceOptions",
    "selectedS3Source",
    "nitro-version",
    "nitro-connection",
    "Select an Nitro repository",
    "S3 list unavailable",
])
def test_no_legacy_frontend_names(legacy):
    assert legacy not in JS
    assert legacy not in HTML


@pytest.mark.parametrize("current", [
    "repositorySources",
    "loadRepositoryOptions",
    "selectedRepositorySource",
    "local-backend-version",
    "local-backend-status",
])
def test_independent_frontend_names(current):
    assert current in JS


@pytest.mark.parametrize("element_id", [
    "local-backend-version",
    "local-backend-status",
])
def test_backend_element_ids(element_id):
    assert HTML.count(f'id="{element_id}"') == 1


@pytest.mark.parametrize("origin,expected", [
    ("nitro_default", "catalog_default"),
    ("nitro_custom", "catalog_custom"),
    ("catalog_default", "catalog_default"),
    ("catalog_custom", "catalog_custom"),
    ("manual", "manual"),
    ("github", "github"),
    (None, None),
])
def test_source_create_origin(origin, expected):
    source = SourceCreate(
        name="test-source",
        source_type="git",
        url="https://example.invalid/oscam.git",
        source_origin=origin,
    )
    assert source.source_origin == expected


@pytest.mark.parametrize("origin,expected", [
    ("nitro_default", "catalog_default"),
    ("nitro_custom", "catalog_custom"),
    ("github", "github"),
    (None, None),
])
def test_existing_registry_metadata(origin, expected):
    source = SourceInfo(
        id="test-source",
        name="test-source",
        source_type="git",
        source_origin=origin,
    )
    assert source.source_origin == expected


def test_invalid_origin_rejected():
    with pytest.raises(ValidationError):
        SourceCreate(
            name="test-source",
            source_type="git",
            url="https://example.invalid/oscam.git",
            source_origin="invalid-origin",
        )


def test_independent_default_directory():
    assert 'DATA_DIR / "source-config"' in CONFIG
    assert "OSCAM_S3_WORKDIR" not in CONFIG


def test_bundled_catalog():
    data = json.loads(
        (APP / "resources/source_catalog.json").read_text(
            encoding="utf-8"
        )
    )

    default = next(item for item in data if item["key"] == "default")

    assert default["origin"] == "catalog_default"
    assert default["name"] == "OSCam Standardquelle"
    assert default["url"] == (
        "https://git.streamboard.tv/common/oscam.git"
    )


def test_catalog_without_external_configuration(monkeypatch, tmp_path):
    monkeypatch.setattr(
        catalog,
        "SOURCE_OVERRIDE_FILE",
        tmp_path / "missing.url",
    )

    options = catalog.get_source_options()

    assert options
    assert options[0]["key"] == "default"
    assert options[0]["origin"] == "catalog_default"


def test_local_override(monkeypatch, tmp_path):
    override = tmp_path / "oscamsource.url"
    override.write_text(
        'trunkurl="https://example.invalid/custom.git"\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(catalog, "SOURCE_OVERRIDE_FILE", override)

    options = catalog.get_source_options()

    assert options[0]["key"] == "default"
    assert options[0]["origin"] == "catalog_custom"
    assert options[0]["url"] == "https://example.invalid/custom.git"


@pytest.mark.parametrize("dependency", [
    "boto3",
    "botocore",
    "simplebuild3",
])
def test_no_external_backend_dependency(dependency):
    requirements = Path("requirements.txt").read_text(
        encoding="utf-8"
    ).lower()

    assert dependency not in requirements
