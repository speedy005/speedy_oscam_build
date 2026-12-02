import pytest
from pydantic import ValidationError

from app.api.schemas.build import BuildCreate


def test_build_without_source_remains_valid():
    build = BuildCreate(name="Testbuild")
    assert build.source_id is None


def test_build_accepts_source_id():
    build = BuildCreate(name="Testbuild", source_id="oscam-main")
    assert build.source_id == "oscam-main"


def test_build_normalizes_source_id():
    build = BuildCreate(name="Testbuild", source_id="  oscam-main  ")
    assert build.source_id == "oscam-main"


@pytest.mark.parametrize("source_id", ["", "   "])
def test_build_rejects_empty_source_id(source_id):
    with pytest.raises(ValidationError):
        BuildCreate(name="Testbuild", source_id=source_id)
