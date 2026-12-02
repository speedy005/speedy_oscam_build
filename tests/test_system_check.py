import shutil

from app.services.system_check import (
    _check_upx,
    run_system_check,
)


def test_system_check_reports_platform_and_categories():
    result = run_system_check()

    assert "operating_system" in result
    assert "architecture" in result
    assert "package_manager" in result
    assert "binaries" in result["categories"]
    assert "headers" in result["categories"]
    assert "libraries" in result["categories"]
    assert "build_tools" in result["categories"]
    assert result["automatic_installation"] is False


def test_upx_version_is_reported_when_available():
    if shutil.which("upx") is None:
        return

    result = _check_upx()

    assert result["available"] is True
    assert result["version"] is not None
    assert result["compatible"] is True


def test_missing_dependencies_match_check_results():
    result = run_system_check()

    expected_missing = {
        item["name"]
        for category in result["categories"].values()
        for item in category
        if not item["available"] or item.get("compatible") is False
    }

    assert set(result["missing"]) == expected_missing
