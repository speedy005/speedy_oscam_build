"""Offline tests for independent runtime directory layouts."""

from types import SimpleNamespace

import pytest

from app.core.instance_lock import InstanceLockError
from app.core.runtime_layout import (
    WRITABLE_DIRECTORIES,
    validate_runtime_layout,
)


@pytest.fixture
def configuration(tmp_path):
    root = tmp_path / "runtime"

    return SimpleNamespace(
        DATA_DIR=root,
        **{
            name: root / name.lower()
            for name in WRITABLE_DIRECTORIES
        },
    )


def test_valid_runtime_layout(configuration):
    assert validate_runtime_layout(configuration) == (
        configuration.DATA_DIR
    )


@pytest.mark.parametrize("name", WRITABLE_DIRECTORIES)
def test_external_directory_rejected(
    configuration, tmp_path, name
):
    setattr(configuration, name, tmp_path / "external")

    with pytest.raises(InstanceLockError, match=name):
        validate_runtime_layout(configuration)


def test_runtime_root_as_child_rejected(configuration):
    configuration.LOG_DIR = configuration.DATA_DIR

    with pytest.raises(InstanceLockError):
        validate_runtime_layout(configuration)


def test_duplicate_directories_rejected(configuration):
    configuration.LOG_DIR = configuration.ARTIFACT_DIR

    with pytest.raises(InstanceLockError, match="Overlapping"):
        validate_runtime_layout(configuration)


def test_nested_directories_rejected(configuration):
    configuration.LOG_DIR = (
        configuration.ARTIFACT_DIR / "logs"
    )

    with pytest.raises(InstanceLockError, match="Overlapping"):
        validate_runtime_layout(configuration)


def test_external_symlink_rejected(configuration, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()

    configuration.DATA_DIR.mkdir()
    configuration.LOG_DIR.symlink_to(
        outside, target_is_directory=True
    )

    with pytest.raises(InstanceLockError, match="LOG_DIR"):
        validate_runtime_layout(configuration)


def test_validation_does_not_create_directories(configuration):
    validate_runtime_layout(configuration)

    assert not configuration.DATA_DIR.exists()
