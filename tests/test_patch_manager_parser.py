"""Tests for structural patch parsing."""

import pytest

from app.services.patch_manager.parser import (
    PatchFormatError,
    parse_patch_structure,
)


def test_separates_headers_from_hunk_content():
    data = (
        b"--- a/file.txt\n"
        b"+++ b/file.txt\n"
        b"@@ -1 +1 @@\n"
        b"--- ordinary removed content\n"
        b"+++ ordinary added content\n"
    )

    result = parse_patch_structure(data)

    assert result.hunk_count == 1
    assert "--- a/file.txt" in result.metadata_lines
    assert "+++ b/file.txt" in result.metadata_lines

    assert (
        "--- ordinary removed content"
        not in result.metadata_lines
    )
    assert (
        "+++ ordinary added content"
        not in result.metadata_lines
    )


def test_multiple_hunks():
    data = (
        b"--- a/file.txt\n"
        b"+++ b/file.txt\n"
        b"@@ -1 +1 @@\n"
        b"-old\n"
        b"+new\n"
        b"@@ -10 +10 @@\n"
        b"-second\n"
        b"+changed\n"
    )

    result = parse_patch_structure(data)

    assert result.hunk_count == 2


def test_context_lines():
    data = (
        b"@@ -1,3 +1,3 @@\n"
        b" first\n"
        b"-old\n"
        b"+new\n"
        b" last\n"
    )

    assert parse_patch_structure(data).hunk_count == 1


def test_new_file_hunk():
    data = (
        b"--- /dev/null\n"
        b"+++ b/new.txt\n"
        b"@@ -0,0 +1,2 @@\n"
        b"+first\n"
        b"+second\n"
    )

    assert parse_patch_structure(data).hunk_count == 1


def test_deleted_file_hunk():
    data = (
        b"--- a/old.txt\n"
        b"+++ /dev/null\n"
        b"@@ -1,2 +0,0 @@\n"
        b"-first\n"
        b"-second\n"
    )

    assert parse_patch_structure(data).hunk_count == 1


def test_no_newline_marker():
    data = (
        b"@@ -1 +1 @@\n"
        b"-old\n"
        b"\\ No newline at end of file\n"
        b"+new\n"
        b"\\ No newline at end of file\n"
    )

    assert parse_patch_structure(data).hunk_count == 1


def test_crlf_patch():
    data = (
        b"@@ -1 +1 @@\r\n"
        b"-old\r\n"
        b"+new\r\n"
    )

    assert parse_patch_structure(data).hunk_count == 1


@pytest.mark.parametrize("data", [
    b"",
    b"\xff",
    b"patch\x00content",
    b"@@ invalid @@\n",
    b"@@ -1 +1 @@\n-old",
    b"@@ -1 +1 @@\n-invalid\n-invalid\n",
    b"@@ -1 +1 @@\ninvalid content\n",
    b"\\ No newline at end of file\n",
])
def test_rejects_invalid_patch_structure(data):
    with pytest.raises(PatchFormatError):
        parse_patch_structure(data)


def test_normalizes_empty_context_line():
    data = (
        b"--- a/test.txt\n"
        b"+++ b/test.txt\n"
        b"@@ -1,2 +1,2 @@\n"
        b"-old\n"
        b"+new\n"
        b"\n"
    )

    result = parse_patch_structure(data)

    assert result.hunk_count == 1
    assert result.normalized_lines == (6,)
    assert result.normalized_data == (
        data[:-1] + b" \n"
    )


def test_preserves_regular_context_line():
    data = (
        b"--- a/test.txt\n"
        b"+++ b/test.txt\n"
        b"@@ -1 +1 @@\n"
        b" \n"
    )

    result = parse_patch_structure(data)

    assert result.normalized_lines == ()
    assert result.normalized_data == data


def test_preserves_blank_metadata_line():
    data = (
        b"--- a/test.txt\n"
        b"+++ b/test.txt\n"
        b"@@ -1 +1 @@\n"
        b"-old\n"
        b"+new\n"
        b"\n"
    )

    result = parse_patch_structure(data)

    assert result.normalized_lines == ()
    assert result.normalized_data == data


def test_does_not_normalize_end_of_file():
    data = (
        b"--- a/test.txt\n"
        b"+++ b/test.txt\n"
        b"@@ -1 +1 @@\n"
    )

    with pytest.raises(PatchFormatError):
        parse_patch_structure(data)


def test_rejects_empty_addition_line():
    data = (
        b"--- /dev/null\n"
        b"+++ b/test.txt\n"
        b"@@ -0,0 +1 @@\n"
        b"\n"
    )

    with pytest.raises(PatchFormatError):
        parse_patch_structure(data)


def test_rejects_empty_deletion_line():
    data = (
        b"--- a/test.txt\n"
        b"+++ /dev/null\n"
        b"@@ -1 +0,0 @@\n"
        b"\n"
    )

    with pytest.raises(PatchFormatError):
        parse_patch_structure(data)


def test_normalizes_empty_crlf_context_line():
    data = (
        b"--- a/test.txt\r\n"
        b"+++ b/test.txt\r\n"
        b"@@ -1 +1 @@\r\n"
        b"\r\n"
    )

    result = parse_patch_structure(data)

    assert result.normalized_lines == (4,)
    assert result.normalized_data == (
        data[:-2] + b" \r\n"
    )


def test_normalization_is_idempotent():
    data = (
        b"--- a/test.txt\n"
        b"+++ b/test.txt\n"
        b"@@ -1 +1 @@\n"
        b"\n"
    )

    first = parse_patch_structure(data)
    second = parse_patch_structure(
        first.normalized_data
    )

    assert first.normalized_lines == (4,)
    assert second.normalized_lines == ()
    assert second.normalized_data == first.normalized_data
