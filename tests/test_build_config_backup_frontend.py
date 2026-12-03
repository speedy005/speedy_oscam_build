"""Static contracts for the Configuration Backup Center."""

from pathlib import Path

import pytest


ROOT = Path("app/frontend")

JS = (ROOT / "js/configuration-backups.js").read_text()
STUDIO = (ROOT / "js/configuration-studio.js").read_text()
HTML = (ROOT / "index.html").read_text()
CSS = (ROOT / "css/configuration-backups.css").read_text()


@pytest.mark.parametrize("element", [
    "cb-panel",
    "cb-refresh",
    "cb-count",
    "cb-invalid",
    "cb-list",
    "cb-comparison",
    "cb-restore",
    "cb-message",
])
def test_html_elements(element):
    assert HTML.count(f'id="{element}"') == 1


def test_assets_registered():
    assert 'src="/static/js/configuration-backups.js"' in HTML
    assert 'href="/static/css/configuration-backups.css"' in HTML


def test_catalog_endpoint():
    assert "/configuration/backups" in JS


def test_comparison_endpoint():
    assert "${backupId}/compare" in JS


def test_restore_endpoint():
    assert "${request.backupId}/restore" in JS


def test_restore_uses_post():
    assert 'method: "POST"' in JS


def test_restore_requires_confirmation():
    assert "window.confirm(" in JS


def test_restore_requires_comparison():
    assert "busy || !workspace || !comparison" in JS


def test_restore_requires_server_permission():
    assert "result.restore_supported === true" in JS


@pytest.mark.parametrize("field", [
    "expected_sha256",
    "expected_rules_sha256",
    "expected_recipe_sha256",
    "expected_candidate_sha256",
])
def test_revision_fields(field):
    assert field + ":" in JS


def test_backup_verified():
    assert "backup.verified !== true" in JS


def test_build_isolation():
    assert "backup.build_id !== id" in JS


def test_comparison_identity():
    assert "result.backup_id !== backupId" in JS


def test_safety_backup_required():
    assert "result.backup_verified !== true" in JS
    assert "result.backup?.backup_id" in JS


def test_stale_response_ignored():
    assert "token !== generation" in JS


def test_no_unsafe_html_rendering():
    assert ".innerHTML" not in JS
    assert ".textContent" in JS


def test_studio_initialization():
    assert "configurationBackups.initialize()" in STUDIO


def test_workspace_integration():
    assert "configurationBackups.selectWorkspace(id)" in STUDIO


def test_workspace_invalidation():
    assert "configurationBackups.clear()" in STUDIO


def test_restore_invalidates_editor():
    assert ".invalidateConfiguration()" in JS
    assert "function invalidateConfiguration()" in STUDIO


def test_restore_blocks_studio_operations():
    assert "configurationBackups.isBusy()" in STUDIO


def test_responsive_layout():
    assert "@media (max-width: 900px)" in CSS


def test_restore_disabled_initially():
    assert 'id="cb-restore" type="button" disabled' in HTML


def test_backup_operations_blocked_while_studio_busy():
    start = JS.index("async function run(operation)")
    end = JS.index("busy = true;", start)
    assert "window.configurationStudio.isBusy()" in JS[start:end]


def test_restore_blocked_while_studio_busy():
    start = JS.index("async function restore()")
    end = JS.index("window.confirm(", start)
    assert "window.configurationStudio.isBusy()" in JS[start:end]


def test_studio_exports_busy_state():
    start = STUDIO.index("function isBusy()")
    end = STUDIO.index("}", start)
    assert "return busy;" in STUDIO[start:end]
