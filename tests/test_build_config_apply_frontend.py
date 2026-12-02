"""Static frontend contracts for configuration saving."""

from pathlib import Path

JS = Path(
    "app/frontend/js/configuration-studio.js"
).read_text(encoding="utf-8")

SERVICE = Path(
    "app/services/build_engine/config_studio.py"
).read_text(encoding="utf-8")


def test_apply_state_exists():
    assert "let pendingApply = null;" in JS


def test_apply_requires_preview():
    assert "busy || !current || !pendingApply" in JS


def test_preview_invalidation():
    block = JS.split("function clearPreview()", 1)[1]
    block = block.split("function ", 1)[0]

    assert "pendingApply = null;" in block
    assert 'el("cs-apply").disabled = true' in block


def test_server_permission_required():
    assert "result.apply_supported === true" in JS


def test_verified_revision_required():
    assert "result.revision_verified === true" in JS


def test_candidate_checksum_forwarded():
    assert "expected_candidate_sha256:" in JS
    assert "result.preview.candidate_sha256" in JS


def test_save_confirmation():
    assert "window.confirm(" in JS
    assert "if (!confirmed) return;" in JS


def test_apply_endpoint():
    assert (
        "/configuration/apply" in JS
    )


def test_apply_listener():
    assert (
        'el("cs-apply").addEventListener("click", apply)'
        in JS
    )


def test_backup_confirmation_required():
    assert "result.backup_verified !== true" in JS


def test_save_refreshes_configuration():
    block = JS.split("async function apply()", 1)[1]
    block = block.split("function initialize()", 1)[0]

    assert "await loadConfiguration();" in block


def test_failed_save_invalidates_configuration():
    assert "Save could not be confirmed." in JS
    assert "clearConfiguration();" in JS


def test_backup_id_displayed():
    assert "Verified backup: " in JS


def test_server_validates_reference():
    assert "validated = validate_reference_preview(" in SERVICE


def test_hypothetical_flags_not_publishable():
    assert (
        "if revision_verified and not hypothetical_flags:"
        in SERVICE
    )


def test_preview_candidate_matches():
    assert (
        'validated["content"] == preview["content"]'
        in SERVICE
    )


def test_no_empty_publication():
    assert 'validated["changed_count"] > 0' in SERVICE


def test_server_permission_reported():
    assert '"apply_supported": apply_supported' in SERVICE
    assert '"apply_reason": apply_reason' in SERVICE
