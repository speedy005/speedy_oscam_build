from pathlib import Path
import platform
import re
import shutil
import subprocess


REQUIRED_BINARIES = [
    "dialog", "grep", "gawk", "wget", "tar", "bzip2", "git",
    "bc", "xz", "upx", "patch", "gcc", "g++", "make",
    "automake", "autoconf", "libtool", "jq", "scp", "sshpass",
    "openssl", "dos2unix", "curl",
]

REQUIRED_HEADERS = [
    "crypto.h", "libusb.h", "pcsclite.h",
    "pthread.h", "opensslconf.h", "dvbcsa.h",
]

REQUIRED_LIBRARIES = ["libccidtwin.so"]

MIN_UPX_VERSION = (3, 91)
AUTOCONF_ARCHIVE_MARKER = Path(
    "/usr/share/aclocal/ax_absolute_header.m4"
)


def _find_file(filename: str, directories: list[Path]) -> str | None:
    for directory in directories:
        if not directory.exists():
            continue

        try:
            for candidate in directory.rglob(filename):
                if candidate.is_file():
                    return str(candidate)
        except (OSError, PermissionError):
            continue

    return None


def _read_os_release() -> dict:
    result = {}

    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if "=" not in line:
                continue

            key, value = line.split("=", 1)
            result[key] = value.strip().strip('"').strip("'")
    except OSError:
        pass

    return result


def _detect_package_manager() -> str | None:
    for name in ("apt-get", "dnf", "yum", "pacman", "zypper"):
        path = shutil.which(name)
        if path:
            return name

    return None


def _check_upx() -> dict:
    path = shutil.which("upx")

    if not path:
        return {
            "name": "upx",
            "available": False,
            "path": None,
            "version": None,
            "minimum_version": "3.91",
            "compatible": False,
        }

    try:
        result = subprocess.run(
            [path, "-V"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        output = result.stdout + "\n" + result.stderr
        match = re.search(r"\b(\d+)\.(\d+)(?:\.(\d+))?", output)

        if result.returncode == 0 and match:
            version_tuple = tuple(
                int(part) if part is not None else 0
                for part in match.groups()
            )
            version = ".".join(str(part) for part in version_tuple)
            compatible = version_tuple >= (*MIN_UPX_VERSION, 0)
        else:
            version = None
            compatible = False

    except (OSError, subprocess.TimeoutExpired):
        version = None
        compatible = False

    return {
        "name": "upx",
        "available": True,
        "path": path,
        "version": version,
        "minimum_version": "3.91",
        "compatible": compatible,
    }


def run_system_check() -> dict:
    os_info = _read_os_release()
    architecture = platform.machine()
    package_manager = _detect_package_manager()

    binaries = []

    for name in REQUIRED_BINARIES:
        if name == "upx":
            binaries.append(_check_upx())
            continue

        path = shutil.which(name)
        binaries.append({
            "name": name,
            "available": path is not None,
            "path": path,
        })

    include_dirs = [
        Path("/usr/include"),
        Path("/usr/local/include"),
    ]

    headers = []

    for name in REQUIRED_HEADERS:
        path = _find_file(name, include_dirs)
        headers.append({
            "name": name,
            "available": path is not None,
            "path": path,
        })

    library_dirs = [
        Path("/usr/lib"),
        Path("/usr/lib32"),
        Path("/usr/lib64"),
        Path("/usr/local/lib"),
        Path("/lib"),
        Path("/lib32"),
        Path("/lib64"),
    ]

    libraries = []

    for name in REQUIRED_LIBRARIES:
        path = _find_file(name, library_dirs)
        libraries.append({
            "name": name,
            "available": path is not None,
            "path": path,
        })

    if architecture == "x86_64":
        zlib_paths = [
            Path("/usr/lib/libz.so"),
            Path("/usr/lib32/libz.so.1"),
        ]
        zlib_path = next(
            (str(path) for path in zlib_paths if path.is_file()),
            None,
        )
        libraries.append({
            "name": "zlib32",
            "available": zlib_path is not None,
            "path": zlib_path,
        })

    build_tools = [{
        "name": "autoconf-archive",
        "available": AUTOCONF_ARCHIVE_MARKER.is_file(),
        "path": (
            str(AUTOCONF_ARCHIVE_MARKER)
            if AUTOCONF_ARCHIVE_MARKER.is_file()
            else None
        ),
    }]

    categories = {
        "binaries": binaries,
        "headers": headers,
        "libraries": libraries,
        "build_tools": build_tools,
    }

    missing = [
        item["name"]
        for entries in categories.values()
        for item in entries
        if not item["available"]
        or item.get("compatible") is False
    ]

    return {
        "operating_system": {
            "name": os_info.get("NAME", platform.system()),
            "version": os_info.get("VERSION", platform.version()),
            "version_id": os_info.get("VERSION_ID"),
            "codename": os_info.get("VERSION_CODENAME"),
            "id": os_info.get("ID"),
            "id_like": os_info.get("ID_LIKE"),
        },
        "architecture": architecture,
        "platform": platform.platform(),
        "package_manager": package_manager,
        "status": "ok" if not missing else "missing_dependencies",
        "categories": categories,
        "missing": missing,
        "automatic_installation": False,
    }
