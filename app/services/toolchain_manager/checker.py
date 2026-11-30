import os
import re
from pathlib import Path

from app.core.config import TOOLCHAIN_DIR
from app.services.toolchain_catalog import list_toolchains
from app.services.toolchain_manager.capabilities import get_compiler_capability_probe
from app.services.toolchain_manager.oesdk_relocation import inspect_oesdk_relocation
from app.services.toolchain_manager.architecture import (
    get_build_architecture,
    get_host_architecture,
    get_target_architecture_hint,
)


_TOOLCHAIN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}$")
_COMPILER_PREFIX_PATTERN = re.compile(r"^[A-Za-z0-9_.+-]+-$")
_SYSROOT_PATTERN = re.compile(r"^[A-Za-z0-9_./+-]+$")

_TOOL_SUFFIXES = {
    "gcc": "gcc",
    "g++": "g++",
    "ld": "ld",
    "ar": "ar",
    "strip": "strip",
    "gdb": "gdb",
}


def _safe_child(root: Path, relative: str) -> Path | None:
    """Resolve a relative path and reject traversal or symlink escapes."""
    candidate_part = Path(relative)

    if candidate_part.is_absolute() or ".." in candidate_part.parts:
        return None

    try:
        candidate = (root / candidate_part).resolve(strict=False)
        candidate.relative_to(root.resolve())
    except (OSError, ValueError, RuntimeError):
        return None

    return candidate



def _detect_linux_headers(sysroot: Path | None) -> dict:
    result = {"found": False, "version": None}
    if sysroot is None:
        return result

    header = _safe_child(sysroot, "include/linux/version.h")
    if header is None or not header.is_file():
        return result

    try:
        content = header.read_text(encoding="ascii", errors="ignore")[:65536]
    except OSError:
        return result

    match = re.search(
        r"^\s*#\s*define\s+LINUX_VERSION_CODE\s+(\d+)\b",
        content,
        re.MULTILINE,
    )
    if not match:
        return result

    code = int(match.group(1))
    major = code >> 16
    minor = (code >> 8) & 0xff
    patch = code & 0xff

    if major == 0:
        return result

    return {
        "found": True,
        "version": f"{major}.{minor}.{patch}",
    }


def _detect_libc(sysroot: Path | None) -> dict:
    result = {"type": "unknown", "version": None, "file": None}
    if sysroot is None:
        return result

    candidates = []
    try:
        for directory in sysroot.rglob("*"):
            if len(candidates) >= 5000:
                break
            if directory.is_symlink():
                continue
            if directory.is_file() and re.fullmatch(
                r"libc(?:\.so(?:\.\d+)?)|libc-.*\.so|libuClibc-.*\.so",
                directory.name,
            ):
                safe = _safe_child(sysroot, str(directory.relative_to(sysroot)))
                if safe is not None and safe.is_file():
                    candidates.append(safe)
    except OSError:
        return result

    for libc_file in candidates:
        name = libc_file.name
        try:
            with libc_file.open("rb") as stream:
                data = stream.read(16 * 1024 * 1024)
        except OSError:
            continue

        if name.startswith("libuClibc-"):
            return {
                "type": "uclibc",
                "version": name[len("libuClibc-"):].removesuffix(".so"),
                "file": str(libc_file.relative_to(sysroot)),
            }

        if b"GLIBC_" in data:
            versions = re.findall(rb"GLIBC_([0-9]+(?:\.[0-9]+)+)", data)
            version = None
            if versions:
                try:
                    version = ".".join(
                        str(int(part))
                        for part in max(
                            (tuple(map(int, item.split(b"."))) for item in versions)
                        )
                    )
                except (ValueError, TypeError):
                    version = None
            return {
                "type": "glibc",
                "version": version,
                "file": str(libc_file.relative_to(sysroot)),
            }

        if b"musl" in data:
            match = re.search(rb"(?m)^([0-9]+\.[0-9]+\.[0-9]+)$", data)
            return {
                "type": "musl",
                "version": match.group(1).decode("ascii") if match else None,
                "file": str(libc_file.relative_to(sysroot)),
            }

        if b"bionic" in data:
            return {
                "type": "bionic",
                "version": None,
                "file": str(libc_file.relative_to(sysroot)),
            }

    return result


_DEPENDENCY_HEADERS = {
    "crypto": ("openssl/crypto.h",),
    "pcsclite": ("PCSC/winscard.h", "pcsclite.h"),
    "libusb": ("libusb-1.0/libusb.h", "libusb.h"),
    "pthread": ("pthread.h",),
    "dvbcsa": ("dvbcsa/dvbcsa.h", "dvbcsa.h"),
    "zlib": ("zlib.h",),
}


