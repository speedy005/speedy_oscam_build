from app.services.dependency_installer import create_installation_preview


def test_ubuntu_missing_dependencies_are_mapped():
    result = create_installation_preview({
        "package_manager": "apt-get",
        "operating_system": {"id": "ubuntu"},
        "missing": ["git", "crypto.h"],
    })

    assert result["supported"] is True
    assert result["installation_performed"] is False
    assert result["approval_required"] is True

    packages = {item["name"] for item in result["packages"]}
    assert packages == {"git", "libssl-dev"}


def test_unknown_dependencies_are_not_guessed():
    result = create_installation_preview({
        "package_manager": "apt-get",
        "operating_system": {"id": "ubuntu"},
        "missing": ["unknown-special-library"],
    })

    assert result["unmapped"] == ["unknown-special-library"]
    assert result["command_preview"] is None


def test_unsupported_distribution_is_rejected():
    result = create_installation_preview({
        "package_manager": "dnf",
        "operating_system": {"id": "fedora"},
        "missing": ["git"],
    })

    assert result["supported"] is False
    assert result["command_preview"] is None
    assert result["installation_performed"] is False


def test_empty_installation_preview():
    result = create_installation_preview({
        "package_manager": "apt-get",
        "operating_system": {"id": "ubuntu"},
        "missing": [],
    })

    assert result["packages"] == []
    assert result["command_preview"] is None
