import hashlib
import socket

from dataclasses import replace
from unittest.mock import Mock

from app.services.toolchain_manager.download_catalog import (
    ToolchainDownload,
)
from app.services.toolchain_manager.verified_downloader import (
    ToolchainDownloadUnavailable,
)
from app.services.download_engine.response import (
    DownloadResponse,
)
from app.services.download_engine.providers import (
    ProviderPolicyError,
)
from app.services.download_engine.streaming import (
    StreamIntegrityError,
)

from pathlib import Path

import pytest

from app.services.toolchain_manager import installer


DATA = b"synthetic toolchain archive"

ENTRY = ToolchainDownload(
    toolchain_id="test_toolchain",
    version="1.0.0",
    provider="speedy005",
    url="https://github.com/test/archive.tar.xz",
    filename="archive.tar.xz",
    sha256=hashlib.sha256(DATA).hexdigest(),
    size_bytes=len(DATA),
)


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real network access forbidden.")

    for name in (
        "socket",
        "getaddrinfo",
        "create_connection",
    ):
        monkeypatch.setattr(socket, name, forbidden)


def setup_installer(monkeypatch, tmp_path):
    toolchain_root = tmp_path / "toolchains"

    monkeypatch.setattr(
        installer, "TOOLCHAIN_DIR", toolchain_root
    )

    monkeypatch.setattr(
        installer,
        "list_toolchains",
        lambda: [{
            "id": "test_toolchain",
            "extract_strip": 1,
        }],
    )

    monkeypatch.setattr(
        installer,
        "load_download_catalog",
        lambda: (ENTRY,),
    )

    monkeypatch.setattr(
        installer,
        "resolve_addresses",
        lambda *args: ["93.184.216.34"],
    )

    def fake_transport(target):
        return DownloadResponse(
            status=200,
            headers={"Content-Length": str(len(DATA))},
            chunks=[DATA],
        )

    def fake_extract(
        archive, destination, target_name, strip_components
    ):
        assert archive.read_bytes() == DATA
        assert strip_components == 1

        staged = destination / target_name
        staged.mkdir()

        (staged / "compiler").write_text("new compiler")

        return {
            "directory": str(staged),
            "verified": True,
        }

    monkeypatch.setattr(
        installer, "verified_transport", fake_transport
    )

    monkeypatch.setattr(
        installer, "extract_toolchain", fake_extract
    )

    return toolchain_root


def test_successful_installation(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)

    result = installer.install_toolchain("test_toolchain")

    target = root / "test_toolchain"
    assert result["installed"] is True
    assert (target / "compiler").read_text() == "new compiler"
    assert not list(root.glob(".toolchain-install-*"))


def test_download_failure_preserves_existing_installation(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)
    target = root / "test_toolchain"
    target.mkdir(parents=True)
    (target / "compiler").write_text("old compiler")

    def fail_download(*args, **kwargs):
        raise ValueError("simulierter Downloadfehler")

    monkeypatch.setattr(installer, "verified_transport", fail_download)

    with pytest.raises(ValueError, match="Downloadfehler"):
        installer.install_toolchain("test_toolchain")

    assert (target / "compiler").read_text() == "old compiler"


def test_extraction_failure_preserves_existing_installation(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)
    target = root / "test_toolchain"
    target.mkdir(parents=True)
    (target / "compiler").write_text("old compiler")

    def fail_extract(*args, **kwargs):
        raise ValueError("simulierter Extraktionsfehler")

    monkeypatch.setattr(installer, "extract_toolchain", fail_extract)

    with pytest.raises(ValueError, match="Extraktionsfehler"):
        installer.install_toolchain("test_toolchain")

    assert (target / "compiler").read_text() == "old compiler"


def test_failed_replacement_restores_old_installation(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)
    target = root / "test_toolchain"
    target.mkdir(parents=True)
    (target / "compiler").write_text("old compiler")

    original_replace = installer.os.replace
    failed = False

    def fail_second_replace(source, destination):
        nonlocal failed
        source = Path(source)
        destination = Path(destination)

        if source.name == "test_toolchain" and destination == target and not failed:
            failed = True
            raise OSError("simulierter Austauschfehler")

        return original_replace(source, destination)

    monkeypatch.setattr(installer.os, "replace", fail_second_replace)

    with pytest.raises(OSError, match="Austauschfehler"):
        installer.install_toolchain("test_toolchain")

    assert (target / "compiler").read_text() == "old compiler"
    assert not list(root.glob(".toolchain-install-*"))


def assert_blocked_before_network(
    monkeypatch, root, expected_error, **kwargs
):
    dns = Mock()
    transport = Mock()
    extract = Mock()

    monkeypatch.setattr(
        installer, "resolve_addresses", dns
    )
    monkeypatch.setattr(
        installer, "verified_transport", transport
    )
    monkeypatch.setattr(
        installer, "extract_toolchain", extract
    )

    with pytest.raises(expected_error):
        installer.install_toolchain(
            "test_toolchain", **kwargs
        )

    dns.assert_not_called()
    transport.assert_not_called()
    extract.assert_not_called()

    assert not root.exists()


