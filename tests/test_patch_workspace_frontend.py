"""Offline workspace frontend integration checks."""

from pathlib import Path
from html.parser import HTMLParser
from collections import Counter
import re

import pytest

from app.api.routes.builds import _public_session


ROOT = Path(__file__).resolve().parents[1] / "app/frontend"


@pytest.mark.parametrize("workspace, expected", [
    (None, False),
    ("", False),
    ("/internal/workspace", True),
])
def test_public_workspace_status(workspace, expected):
    result = _public_session({
        "build_id": "a" * 32,
        "workspace_path": workspace,
        "log_file": "/internal/log",
        "metadata_file": "/internal/metadata",
    })

    assert result["workspace_prepared"] is expected
    assert "workspace_path" not in result
    assert "log_file" not in result
    assert "metadata_file" not in result


def test_missing_workspace():
    assert _public_session({})["workspace_prepared"] is False


def test_backup_binding_preserved():
    result = _public_session({
        "patch_backup_id": "b" * 64,
    })

    assert result["patch_backup_id"] == "b" * 64


class Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.append(attrs["id"])


def test_unique_html_ids():
    parser = Parser()
    parser.feed((ROOT / "index.html").read_text())

    assert all(
        count == 1
        for count in Counter(parser.ids).values()
    )


def test_javascript_elements_exist():
    parser = Parser()
    parser.feed((ROOT / "index.html").read_text())

    js = (ROOT / "js/patch-center.js").read_text()

    required = {
        "pc-" + item
        for item in re.findall(r'el\("([^"]+)"\)', js)
    }

    assert required <= set(parser.ids)


@pytest.mark.parametrize("operation", [
    "preview",
    "apply",
    "repatch-preview",
    "repatch",
    "restore-preview",
    "restore",
])
def test_workspace_buttons(operation):
    parser = Parser()
    parser.feed((ROOT / "index.html").read_text())

    assert "pc-" + operation in parser.ids


def test_hidden_view_rule():
    css = (ROOT / "css/patch-center.css").read_text()

    assert ".patch-center[hidden]" in css
    assert "display: none !important;" in css


def test_workspace_api_reference():
    js = (ROOT / "js/patch-center.js").read_text()

    assert 'request("/builds")' in js
    assert 'request("/patches/backups")' in js
    assert '/builds/${active.build_id}/patches/${operation}' in js


def test_no_external_urls():
    for name in (
        "js/patch-center.js",
        "css/patch-center.css",
    ):
        text = (ROOT / name).read_text()
        assert "https://" not in text
        assert "http://" not in text
