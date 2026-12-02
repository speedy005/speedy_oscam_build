from fastapi.testclient import TestClient

from app.main import app
from app.api.routes import toolchains


client = TestClient(app)


def test_install_toolchain_success(monkeypatch):
    def fake_install(toolchain_id):
        return {
            "toolchain_id": toolchain_id,
            "installed": True,
            "directory": "/tmp/toolchains/test-toolchain",
            "download": {
                "verified": True,
                "size_bytes": 12345,
                "sha256": "a" * 64,
            },
            "extraction": {
                "verified": True,
            },
        }

    monkeypatch.setattr(toolchains, "install_toolchain", fake_install)

    response = client.post("/api/toolchains/test-toolchain/install")

    assert response.status_code == 201
    data = response.json()
    assert data["toolchain_id"] == "test-toolchain"
    assert data["installed"] is True
    assert data["verified"] is True
    assert data["download_size_bytes"] == 12345
    assert data["sha256"] == "a" * 64


def test_install_toolchain_value_error(monkeypatch):
    def fake_install(toolchain_id):
        raise ValueError("Unbekannte Toolchain")

    monkeypatch.setattr(toolchains, "install_toolchain", fake_install)

    response = client.post("/api/toolchains/unknown/install")

    assert response.status_code == 400
    assert response.json()["detail"] == "Unbekannte Toolchain"


def test_install_toolchain_os_error(monkeypatch):
    def fake_install(toolchain_id):
        raise OSError("Simulierter Dateisystemfehler")

    monkeypatch.setattr(toolchains, "install_toolchain", fake_install)

    response = client.post("/api/toolchains/test-toolchain/install")

    assert response.status_code == 500
    assert response.json()["detail"] == "Ein Dateisystemfehler ist bei der Toolchain-Installation aufgetreten."


def test_check_toolchain_success(monkeypatch):
    def fake_check(toolchain_id):
        return {
            "toolchain_id": toolchain_id,
            "status": "ready",
            "installed": True,
            "compiler_found": True,
            "sysroot_found": True,
            "tools": {},
            "missing_tools": [],
            "linux_headers": {
                "found": True,
                "version": "5.12.1",
            },
            "libc": {
                "found": True,
                "type": "glibc",
                "version": "2.36",
            },
            "dependency_headers": {
                "crypto": {"found": True, "path": "include/openssl/crypto.h"},
                "pcsclite": {"found": False, "path": None},
                "libusb": {"found": True, "path": "include/libusb-1.0/libusb.h"},
                "pthread": {"found": True, "path": "include/pthread.h"},
                "dvbcsa": {"found": False, "path": None},
                "zlib": {"found": True, "path": "include/zlib.h"},
            },
        }

    monkeypatch.setattr(toolchains, "check_toolchain", fake_check)

    response = client.get("/api/toolchains/test-toolchain/check")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ready"
    assert data["compiler_found"] is True
    assert data["sysroot_found"] is True
    assert data["linux_headers"]["version"] == "5.12.1"
    assert data["libc"]["type"] == "glibc"
    assert data["libc"]["version"] == "2.36"
    assert data["dependency_headers"]["crypto"]["found"] is True
    assert data["dependency_headers"]["pcsclite"]["found"] is False
    assert data["dependency_headers"]["libusb"]["path"] == "include/libusb-1.0/libusb.h"

def test_check_toolchain_invalid_id(monkeypatch):
    def fake_check(toolchain_id):
        raise ValueError("Ungültige Toolchain-ID.")

    monkeypatch.setattr(toolchains, "check_toolchain", fake_check)

    response = client.get("/api/toolchains/invalid/check")

    assert response.status_code == 400
    assert response.json()["detail"] == "Ungültige Toolchain-ID."