def test_empty_download_catalog(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)

    monkeypatch.setattr(
        installer, "load_download_catalog", lambda: ()
    )

    from app.services.toolchain_manager import download_catalog

    monkeypatch.setattr(
        download_catalog,
        "load_toolchain_sources",
        lambda: (),
    )

    assert_blocked_before_network(
        monkeypatch,
        root,
        download_catalog.DownloadCatalogError,
    )

    with pytest.raises(
        download_catalog.DownloadCatalogError,
        match="^Original toolchain source unavailable[.]$",
    ):
        installer.install_toolchain("test_toolchain")

    print("Both download catalogs empty: OK")
    print("Missing original source rejected: OK")
    print("Network and extraction blocked: OK")


def test_download_limit(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)

    assert_blocked_before_network(
        monkeypatch,
        root,
        ValueError,
        max_download_bytes=len(DATA) - 1,
    )


def test_unknown_provider(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)

    entry = replace(ENTRY, provider="unknown")

    monkeypatch.setattr(
        installer, "load_download_catalog", lambda: (entry,)
    )

    assert_blocked_before_network(
        monkeypatch, root, ProviderPolicyError
    )


def test_unauthorized_host(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)

    entry = replace(
        ENTRY,
        url="https://example.org/archive.tar.xz",
    )

    monkeypatch.setattr(
        installer, "load_download_catalog", lambda: (entry,)
    )

    assert_blocked_before_network(
        monkeypatch, root, ProviderPolicyError
    )


def test_unsupported_archive(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)

    entry = replace(
        ENTRY,
        filename="archive.zip",
        url="https://github.com/test/archive.zip",
    )

    monkeypatch.setattr(
        installer, "load_download_catalog", lambda: (entry,)
    )

    assert_blocked_before_network(
        monkeypatch, root, ValueError
    )


def test_wrong_checksum_preserves_installation(
    tmp_path, monkeypatch
):
    root = setup_installer(monkeypatch, tmp_path)

    target = root / "test_toolchain"
    target.mkdir(parents=True)

    (target / "compiler").write_text("old compiler")

    entry = replace(ENTRY, sha256="0" * 64)

    monkeypatch.setattr(
        installer, "load_download_catalog", lambda: (entry,)
    )

    extract = Mock()

    monkeypatch.setattr(
        installer, "extract_toolchain", extract
    )

    with pytest.raises(StreamIntegrityError):
        installer.install_toolchain("test_toolchain")

    extract.assert_not_called()

    assert (target / "compiler").read_text() == "old compiler"
    assert not list(root.glob(".toolchain-install-*"))


def test_verified_download_metadata(tmp_path, monkeypatch):
    setup_installer(monkeypatch, tmp_path)

    result = installer.install_toolchain("test_toolchain")
    download = result["download"]

    assert download["verified"] is True
    assert download["sha256"] == ENTRY.sha256
    assert download["size_bytes"] == len(DATA)
    assert download["version"] == ENTRY.version
    assert download["provider"] == ENTRY.provider
    assert download["final_url"] == ENTRY.url
    assert download["redirect_count"] == 0


def test_invalid_download_limit(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)

    assert_blocked_before_network(
        monkeypatch,
        root,
        ValueError,
        max_download_bytes=True,
    )


def test_installation_metadata_published(tmp_path, monkeypatch):
    from app.services.toolchain_manager.installation_metadata import (
        read_metadata,
    )

    root = setup_installer(monkeypatch, tmp_path)

    installer.install_toolchain("test_toolchain")

    metadata = read_metadata(
        root / "test_toolchain",
        expected_id=ENTRY.toolchain_id,
    )

    assert metadata is not None
    assert metadata.version == ENTRY.version
    assert metadata.provider == ENTRY.provider
    assert metadata.sha256 == ENTRY.sha256
    assert metadata.size_bytes == ENTRY.size_bytes


def test_update_replaces_metadata(tmp_path, monkeypatch):
    from app.services.toolchain_manager.installation_metadata import (
        create_metadata,
        write_metadata,
        read_metadata,
    )

    root = setup_installer(monkeypatch, tmp_path)
    target = root / "test_toolchain"
    target.mkdir(parents=True)

    old = create_metadata(replace(ENTRY, version="0.9.0"))

    write_metadata(target, old)
    (target / "compiler").write_text("old compiler")

    installer.install_toolchain("test_toolchain")

    assert read_metadata(target).version == ENTRY.version
    assert (target / "compiler").read_text() == "new compiler"


def test_metadata_failure_preserves_old_installation(
    tmp_path, monkeypatch
):
    from app.services.toolchain_manager.installation_metadata import (
        create_metadata,
        write_metadata,
        read_metadata,
    )

    root = setup_installer(monkeypatch, tmp_path)
    target = root / "test_toolchain"
    target.mkdir(parents=True)

    old = create_metadata(replace(ENTRY, version="0.9.0"))

    write_metadata(target, old)
    (target / "compiler").write_text("old compiler")

    def fail_metadata(*args, **kwargs):
        raise OSError("Simulated metadata write failure.")

    monkeypatch.setattr(
        installer, "write_metadata", fail_metadata
    )

    with pytest.raises(OSError, match="metadata write failure"):
        installer.install_toolchain("test_toolchain")

    assert read_metadata(target) == old
    assert (target / "compiler").read_text() == "old compiler"
    assert not list(root.glob(".toolchain-install-*"))


