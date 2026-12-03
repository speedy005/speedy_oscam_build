"""Prepare a managed release under its final paths in a private WSL mount."""

import os
from pathlib import Path
import shutil
import subprocess

from installer.authenticated_backend_policy import authenticate_backend_policy, read_backend_policy_file
from installer.backend_trust_policy import inspect_backend_policy_match
from installer.release_manifest import manifest_bytes, verify_manifest
from installer.signed_release import verify_authenticated_release_inventory


_WSL = Path("/mnt/c/WINDOWS/System32/wsl.exe")
_MOUNT_INSTALL = r"""
set -eu
uid="$1"
home="$2"
stage="$3"
parent="$4"
runtime="$5"
digest="$6"
entry=$(/usr/bin/getent passwd "$uid")
IFS=: read -r account _ actual_uid _ _ actual_home _ <<EOF
$entry
EOF
test "$actual_uid" = "$uid"
test "$uid" -ne 0
test "$actual_home" = "$home"
test "$home" = "/home/$account"
test "${stage%/*}" = "$home"
case "${stage##*/}" in .speedy-target-home.*) ;; *) exit 20;; esac
/usr/bin/python3 -I -S -B - "$uid" "$home" "$stage" <<'PYTHON'
import ctypes
import os
import stat
import sys

uid, home, stage = sys.argv[1:]
flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
base_fd = os.open("/home", flags)
home_fd = os.open(os.path.basename(home), flags, dir_fd=base_fd)
stage_fd = os.open(os.path.basename(stage), flags, dir_fd=home_fd)
info = os.fstat(stage_fd)
if os.fstat(home_fd).st_uid != int(uid) or (info.st_uid, stat.S_IMODE(info.st_mode)) != (int(uid), 0o700):
    raise SystemExit("Unsafe target home.")
libc = ctypes.CDLL(None, use_errno=True)
libc.mount.argtypes = (
    ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_void_p,
)
source = os.fsencode(f"/proc/self/fd/{stage_fd}")
destination = os.fsencode(f"/proc/self/fd/{home_fd}")
if libc.mount(source, destination, None, 4096, None) != 0:
    error = ctypes.get_errno()
    raise OSError(error, os.strerror(error))
PYTHON
cd "$home/input-release"
exec /usr/sbin/runuser -u "$account" -- /usr/bin/python3 -B -c '
from pathlib import Path
import sys
from installer.installation_controller import execute_local_installation_workflow
from installer.release_manifest import parse_manifest

root = Path.cwd()
manifest = parse_manifest(root.with_name("input-manifest.json").read_bytes())
parent = Path(sys.argv[1])
parent.mkdir(mode=0o700, parents=True)
execute_local_installation_workflow(
    root, manifest, parent, runtime_root=Path(sys.argv[2]),
    expected_backend_sha256=sys.argv[3], confirmed=True,
)
' "$parent" "$runtime" "$digest"
"""


def wsl_provisioner_available():
    return bool(os.environ.get("WSL_DISTRO_NAME")) and _WSL.is_file()


def provision_managed_target(target_home, release, layout):
    """Run the release's normal installer as the owning, unprivileged user."""
    manifest = verify_authenticated_release_inventory(release.signed)
    verified = release.signed.prepared.verified
    backend_policy = authenticate_backend_policy(
        release.signed, read_backend_policy_file(verified.root)
    )
    digest = inspect_backend_policy_match(backend_policy)

    source = target_home / "input-release"
    shutil.copytree(verified.root, source)
    verify_manifest(source, manifest)
    (target_home / "input-manifest.json").write_bytes(manifest_bytes(manifest))

    home = target_home.parent
    result = subprocess.run(
        [
            str(_WSL), "--distribution", os.environ["WSL_DISTRO_NAME"],
            "--user", "root", "--cd", "/tmp", "--exec",
            "/usr/bin/unshare", "--mount", "--propagation", "private",
            "/bin/bash", "-c", _MOUNT_INSTALL, "speedynitro-target",
            str(os.geteuid()), str(home), str(target_home),
            str(layout.program_root.parent), str(layout.runtime_root), digest,
        ],
        capture_output=True, timeout=600,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Zielinstallation fehlgeschlagen (Exit {result.returncode}): {detail[-3000:]}")
