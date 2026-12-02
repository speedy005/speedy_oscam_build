"""Tests for descriptor-relative OSCam workspace header reading."""

import os

import pytest

from app.services.build_engine.workspace_headers import read_workspace_header


def test_reads_regular_config_header(tmp_path):
    (tmp_path / "config.h").write_text(
        "#define WEBIF 1\\n",
        encoding="utf-8",
    )

    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert read_workspace_header(fd, "config.h") == "#define WEBIF 1\\n"
    finally:
        os.close(fd)


def test_rejects_unapproved_filename(tmp_path):
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(ValueError, match="Nicht erlaubter"):
            read_workspace_header(fd, "../config.h")
    finally:
        os.close(fd)


def test_rejects_symlink(tmp_path):
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.write_text("SECRET", encoding="utf-8")
    (tmp_path / "config.h").symlink_to(outside)

    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(OSError):
            read_workspace_header(fd, "config.h")
    finally:
        os.close(fd)


def test_rejects_directory_instead_of_header(tmp_path):
    (tmp_path / "config.h").mkdir()

    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises((ValueError, OSError)):
            read_workspace_header(fd, "config.h")
    finally:
        os.close(fd)


def test_rejects_oversized_header(tmp_path):
    (tmp_path / "globals.h").write_bytes(b"x" * (1024 * 1024 + 1))

    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(ValueError, match="1 MiB"):
            read_workspace_header(fd, "globals.h")
    finally:
        os.close(fd)
