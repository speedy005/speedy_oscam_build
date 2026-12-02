
"""Static integration checks for the local Recovery Center."""

from html.parser import HTMLParser
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1] / "app/frontend"

HTML = (ROOT / "index.html").read_text()
APP = (ROOT / "js/app.js").read_text()
JS = (ROOT / "js/recovery-center.js").read_text()
CSS = (ROOT / "css/recovery-center.css").read_text()


class Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = []

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


@pytest.fixture
def elements():
    parser = Elements()
    parser.feed(HTML)
    return parser.elements


def test_recovery_navigation(elements):
    links = [
        attrs for tag, attrs in elements
        if tag == "a" and attrs.get("data-page") == "recovery"
    ]

    assert len(links) == 1
    assert links[0]["href"] == "#recovery"


def test_recovery_initially_hidden(elements):
    views = [
        attrs for tag, attrs in elements
        if attrs.get("id") == "recovery-view"
    ]

    assert len(views) == 1
    assert "hidden" in views[0]


@pytest.mark.parametrize(
    "identifier",
    [
        "status",
        "title",
        "message",
        "refresh",
        "updated",
        "reserved",
        "active",
        "processes",
        "pending-archive",
        "journal-entries",
        "invalid-entries",
        "failures",
        "journal-status",
        "admission",
        "build-available",
        "command",
        "copy",
        "copy-message",
    ],
)
def test_unique_recovery_element(elements, identifier):
    assert sum(
        attrs.get("id") == "rc-" + identifier
        for tag, attrs in elements
    ) == 1


def test_local_stylesheet(elements):
    assert any(
        tag == "link"
        and attrs.get("href") ==
            "/static/css/recovery-center.css"
        for tag, attrs in elements
    )


def test_local_script_loaded_before_app():
    assert HTML.index(
        "/static/js/recovery-center.js"
    ) < HTML.index("/static/js/app.js")


def test_navigation_mapping():
    assert 'recovery: "recovery-view"' in APP
    assert '"configuration-view", "recovery-view"]' in APP


def test_navigation_lifecycle():
    assert "window.recoveryCenter.initialize();" in APP
    assert (
        'window.recoveryCenter.setVisible(page === "recovery")'
        in APP
    )


def test_hidden_view_css():
    assert ".rc-center[hidden]" in CSS
    assert "display: none !important" in CSS


def test_responsive_layout():
    assert "@media (max-width: 550px)" in CSS
    assert "grid-template-columns" in CSS


def test_only_local_read_only_endpoint():
    assert '"/api/recovery/status"' in JS
    assert 'method: "GET"' in JS
    assert JS.count("fetch(") == 1
    assert 'redirect: "error"' in JS
    assert "http://" not in JS
    assert "https://" not in JS


def test_safe_text_rendering():
    assert ".textContent" in JS
    assert ".innerHTML" not in JS
    assert "insertAdjacentHTML" not in JS


def test_no_automatic_recovery():
    assert "data.recovery_allowed !== false" in JS
    assert "data.read_only !== true" in JS


def test_invalid_counts_rejected():
    assert "Number.isSafeInteger(value)" in JS
    assert "value >= 0" in JS


def test_request_timeout_and_cancellation():
    assert "AbortController" in JS
    assert "controller.abort()" in JS
    assert "request.abort()" in JS


def test_polling_lifecycle():
    assert "document.hidden" in JS
    assert "current === generation" in JS
    assert "clearTimeout(timer)" in JS
    assert "setTimeout(refresh, interval)" in JS


def test_unknown_state_not_displayed_as_ready():
    assert "Object.hasOwn(states, data.status)" in JS
    assert 'text("title", "Status unavailable")' in JS
    assert 'text(key, "—")' in JS


def test_offline_command():
    assert "python -m app --diagnose" in HTML
    assert "navigator.clipboard.writeText" in JS


def test_initial_metrics_are_unknown(elements):
    assert '<strong id="rc-reserved">—</strong>' in HTML
    assert '<strong id="rc-failures">—</strong>' in HTML


def test_no_external_css_resources():
    assert "url(" not in CSS
    assert "@import" not in CSS