def test_archive_metadata_collision(tmp_path, monkeypatch):
    from app.services.toolchain_manager.installation_metadata import (
        METADATA_FILENAME,
    )

    root = setup_installer(monkeypatch, tmp_path)
    original_extract = installer.extract_toolchain

    def extract_with_metadata(*args, **kwargs):
        result = original_extract(*args, **kwargs)

        from pathlib import Path

        staged = Path(result["directory"])

        (staged / METADATA_FILENAME).write_text(
            '{"untrusted": true}'
        )

        return result

    monkeypatch.setattr(
        installer, "extract_toolchain", extract_with_metadata
    )

    with pytest.raises(FileExistsError):
        installer.install_toolchain("test_toolchain")

    assert not (root / "test_toolchain").exists()
    assert not list(root.glob(".toolchain-install-*"))



def test_real_installer_api_contract(tmp_path, monkeypatch):
    from app.api.routes import toolchains

    root = setup_installer(monkeypatch, tmp_path)

    monkeypatch.setattr(
        toolchains,
        "install_toolchain",
        installer.install_toolchain,
    )

    result = toolchains.toolchain_install(
        "test_toolchain"
    )

    assert result["installed"] is True
    assert result["verified"] is True
    assert result["sha256"] == ENTRY.sha256
    assert result["download_size_bytes"] == len(DATA)
    assert result["toolchain_id"] == ENTRY.toolchain_id

    assert (
        root / "test_toolchain" / "compiler"
    ).read_text() == "new compiler"


def test_changed_archive_rejected(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)

    target = root / "test_toolchain"
    target.mkdir(parents=True)
    (target / "compiler").write_text("old compiler")

    original = installer.download_toolchain_archive

    def changed_archive(*args, **kwargs):
        result = original(*args, **kwargs)

        archive = Path(args[1]) / ENTRY.filename
        archive.write_bytes(b"x" * len(DATA))

        return result

    monkeypatch.setattr(
        installer,
        "download_toolchain_archive",
        changed_archive,
    )

    extract = Mock()

    monkeypatch.setattr(
        installer,
        "extract_toolchain",
        extract,
    )

    with pytest.raises(ValueError):
        installer.install_toolchain("test_toolchain")

    extract.assert_not_called()

    assert (
        target / "compiler"
    ).read_text() == "old compiler"

    assert not list(root.glob(".toolchain-install-*"))


def test_unverified_extraction_rejected(tmp_path, monkeypatch):
    root = setup_installer(monkeypatch, tmp_path)

    target = root / "test_toolchain"
    target.mkdir(parents=True)
    (target / "compiler").write_text("old compiler")

    original = installer.extract_toolchain

    def unverified(*args, **kwargs):
        result = original(*args, **kwargs)
        return {**result, "verified": False}

    monkeypatch.setattr(
        installer,
        "extract_toolchain",
        unverified,
    )

    with pytest.raises(
        ValueError,
        match="extraction not verified",
    ):
        installer.install_toolchain("test_toolchain")

    assert (
        target / "compiler"
    ).read_text() == "old compiler"

    assert not list(root.glob(".toolchain-install-*"))


@pytest.mark.parametrize(
    "mode",
    ["occupied", "symlink", "restore_failure"],
)
def test_complete_installer_rollback(
    tmp_path, monkeypatch, mode
):
    root = setup_installer(monkeypatch, tmp_path)

    target = root / "test_toolchain"
    target.mkdir(parents=True)
    (target / "compiler").write_text("old compiler")

    original_replace = installer.os.replace

    def simulated_replace(source, destination):
        source = Path(source)
        destination = Path(destination)

        if (
            source.parent.name == "staging"
            and destination == target
        ):
            if mode == "occupied":
                target.mkdir()
                (target / "foreign.txt").write_text(
                    "foreign"
                )

            elif mode == "symlink":
                target.symlink_to(root / "missing")

            raise OSError("Simulated activation failure.")

        if (
            mode == "restore_failure"
            and source.name == "previous-installation"
            and destination == target
        ):
            raise OSError("Simulated restore failure.")

        return original_replace(source, destination)

    monkeypatch.setattr(
        installer.os,
        "replace",
        simulated_replace,
    )

    with pytest.raises(RuntimeError):
        installer.install_toolchain("test_toolchain")

    backups = list(
        root.glob(
            ".toolchain-install-*/previous-installation"
        )
    )

    assert len(backups) == 1

    assert (
        backups[0] / "compiler"
    ).read_text() == "old compiler"

    if mode == "occupied":
        assert (
            target / "foreign.txt"
        ).read_text() == "foreign"

    if mode == "symlink":
        assert target.is_symlink()
