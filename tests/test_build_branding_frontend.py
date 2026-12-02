"""Standalone Speedy branding regression tests."""

from pathlib import Path
import struct

import pytest


FRONTEND = Path("app/frontend")
HTML = (FRONTEND / "index.html").read_text(encoding="utf-8")
CSS = (FRONTEND / "css/branding.css").read_text(encoding="utf-8")
IMAGE = FRONTEND / "images/speedy_oscam_build.png"
IMAGE_URL = "/static/images/speedy_oscam_build.png"


def test_original_image_exists():
    assert IMAGE.is_file()


def test_original_image_signature():
    assert IMAGE.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_original_image_header():
    assert IMAGE.read_bytes()[8:16] == b"\x00\x00\x00\x0dIHDR"


def test_original_image_dimensions():
    width, height = struct.unpack(">II", IMAGE.read_bytes()[16:24])
    assert width > 0
    assert height > 0


def test_image_size_limit():
    assert 33 < IMAGE.stat().st_size <= 20 * 1024 * 1024


def test_local_stylesheet():
    assert 'href="/static/css/branding.css"' in HTML


def test_local_image_references():
    assert HTML.count(f'src="{IMAGE_URL}"') == 2


def test_sidebar_branding():
    assert 'class="brand-mark speedy-brand-mark"' in HTML


def test_dashboard_branding():
    assert 'class="speedy-brand-banner"' in HTML


def test_accessible_image_description():
    assert 'alt="Speedy OSCam Build Station"' in HTML


def test_dashboard_branding_position():
    assert HTML.index('class="speedy-brand-banner"') < HTML.index(
        'class="status-grid"'
    )


def test_hidden_navigation_state():
    assert ".speedy-brand-banner[hidden]" in CSS
    assert "display: none !important;" in CSS


def test_original_image_proportions():
    assert "object-fit: contain;" in CSS
    assert "height: auto;" in CSS


@pytest.mark.parametrize("breakpoint", [900, 480])
def test_responsive_breakpoints(breakpoint):
    assert f"@media (max-width: {breakpoint}px)" in CSS


@pytest.mark.parametrize("external", [
    "http://",
    "https://",
    "@import",
    "url(",
    "github.com",
    "amazonaws.com",
])
def test_no_external_stylesheet_dependencies(external):
    assert external not in CSS.lower()


def test_no_remote_original_image():
    assert "raw.githubusercontent.com" not in HTML


def test_standalone_branding():
    assert "STANDALONE BUILD ENVIRONMENT" in HTML
    assert "LOCAL WORKSPACE" in HTML
    assert "PROTECTED BUILDS" in HTML
    assert "RECOVERY CENTER" in HTML
