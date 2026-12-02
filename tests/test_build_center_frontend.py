"""Offline integration checks for the standalone build center."""

from pathlib import Path
from html.parser import HTMLParser
from collections import Counter
import re

import pytest


ROOT = Path(__file__).resolve().parents[1] / "app/frontend"

HTML = (ROOT / "index.html").read_text(encoding="utf-8")
MAIN = (ROOT / "js/app.js").read_text(encoding="utf-8")
JS = (ROOT / "js/build-center.js").read_text(encoding="utf-8")
CSS = (ROOT / "css/build-center.css").read_text(encoding="utf-8")


class Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.elements.setdefault(attrs["id"], []).append(attrs)


def parse():
    parser = Parser()
    parser.feed(HTML)
    return parser.elements


def test_unique_html_ids():
    assert all(len(items) == 1 for items in parse().values())


def test_javascript_elements_exist():
    required = {
        "bc-" + item
        for item in re.findall(r'el\("([^"]+)"\)', JS)
    }
    assert required <= set(parse())


@pytest.mark.parametrize("asset", [
    "/static/js/build-center.js",
    "/static/css/build-center.css",
])
def test_assets_registered(asset):
    assert asset in HTML


def test_navigation_registered():
    assert 'builds: "builds-view"' in MAIN
    assert 'window.buildCenter.initialize()' in MAIN
    assert 'window.buildCenter.refresh()' in MAIN


def test_dashboard_new_build_action():
    assert '[data-action="new-build"]' in MAIN
    assert 'navigate("builds")' in MAIN


def test_initially_hidden():
    assert "hidden" in parse()["builds-view"][0]


def test_hidden_css():
    assert ".build-center[hidden]" in CSS
    assert "display: none !important;" in CSS


@pytest.mark.parametrize("endpoint", [
    'apiRequest("/sources")',
    'apiRequest("/toolchains")',
    'apiRequest("/builds")',
    'apiRequest("/builds/preflight"',
    '/builds/${encodeURIComponent(active.build_id)}/prepare',
    '/api/builds/${encodeURIComponent(active.build_id)}/log',
])
def test_api_reference(endpoint):
    assert endpoint in JS


def test_build_execution_disabled():
    assert "disabled" in parse()["bc-start"][0]
    assert 'el("start").disabled = true' in JS
    assert '/start' not in JS


def test_preflight_gate():
    assert "approved !== configurationKey()" in JS


def test_installed_toolchains_only():
    assert "item.installed === true" in JS


def test_no_external_urls():
    for content in (JS, CSS):
        assert "https://" not in content
        assert "http://" not in content


@pytest.mark.parametrize("legacy", [
    "S3 Standardquelle",
    "hidden>Nitro repository",
    '<span class="backend-icon">S3</span>',
])
def test_removed_legacy_labels(legacy):
    assert legacy not in HTML
