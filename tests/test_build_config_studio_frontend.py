"""Static frontend integration tests for Configuration Studio."""

from pathlib import Path
from html.parser import HTMLParser

import pytest


ROOT = Path("app/frontend")

HTML = (ROOT / "index.html").read_text(encoding="utf-8")
APP = (ROOT / "js/app.js").read_text(encoding="utf-8")
STUDIO = (
    ROOT / "js/configuration-studio.js"
).read_text(encoding="utf-8")

BUILD = (
    ROOT / "js/build-center.js"
).read_text(encoding="utf-8")

CSS = (
    ROOT / "css/configuration-studio.css"
).read_text(encoding="utf-8")


class Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if "id" in attrs:
            self.elements.setdefault(
                attrs["id"], []
            ).append((tag, attrs))


@pytest.fixture
def elements():
    parser = Elements()
    parser.feed(HTML)
    return parser.elements


@pytest.mark.parametrize("element_id", [
    "configuration-view",
    "cs-workspace",
    "cs-refresh",
    "cs-search",
    "cs-count",
    "cs-modules",
    "cs-libraries",
    "cs-compatibility",
    "cs-message",
    "cs-compress",
    "cs-preview",
    "cs-reset",
    "cs-apply",
    "cs-report",
    "bc-configuration",
])
def test_unique_elements(elements, element_id):
    assert len(elements[element_id]) == 1


def test_view_initially_hidden(elements):
    assert "hidden" in (
        elements["configuration-view"][0][1]
    )


def test_apply_disabled(elements):
    assert "disabled" in (
        elements["cs-apply"][0][1]
    )


def test_build_configuration_initially_disabled(elements):
    assert "disabled" in (
        elements["bc-configuration"][0][1]
    )


def test_navigation_entry():
    assert 'data-page="configuration"' in HTML


def test_stylesheet_loaded():
    assert "/static/css/configuration-studio.css" in HTML


def test_javascript_loaded():
    assert "/static/js/configuration-studio.js" in HTML


def test_navigation_mapping():
    assert 'configuration: "configuration-view"' in APP


def test_navigation_visibility():
    import re

    navigation = APP.split("function navigate(page) {", 1)[1]
    navigation = navigation.split(
        "function initializeNavigation()", 1
    )[0]

    match = re.search(
        r"\[([^\[\]]+)\]\.includes\(element\.id\)",
        navigation,
    )

    assert match is not None

    views = set(re.findall(r'"([^"]+)"', match.group(1)))

    assert {
        "sources-view",
        "toolchains-view",
        "settings-view",
        "patches-view",
        "builds-view",
        "configuration-view",
        "recovery-view",
    }.issubset(views)

    assert "element.hidden = element.id !== activeView;" in navigation
    assert "element.hidden = Boolean(activeView);" in navigation


def test_initialization():
    assert "window.configurationStudio.initialize();" in APP


def test_refresh_on_navigation():
    assert (
        'if (page === "configuration") '
        'window.configurationStudio.refresh();'
        in APP
    )


def test_inspection_endpoint():
    assert "`/builds/${id}/configuration`" in STUDIO


def test_preview_endpoint():
    assert "`/builds/${id}/configuration/preview`" in STUDIO


def test_apply_endpoint_requires_verified_preview():
    source = Path(
        "app/frontend/js/configuration-studio.js"
    ).read_text(encoding="utf-8")

    assert "/configuration/apply" in source
    assert "result.apply_supported === true" in source
    assert "result.revision_verified === true" in source
    assert "busy || !current || !pendingApply" in source
    assert "if (!confirmed) return;" in source
    assert "expected_candidate_sha256:" in source


def test_header_checksum():
    assert "expected_sha256: current.modules.sha256" in STUDIO


def test_rules_checksum():
    assert (
        "expected_rules_sha256: current.modules.rules_sha256"
        in STUDIO
    )


def test_prepared_workspaces_only():
    assert 'session.status !== "running"' in STUDIO
    assert "!session.workspace_prepared" in STUDIO


def test_workspace_handoff():
    assert "requestedWorkspaceId = buildId;" in STUDIO
    assert (
        "const previous = requestedWorkspaceId || select.value;"
        in STUDIO
    )


def test_handoff_consumed():
    assert "requestedWorkspaceId = null;" in STUDIO


def test_handoff_busy_guard():
    start = STUDIO.index("function selectWorkspace(buildId)")
    end = STUDIO.index("return false;", start)
    guard = STUDIO[start:end]

    assert "busy" in guard
    assert "window.configurationBackups.isBusy()" in guard
    assert "test(buildId)" in guard



def test_handoff_export():
    start = STUDIO.rindex("return {")
    end = STUDIO.index("};", start)

    exported = {
        name.strip()
        for name in STUDIO[start + len("return {"):end].split(",")
        if name.strip()
    }

    assert exported == {
        "initialize",
        "refresh",
        "selectWorkspace",
        "invalidateConfiguration",
        "isBusy",
    }



def test_build_center_handoff():
    assert (
        "window.configurationStudio.selectWorkspace("
        in BUILD
    )

    assert 'navigate("configuration");' in BUILD


def test_build_button_synchronized():
    assert (
        'el("configuration").disabled = el("patches").disabled;'
        in BUILD
    )


def test_protected_modules():
    assert "input.disabled = busy || !option.editable;" in STUDIO


def test_safe_text_rendering():
    assert "textContent" in STUDIO
    assert "innerHTML" not in STUDIO
    assert "insertAdjacentHTML" not in STUDIO


def test_dynamic_module_groups():
    assert "current.modules.options.filter(" in STUDIO


def test_module_search():
    assert "option.name.includes(search)" in STUDIO


def test_preview_invalidated():
    assert (
        "clearPreview();\n"
        "                    renderLibraries(current.libraries);"
        in STUDIO
    )


def test_candidate_libraries():
    assert "renderLibraries(result.candidate_libraries);" in STUDIO


def test_workspace_modification_rejected():
    assert "result.workspace_modified !== false" in STUDIO


def test_responsive_layout():
    assert "@media (max-width: 1000px)" in CSS


def test_no_nitro_runtime_reference():
    assert "s3" not in STUDIO.lower()
