import pytest

from app.services.build_info.settings import BuildInfoError

from app.services.build_info.html_branding import (
    MARKER_START,
    MARKER_END,
    COMMIT_LINK,
    prepare_html_branding,
)


SOURCE = (
    '<UL>\n'
    + COMMIT_LINK + '\n'
    '<LI CLASS="configmenu">Timeline</LI>\n'
    '<LI CLASS="configmenu">Status</LI>\n'
    '</UL>\n'
).encode("utf-8")


def test_default_branding():
    result = prepare_html_branding(SOURCE)

    assert result.changed
    assert result.enabled
    assert not result.previously_branded
    assert b"- by speedy005" in result.content
    assert b"#0048ff" in result.content


def test_position_before_commit():
    result = prepare_html_branding(SOURCE)

    assert (
        result.content.index(MARKER_START.encode())
        < result.content.index(MARKER_END.encode())
        < result.content.index(COMMIT_LINK.encode())
    )


def test_original_menu_preserved():
    result = prepare_html_branding(SOURCE)

    assert COMMIT_LINK.encode() in result.content
    assert b"Timeline" in result.content
    assert b"Status" in result.content


def test_custom_build_text():
    result = prepare_html_branding(
        SOURCE,
        build_text="- My OSCam Build",
    )

    assert b"- My OSCam Build" in result.content


def test_custom_color():
    result = prepare_html_branding(
        SOURCE,
        color="#ff0000",
    )

    assert result.content.count(b"#ff0000") == 2


def test_html_escaping():
    result = prepare_html_branding(
        SOURCE,
        build_text='<script>alert("test")</script>&',
    )

    assert b"<script>" not in result.content
    assert b"&lt;script&gt;" in result.content
    assert b"&amp;" in result.content
    assert b"&quot;" in result.content


def test_unicode_branding():
    result = prepare_html_branding(
        SOURCE,
        build_text="Grüße von speedy005",
    )

    assert "Grüße von speedy005".encode() in result.content


def test_idempotent():
    first = prepare_html_branding(SOURCE)
    second = prepare_html_branding(first.content)

    assert not second.changed
    assert second.previously_branded
    assert first.content == second.content


def test_update_existing():
    first = prepare_html_branding(SOURCE)

    second = prepare_html_branding(
        first.content,
        build_text="New Build",
        color="#ff0000",
    )

    assert second.changed
    assert second.previously_branded
    assert b"New Build" in second.content
    assert b"- by speedy005" not in second.content
    assert second.content.count(MARKER_START.encode()) == 1


def test_remove_branding():
    first = prepare_html_branding(SOURCE)

    second = prepare_html_branding(
        first.content,
        enabled=False,
    )

    assert second.changed
    assert not second.enabled
    assert second.content == SOURCE


def test_disabled_without_branding():
    result = prepare_html_branding(
        SOURCE,
        enabled=False,
    )

    assert not result.changed
    assert result.content == SOURCE


def test_crlf_preserved():
    original = SOURCE.replace(b"\n", b"\r\n")
    result = prepare_html_branding(original)

    assert b"\n" not in result.content.replace(
        b"\r\n", b""
    )


def test_crlf_restore():
    original = SOURCE.replace(b"\n", b"\r\n")
    first = prepare_html_branding(original)

    second = prepare_html_branding(
        first.content,
        enabled=False,
    )

    assert second.content == original


def test_missing_commit():
    with pytest.raises(BuildInfoError):
        prepare_html_branding(b"<html></html>")


def test_duplicate_commit():
    with pytest.raises(BuildInfoError):
        prepare_html_branding(SOURCE + SOURCE)


@pytest.mark.parametrize("markers", [
    MARKER_START,
    MARKER_END,
    MARKER_END + MARKER_START,
    MARKER_START + MARKER_START + MARKER_END,
    (MARKER_START + MARKER_END) * 2,
])
def test_invalid_markers(markers):
    with pytest.raises(BuildInfoError):
        prepare_html_branding(
            SOURCE + markers.encode()
        )


@pytest.mark.parametrize("color", [
    "red",
    "#123",
    "#1234567",
    "#zzzzzz",
    '";color:red',
    "",
    None,
])
def test_invalid_color(color):
    with pytest.raises(BuildInfoError):
        prepare_html_branding(SOURCE, color=color)


@pytest.mark.parametrize("value", [
    "Build\nTest",
    "Build\rTest",
    "Build\x00",
    "x" * 257,
    None,
])
def test_invalid_build_text(value):
    with pytest.raises(BuildInfoError):
        prepare_html_branding(
            SOURCE,
            build_text=value,
        )


@pytest.mark.parametrize("source", [
    b"",
    b"\xff",
    b"\x00",
    b"one\r\ntwo\n",
    None,
])
def test_invalid_source(source):
    with pytest.raises(BuildInfoError):
        prepare_html_branding(source)


def test_invalid_enabled():
    with pytest.raises(BuildInfoError):
        prepare_html_branding(SOURCE, enabled=1)


def test_original_source_unchanged():
    original = bytes(SOURCE)

    prepare_html_branding(SOURCE)

    assert SOURCE == original
