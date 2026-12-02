"""Tests for declarative S3 patch configuration."""

import pytest

from app.services.patch_manager.download_config import (
    PatchConfigError,
    parse_download_config,
)


URL = "https://example.org/test.patch"


def test_single_patch():
    entries = parse_download_config(
        f'PATCHURL="{URL}"\n'
        'PATCHNAME="test.patch"\n'
    )

    assert len(entries) == 1
    assert entries[0].name == "test.patch"
    assert entries[0].url == URL
    assert entries[0].index == 0
    assert entries[0].placeholder is False


def test_nitro_placeholder():
    entries = parse_download_config(
        'PATCHNAME="no.patch"\n'
        f'PATCHURL="{URL}"\n'
        '#PATCHCOUNT=3\n'
        '#PATCHNAME1="no1.patch"\n'
    )

    assert len(entries) == 1
    assert entries[0].placeholder is True


def test_multiple_patches():
    entries = parse_download_config(
        'PATCHCOUNT=2\n'
        'PATCHNAME1="first.patch"\n'
        f'PATCHURL1="{URL}"\n'
        'PATCHNAME2="second.patch"\n'
        f'PATCHURL2="{URL}"\n'
    )

    assert [entry.index for entry in entries] == [1, 2]

    assert [entry.name for entry in entries] == [
        "first.patch", "second.patch",
    ]


def test_combined_nitro_configuration():
    entries = parse_download_config(
        'PATCHCOUNT=2\n'
        'PATCHNAME="base.patch"\n'
        f'PATCHURL="{URL}"\n'
        'PATCHNAME1="first.patch"\n'
        f'PATCHURL1="{URL}"\n'
        'PATCHNAME2="second.patch"\n'
        f'PATCHURL2="{URL}"\n'
    )

    assert [entry.index for entry in entries] == [
        0, 1, 2,
    ]


def test_sparse_numbered_entries():
    entries = parse_download_config(
        'PATCHCOUNT=3\n'
        'PATCHNAME3="third.patch"\n'
        f'PATCHURL3="{URL}"\n'
    )

    assert len(entries) == 1
    assert entries[0].index == 3


@pytest.mark.parametrize(
    "text",
    ["", "\n", "# comment\n", "PATCHCOUNT=0\n"],
)
def test_empty_configuration(text):
    assert parse_download_config(text) == ()


@pytest.mark.parametrize(
    "name",
    [
        "../test.patch",
        "/tmp/test.patch",
        "folder/test.patch",
        "folder\\test.patch",
        "-test.patch",
        "test.txt",
        "test patch.patch",
        "CON.patch",
        "NUL.patch",
        "test..patch",
    ],
)
def test_invalid_patch_names(name):
    with pytest.raises(PatchConfigError):
        parse_download_config(
            f'PATCHNAME="{name}"\n'
            f'PATCHURL="{URL}"\n'
        )


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/test.patch",
        "ftp://example.org/test.patch",
        "https://",
        "https://user:pass@example.org/test.patch",
        "https://example.org:99999/test.patch",
        "https://example.org/test.patch#fragment",
        "https://example.org/a b.patch",
        "https://example.org:0/test.patch",
    ],
)
def test_invalid_urls(url):
    with pytest.raises(PatchConfigError):
        parse_download_config(
            'PATCHNAME="test.patch"\n'
            f'PATCHURL="{url}"\n'
        )


@pytest.mark.parametrize(
    "text",
    [
        "PATCHCOUNT=-1",
        "PATCHCOUNT=101",
        "PATCHCOUNT=abc",
        "PATCHCOUNT=999999",
        "PATCHNAME=test.patch",
        f"PATCHURL={URL}",
        "PATCHNAME1=test.patch",
        "PATCHCOUNT=1\nPATCHNAME2=test.patch",
        "PATCHCOUNT=1\nPATCHCOUNT=2",
        "UNKNOWN=value",
        "PATCHNAME=$(command)",
        "PATCHNAME=`command`",
        'PATCHNAME="test.patch"; command',
        'PATCHNAME="test.patch',
        "source other.file",
        "PATCHNAME=test.patch\x00",
    ],
)
def test_invalid_configuration(text):
    with pytest.raises(PatchConfigError):
        parse_download_config(text)


def test_duplicate_patch_names():
    with pytest.raises(PatchConfigError):
        parse_download_config(
            'PATCHCOUNT=1\n'
            'PATCHNAME="test.patch"\n'
            f'PATCHURL="{URL}"\n'
            'PATCHNAME1="TEST.patch"\n'
            f'PATCHURL1="{URL}"\n'
        )


def test_configuration_size_limit():
    with pytest.raises(PatchConfigError):
        parse_download_config("#" * 65537)


def test_inline_comments():
    entries = parse_download_config(
        "PATCHNAME='test.patch' # name\n"
        f'PATCHURL="{URL}" # url\n'
    )

    assert entries[0].name == "test.patch"


def test_unquoted_values():
    entries = parse_download_config(
        "PATCHNAME=test.patch\n"
        f"PATCHURL={URL}\n"
    )

    assert entries[0].url == URL
