from pathlib import Path

import pytest

from app.core.installation_layout import InstallationLayout
from app.core.instance_lock import InstanceBusyError
from installer.foundation import (
    REQUIRED_PROGRAM_FILES,
    REQUIRED_ENVIRONMENT_FILES,
    inspect_installation,
    installer_control_root,
    installation_lock,
)


@pytest.fixture
def layout(tmp_path):
    return InstallationLayout(
        tmp_path / "Speedy Build",
        tmp_path / "runtime",
    )


@pytest.fixture
def complete_layout(layout):
    for relative in (
        REQUIRED_PROGRAM_FILES
        + REQUIRED_ENVIRONMENT_FILES
    ):
        path = layout.program_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("test", encoding="ascii")

    layout.version_file.write_text(
        "0.1.0" + chr(10),
        encoding="ascii",
    )

    layout.python.chmod(0o700)

    return layout


def test_missing_installation(layout):
    result = inspect_installation(layout)

    assert result["status"] == "not_installed"
    assert not layout.program_root.exists()
    assert result["installation_performed"] is False


def test_empty_installation(layout):
    layout.program_root.mkdir()

    result = inspect_installation(layout)

    assert result["status"] == "incomplete"
    assert set(result["missing"]) == set(
        REQUIRED_PROGRAM_FILES
        + REQUIRED_ENVIRONMENT_FILES
    )


def test_complete_layout_requires_verification(complete_layout):
    result = inspect_installation(complete_layout)

    assert result["status"] == "verification_required"
    assert result["version"] == "0.1.0"
    assert result["verified"] is False


@pytest.mark.parametrize(
    "relative",
    REQUIRED_PROGRAM_FILES + REQUIRED_ENVIRONMENT_FILES,
)
def test_missing_required_file(complete_layout, relative):
    (complete_layout.program_root / relative).unlink()

    result = inspect_installation(complete_layout)

    assert result["status"] == "incomplete"
    assert relative in result["missing"]


def test_invalid_version(complete_layout):
    complete_layout.version_file.write_text("invalid")

    result = inspect_installation(complete_layout)

    assert result["status"] == "unsafe"
    assert "VERSION" in result["invalid"]


def test_nonexecutable_python(complete_layout):
    complete_layout.python.chmod(0o600)

    result = inspect_installation(complete_layout)

    assert result["status"] == "unsafe"
    assert ".venv/bin/python" in result["invalid"]


def test_directory_instead_of_file(complete_layout):
    path = complete_layout.version_file
    path.unlink()
    path.mkdir()

    assert inspect_installation(
        complete_layout
    )["status"] == "unsafe"


def test_program_symlink_rejected(complete_layout, tmp_path):
    target = tmp_path / "external-version"
    target.write_text("0.1.0")

    complete_layout.version_file.unlink()
    complete_layout.version_file.symlink_to(target)

    assert inspect_installation(
        complete_layout
    )["status"] == "unsafe"


def test_environment_directory_symlink_rejected(
    complete_layout, tmp_path
):
    environment = complete_layout.virtual_environment
    external = tmp_path / "external-environment"

    environment.rename(external)
    environment.symlink_to(external)

    assert inspect_installation(
        complete_layout
    )["status"] == "unsafe"


def test_interpreter_symlink_allowed(complete_layout, tmp_path):
    target = tmp_path / "system-python"
    target.write_bytes(b"test")
    target.chmod(0o700)

    complete_layout.python.unlink()
    complete_layout.python.symlink_to(target)

    result = inspect_installation(complete_layout)

    assert result["status"] == "verification_required"
    assert result["verified"] is False


def test_invalid_layout_type():
    with pytest.raises(ValueError):
        inspect_installation(None)


def test_control_root(tmp_path):
    assert installer_control_root(tmp_path) == (
        tmp_path / ".local" / "state"
        / "speedy-oscam-build" / "installer"
    )


def test_control_root_default():
    assert installer_control_root() == (
        Path.home() / ".local" / "state"
        / "speedy-oscam-build" / "installer"
    )


@pytest.mark.parametrize(
    "home",
    [Path("/"), Path("relative"), Path("/tmp/../home")],
)
def test_invalid_control_root(home):
    with pytest.raises(ValueError):
        installer_control_root(home)


def test_exclusive_installer_lock(tmp_path):
    root = tmp_path / "control"

    with installation_lock(root):
        with pytest.raises(InstanceBusyError):
            with installation_lock(root):
                pytest.fail("Duplicate installer accepted.")


def test_installer_lock_released(tmp_path):
    root = tmp_path / "control"

    with installation_lock(root):
        pass

    with installation_lock(root):
        pass


def test_installer_lock_released_after_error(tmp_path):
    root = tmp_path / "control"

    with pytest.raises(RuntimeError):
        with installation_lock(root):
            raise RuntimeError("Simulated failure")

    with installation_lock(root):
        pass


def test_unsafe_control_permissions(tmp_path):
    root = tmp_path / "control"
    root.mkdir(mode=0o755)
    root.chmod(0o755)

    with pytest.raises(ValueError):
        with installation_lock(root):
            pytest.fail("Unsafe control directory accepted.")


def test_relative_lock_rejected():
    with pytest.raises(ValueError):
        with installation_lock(Path("relative")):
            pytest.fail("Relative lock accepted.")
