"""Tests for read-only OSCam configuration inspection."""

from pathlib import Path

import pytest

from app.services.build_engine.config_options import read_enabled_options


def test_reads_active_definitions(tmp_path: Path):
    (tmp_path / "config.h").write_text(
        "#define WEBIF 1\n"
        "#define HAVE_DVBAPI 1\n"
        "//#define IPV6SUPPORT 1\n"
        "#define WITH_EMU 0\n",
        encoding="utf-8",
    )

    assert read_enabled_options(tmp_path) == frozenset({
        "WEBIF",
        "HAVE_DVBAPI",
    })


def test_ignores_comments_and_similar_names(tmp_path: Path):
    (tmp_path / "config.h").write_text(
        "//#define WEBIF 1\n"
        "/* #define WITH_EMU 1 */\n"
        "#define WEBIF_LIVELOG 1\n"
        "#define WEBIF 10\n",
        encoding="utf-8",
    )

    assert read_enabled_options(tmp_path) == frozenset({
        "WEBIF_LIVELOG",
    })


def test_missing_config_is_not_silently_accepted(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        read_enabled_options(tmp_path)


def test_maps_config_to_nitro_filename_options():
    from app.services.build_engine.config_options import (
        options_for_binary_name,
    )

    result = options_for_binary_name(frozenset({
        "WEBIF",
        "HAVE_DVBAPI",
        "WITH_EMU",
        "IPV6SUPPORT",
    }))

    assert result["webif"] is True
    assert result["dvbapi"] is True
    assert result["gxapi"] is False
    assert result["emu"] is True
    assert result["ipv6"] is True
    assert result["icam"] is False


def test_gxapi_takes_precedence_over_dvbapi():
    from app.services.build_engine.config_options import (
        options_for_binary_name,
    )

    result = options_for_binary_name(frozenset({
        "HAVE_DVBAPI",
        "CARDREADER_GXAPI",
    }))

    assert result["gxapi"] is True
    assert result["dvbapi"] is False
