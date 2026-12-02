from pathlib import Path

from app.services.build_engine import preflight
from app.services.build_engine.source_resolver import BuildSourceError


def test_ready_source_and_toolchain(monkeypatch, tmp_path):
    monkeypatch.setattr(
        preflight, "resolve_build_source", lambda _: tmp_path
    )
    monkeypatch.setattr(
        preflight,
        "check_toolchain",
        lambda _: {"status": "ready"},
    )

    result = preflight.check_build_preflight("oscam-main", "tc-test")

    assert result.ready is True
    assert result.errors == ()
    assert result.source_id == "oscam-main"
    assert result.toolchain_id == "tc-test"


def test_missing_source_and_toolchain():
    result = preflight.check_build_preflight(None, None)

    assert result.ready is False
    assert len(result.errors) == 2


def test_unready_source_is_rejected(monkeypatch):
    def reject(_):
        raise BuildSourceError("Checkout fehlt.")

    monkeypatch.setattr(preflight, "resolve_build_source", reject)
    monkeypatch.setattr(
        preflight,
        "check_toolchain",
        lambda _: {"status": "ready"},
    )

    result = preflight.check_build_preflight("missing", "tc-test")

    assert result.ready is False
    assert any("Quelle nicht bereit" in error for error in result.errors)


def test_uninstalled_toolchain_is_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(
        preflight, "resolve_build_source", lambda _: tmp_path
    )
    monkeypatch.setattr(
        preflight,
        "check_toolchain",
        lambda _: {"status": "not_installed"},
    )

    result = preflight.check_build_preflight("oscam-main", "tc-test")

    assert result.ready is False
    assert any("not_installed" in error for error in result.errors)


def test_incomplete_toolchain_is_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(
        preflight, "resolve_build_source", lambda _: tmp_path
    )
    monkeypatch.setattr(
        preflight,
        "check_toolchain",
        lambda _: {"status": "incomplete"},
    )

    result = preflight.check_build_preflight("oscam-main", "tc-test")

    assert result.ready is False


def test_unknown_toolchain_is_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(
        preflight, "resolve_build_source", lambda _: tmp_path
    )

    def unknown(_):
        raise ValueError("Unbekannte Toolchain.")

    monkeypatch.setattr(preflight, "check_toolchain", unknown)

    result = preflight.check_build_preflight("oscam-main", "unknown")

    assert result.ready is False
    assert any("Unbekannte Toolchain" in error for error in result.errors)


def test_source_and_toolchain_are_checked_independently(monkeypatch):
    def reject_source(_):
        raise BuildSourceError("Checkout fehlt.")

    monkeypatch.setattr(
        preflight, "resolve_build_source", reject_source
    )
    monkeypatch.setattr(
        preflight,
        "check_toolchain",
        lambda _: {"status": "incomplete"},
    )

    result = preflight.check_build_preflight("missing", "tc-test")

    assert result.ready is False
    assert len(result.errors) == 2