def _detect_dependency_headers(sysroot: Path | None) -> dict:
    """Check common development headers without following escaping symlinks."""
    result = {}

    for name, candidates in _DEPENDENCY_HEADERS.items():
        found_path = None

        if sysroot is not None:
            for relative in candidates:
                for base in ("include", "usr/include"):
                    candidate = _safe_child(sysroot, f"{base}/{relative}")
                    if candidate is not None and candidate.is_file():
                        found_path = str(candidate.relative_to(sysroot))
                        break
                if found_path is not None:
                    break

        result[name] = {
            "found": found_path is not None,
            "path": found_path,
        }

    return result


def _compiler_capabilities() -> dict:
    """Describe available S3 probes without executing a compiler."""
    return {
        name: {
            "status": "not_tested",
            "probe_available": get_compiler_capability_probe(name) is not None,
        }
        for name in ("c11", "neon", "altivec")
    }



def _toolchain_architectures(
    root: Path | None = None,
    prefix: str = "",
) -> dict:
    """Inspect architecture metadata without executing toolchain binaries."""
    host = {
        "architecture": None,
        "source": "elf_header",
        "verified": False,
    }

    if root is not None and prefix:
        binary = _safe_child(root, f"bin/{prefix}ranlib")
        if binary is not None:
            host = get_host_architecture(binary)

    return {
        "build": get_build_architecture(),
        "host": host,
        "target": get_target_architecture_hint(prefix),
    }


def check_toolchain(toolchain_id: str) -> dict:
    """Inspect an installed toolchain without executing its binaries."""
    if (
        not isinstance(toolchain_id, str)
        or not _TOOLCHAIN_ID_PATTERN.fullmatch(toolchain_id)
    ):
        raise ValueError("Ungültige Toolchain-ID.")

    catalog = list_toolchains()
    item = next(
        (entry for entry in catalog if entry["id"] == toolchain_id),
        None,
    )

    if item is None:
        raise ValueError(f"Unbekannte Toolchain: {toolchain_id}")

    root = TOOLCHAIN_DIR / toolchain_id

    if root.is_symlink():
        raise ValueError("Das Toolchain-Verzeichnis darf kein Symlink sein.")

    if not root.is_dir():
        return {
            "toolchain_id": toolchain_id,
            "status": "not_installed",
            "installed": False,
            "compiler_found": False,
            "sysroot_found": False,
            "tools": {},
            "missing_tools": list(_TOOL_SUFFIXES),
            "compiler_capabilities": _compiler_capabilities(),
            "architectures": _toolchain_architectures(),
            "oesdk_relocation": {"status": "not_applicable", "relocation_required": None, "reason": "not_installed"},
        }

    root = root.resolve()

    prefix = item["compiler"].strip()
    if not _COMPILER_PREFIX_PATTERN.fullmatch(prefix):
        raise ValueError("Ungültiger Compiler-Präfix in der Toolchain-Konfiguration.")

    bin_dir = _safe_child(root, "bin")
    if bin_dir is None or not bin_dir.is_dir():
        return {
            "toolchain_id": toolchain_id,
            "status": "incomplete",
            "installed": True,
            "compiler_found": False,
            "sysroot_found": False,
            "tools": {},
            "missing_tools": list(_TOOL_SUFFIXES),
            "compiler_capabilities": _compiler_capabilities(),
            "architectures": _toolchain_architectures(root, prefix),
        "oesdk_relocation": inspect_oesdk_relocation(root),
        }

    tools = {}
    missing_tools = []

    for name, suffix in _TOOL_SUFFIXES.items():
        filename = f"{prefix}{suffix}"
        path = _safe_child(bin_dir, filename)

        available = (
            path is not None
            and path.is_file()
            and os.access(path, os.X_OK)
        )

        tools[name] = {
            "found": available,
            "path": f"bin/{filename}" if available else None,
        }

        if not available:
            missing_tools.append(name)

    compiler_found = tools["gcc"]["found"]

    sysroot_value = item["sysroot"].strip()
    sysroot_found = False

    if sysroot_value and _SYSROOT_PATTERN.fullmatch(sysroot_value):
        sysroot_path = _safe_child(root, sysroot_value)
        sysroot_found = (
            sysroot_path is not None
            and sysroot_path.is_dir()
        )

    sysroot_path = None
    if sysroot_found:
        sysroot_path = _safe_child(root, sysroot_value)

    linux_headers = _detect_linux_headers(sysroot_path)
    libc = _detect_libc(sysroot_path)
    dependency_headers = _detect_dependency_headers(sysroot_path)

    status = (
        "ready"
        if compiler_found and sysroot_found
        else "incomplete"
    )

    return {
        "toolchain_id": toolchain_id,
        "status": status,
        "installed": True,
        "compiler_found": compiler_found,
        "sysroot_found": sysroot_found,
        "tools": tools,
        "missing_tools": missing_tools,
        "linux_headers": linux_headers,
        "libc": libc,
        "dependency_headers": dependency_headers,
        "compiler_capabilities": _compiler_capabilities(),
        "architectures": _toolchain_architectures(root, prefix),
        "oesdk_relocation": inspect_oesdk_relocation(root),
    }
