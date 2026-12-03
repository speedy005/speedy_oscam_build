"""Default SpeedyNitro Button operation for a managed WSL installation."""

from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
import time
from enum import Enum


_COMMIT = "2b00e4f5538ef5f41ee155adf1c3dcd644e9d0cf"
_ASSETS = "Speedy_GitHub_Release_v0.1.1_FINAL_20261130_231747"
_BASELINES = {"0.1.1": _ASSETS, "0.1.2": "Speedy_GitHub_Release_v0.1.2"}



class ButtonAction(str, Enum):
    STARTED = "started"


class ManagedBackend:
    def __init__(self, program, log, version):
        self.program = program
        self.log = log
        self.version = version
        self.process = None

    def start(self):
        from updater.listener_identity import observe_listener, read_process_identity

        with socket.socket() as test:
            if test.connect_ex(("127.0.0.1", 8765)) == 0:
                raise RuntimeError("Port 8765 ist bereits belegt.")
        command = [
            "/usr/bin/python3", "-B", "-m", "installer.managed_launcher",
            "--patch-manager-root", str(self.program.parent), "--start",
        ]
        with self.log.open("ab") as stream:
            self.process = subprocess.Popen(
                command, cwd=self.program, stdout=stream, stderr=subprocess.STDOUT,
                start_new_session=True,
                env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LANG": "C.UTF-8"},
            )
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline and self.process.poll() is None:
            try:
                identity = read_process_identity(self.process.pid)
                listener = observe_listener(identity)
                if listener is None:
                    time.sleep(0.1)
                    continue
                connection = HTTPConnection("127.0.0.1", 8765, timeout=1)
                try:
                    connection.request("GET", "/api/backend")
                    response = connection.getresponse()
                    body = response.read(16385)
                    if response.status != 200 or len(body) > 16384:
                        continue
                    payload = json.loads(body)
                    if (
                        isinstance(payload, dict) and payload.get("version") == self.version
                        and payload.get("path") == str(self.program)
                        and observe_listener(identity) == listener
                    ):
                        return True
                finally:
                    connection.close()
            except (OSError, ValueError, HTTPException):
                pass
            time.sleep(0.1)
        return False

    def stop(self):
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGINT)
        self.process.wait(timeout=20)
        self.process = None


class NativeButtonUpdate:
    def __init__(self, root, *, expected_version="0.1.2", expected_commit=_COMMIT, opener=None):
        self.root = root
        self.expected_version = expected_version
        self.expected_commit = expected_commit
        self.opener = opener
        self.backend = None

    def __call__(self):
        from app.core.installation_layout import _trusted_production_home
        from installer.backup_restore_service import BackupRestoreService
        from installer.foundation import installer_control_root
        from installer.installation_receipt import (
            read_bound_local_program_manifest, read_installation_integrity,
            read_installation_receipt,
        )
        from installer.release_manifest import manifest_bytes
        from updater.atomic_program_update import ExchangeResult, JOURNAL
        from installer.download_storage import _open_private_directory
        from updater.native_target_provisioning import provision_managed_target
        from updater.staged_update import update_staged_installation

        home = _trusted_production_home()
        program = home / ".local/opt/speedy/speedy_oscam_build"
        runtime = home / ".local/share/speedy-oscam-build"
        control = installer_control_root(home)
        history = runtime.parent.parent / "state" / "speedy-oscam-build"
        history.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(_open_private_directory(history))
        attempt = Path(mkdtemp(prefix="button-update-", dir=history))
        self.backend = ManagedBackend(program, attempt / "backend.log", self.expected_version)
        installed_version = (program / "VERSION").read_text(encoding="ascii").strip()
        recovering = os.path.lexists(program.parent / JOURNAL)
        if installed_version == self.expected_version and not recovering:
            if self.backend.start():
                return ButtonAction.STARTED
            self.backend.stop()
            raise RuntimeError(f"SpeedyNitro {self.expected_version} wurde nicht startbereit. Protokoll: {self.backend.log}")

        baseline_version = installed_version
        if recovering and installed_version == self.expected_version:
            incoming = program.with_name(f".speedy-installed-incoming-{self.expected_version}")
            baseline_version = (incoming / "VERSION").read_text(encoding="ascii").strip()
        if baseline_version not in _BASELINES:
            raise RuntimeError(f"Nicht unterstützte SpeedyNitro-Version: {baseline_version}")
        assets = self.root / _BASELINES[baseline_version]
        original = (assets / "release-manifest.json").read_bytes()
        controls = [control]
        if recovering:
            controls.append(control.with_name(control.name + f".speedy-incoming-{self.expected_version}"))
        for candidate in controls:
            receipt = read_installation_receipt(candidate) if os.path.lexists(candidate) else None
            if receipt is None or receipt.integrity_sha256 is None:
                continue
            raw = read_installation_integrity(candidate, receipt.integrity_sha256)
            manifest = read_bound_local_program_manifest(raw, receipt)
            if manifest.version == baseline_version:
                original = manifest_bytes(manifest)
                break
        roots = {name: attempt / name for name in ("control", "archives", "preparation", "downloads")}
        for path in roots.values():
            path.mkdir(mode=0o700)
        with TemporaryDirectory(prefix=".speedy-target-home.", dir=home) as stage:
            result = update_staged_installation(
                BackupRestoreService(program, runtime, roots["control"], roots["archives"]),
                roots["preparation"], roots["downloads"],
                installed_document=original,
                installed_metadata=(assets / "release-metadata.json").read_bytes(),
                installed_signature=(assets / "release-metadata.sig").read_bytes(),
                expected_commit=self.expected_commit, expected_version=self.expected_version,
                opener=self.opener, start_target=lambda _: self.backend.start(),
                stop_target=self.backend.stop, target_home=Path(stage),
                provision_target=provision_managed_target, confirmed=True,
            )
        if result is ExchangeResult.UPDATED and not self.backend.start():
            self.backend.stop()
            raise RuntimeError("Update abgeschlossen, aber der anschließende Backend-Start ist fehlgeschlagen.")
        return result


def button_operation(root, distribution=None, linux_user=None):
    root = Path(root)
    if not (root / _ASSETS / "release-metadata.sig").is_file():
        return None
    if os.name == "posix":
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from updater.native_target_provisioning import wsl_provisioner_available

        if wsl_provisioner_available():
            return NativeButtonUpdate(root)
        return None
    if os.name != "nt":
        return None
    executable = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/wsl.exe"
    if not executable.is_file():
        return None

    def run():
        command = [str(executable)]
        if distribution:
            command.extend(("--distribution", distribution))
        if linux_user:
            command.extend(("--user", linux_user))
        converted = subprocess.run(
            [*command, "--exec", "/usr/bin/wslpath", "-a", "-u", str(root)],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()
        bootstrap = Path(converted).parent / "speedy_oscam_build" / "run_speedy.py"
        result = subprocess.run(
            [*command, "--cd", converted, "--exec", "/usr/bin/python3", "-I", "-S", "-B",
             bootstrap.as_posix(), "button-update"],
            capture_output=True, text=True, timeout=900,
        )
        if result.returncode:
            raise RuntimeError(result.stderr.strip()[-3000:])
        return result.stdout.strip()

    return run


if __name__ == "__main__":
    print(NativeButtonUpdate(Path.cwd())().value, flush=True)
