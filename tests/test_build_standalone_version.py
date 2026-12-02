from pathlib import Path

import pytest

from app.core import config
from app.core import version
from app import launcher


@pytest.mark.parametrize(
    "value, expected",
    [
        ("0.1.0", (0, 1, 0)),
        ("1.0.0", (1, 0, 0)),
        ("1.10.2", (1, 10, 2)),
        ("10.20.30", (10, 20, 30)),
    ],
)
def test_valid_versions(value, expected):
    assert version.parse_version(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "1",
        "1.2",
        "1.2.3.4",
        "v1.2.3",
        "01.2.3",
        "1.02.3",
        "1.2.03",
        "-1.2.3",
        "1.2.3-beta",
        "1.2.3+build",
        " 1.2.3",
        "1.2.3 ",
        "1.2.3" + chr(10),
        "1.2.3/../../",
        "1234567890.1.0",
        None,
        123,
    ],
)
def test_invalid_versions(value):
    with pytest.raises(ValueError):
        version.parse_version(value)


def test_numeric_version_order():
    assert (
        version.parse_version("1.10.0")
        > version.parse_version("1.2.0")
    )


def test_local_version_file():
    assert version.read_version() == version.APP_VERSION


def test_version_file_location():
    assert version.VERSION_FILE == (
        Path(__file__).resolve().parents[1] / "VERSION"
    )


def test_missing_version_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        version.read_version(tmp_path / "VERSION")


def test_invalid_version_file(tmp_path):
    path = tmp_path / "VERSION"
    path.write_text("invalid", encoding="ascii")

    with pytest.raises(ValueError):
        version.read_version(path)


def test_oversized_version_file(tmp_path):
    path = tmp_path / "VERSION"
    path.write_bytes(b"1" * 129)

    with pytest.raises(ValueError):
        version.read_version(path)


def test_non_ascii_version_file(tmp_path):
    path = tmp_path / "VERSION"
    path.write_bytes(bytes([255]))

    with pytest.raises(ValueError):
        version.read_version(path)


def test_multiline_version_file(tmp_path):
    path = tmp_path / "VERSION"
    path.write_text(
        "1.0.0" + chr(10) + "2.0.0",
        encoding="ascii",
    )

    with pytest.raises(ValueError):
        version.read_version(path)


def test_release_metadata():
    assert version.version_metadata() == {
        "name": "Speedy OSCam Build",
        "version": version.APP_VERSION,
        "repository": "speedy005/speedy_oscam_build",
        "channel": "stable",
    }


def test_api_version_preserved():
    assert config.API_VERSION == "0.1.0"


def test_launcher_version_without_server(
    monkeypatch, capsys
):
    def forbidden():
        pytest.fail("Server must not start.")

    monkeypatch.setattr(launcher, "run_server", forbidden)

    assert launcher.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == (
        version.APP_VERSION
    )


def test_backend_application_version(monkeypatch):
    from app import main

    monkeypatch.setattr(
        main, "ensure_runtime_dirs", lambda: None
    )

    result = main.backend_status()

    assert result["version"] == version.APP_VERSION
    assert result["api_version"] == config.API_VERSION


def test_health_api_version_preserved():
    from app import main

    assert main.health()["version"] == config.API_VERSION


def test_openapi_version_preserved():
    from app import main

    assert main.app.version == config.API_VERSION
