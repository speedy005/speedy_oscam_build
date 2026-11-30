"""Shared library catalog for Speedy OSCam Build toolchains."""

from dataclasses import dataclass


@dataclass(frozen=True)
class LibraryDefinition:
    library_id: str
    display_name: str
    linker_names: tuple[str, ...]
    pkgconfig_names: tuple[str, ...]
    header_paths: tuple[str, ...]
    system_library: bool = False


LIBRARY_CATALOG = (
    LibraryDefinition(
        "openssl",
        "OpenSSL",
        ("ssl", "crypto"),
        ("openssl", "libssl", "libcrypto"),
        ("openssl/opensslv.h",),
    ),
    LibraryDefinition(
        "libusb",
        "libusb",
        ("usb-1.0",),
        ("libusb-1.0",),
        ("libusb-1.0/libusb.h",),
    ),
    LibraryDefinition(
        "pcsc",
        "PCSC",
        ("pcsclite",),
        ("libpcsclite",),
        ("PCSC/pcsclite.h",),
    ),
    LibraryDefinition(
        "curl",
        "Curl",
        ("curl",),
        ("libcurl",),
        ("curl/curlver.h",),
    ),
    LibraryDefinition(
        "ccid",
        "CCID",
        ("ccid",),
        ("libccid",),
        (),
    ),
    LibraryDefinition(
        "zlib",
        "Zlib",
        ("z",),
        ("zlib",),
        ("zlib.h",),
    ),
    LibraryDefinition(
        "libdvbcsa",
        "libdvbcsa",
        ("dvbcsa",),
        ("libdvbcsa",),
        ("dvbcsa/dvbcsa.h",),
    ),
    LibraryDefinition(
        "mbedtls",
        "mbedTLS",
        ("mbedtls", "mbedcrypto", "mbedx509"),
        ("mbedtls", "mbedcrypto", "mbedx509"),
        ("mbedtls/version.h",),
    ),
    LibraryDefinition(
        "libstdcxx",
        "GNU C++ Runtime",
        ("stdc++",),
        (),
        (),
        True,
    ),
    LibraryDefinition(
        "libgcc",
        "GCC Runtime",
        ("gcc", "gcc_s"),
        (),
        (),
        True,
    ),
    LibraryDefinition(
        "pthread",
        "POSIX Threads",
        ("pthread",),
        (),
        ("pthread.h",),
        True,
    ),
    LibraryDefinition(
        "libdl",
        "Dynamic Loader",
        ("dl",),
        (),
        ("dlfcn.h",),
        True,
    ),
    LibraryDefinition(
        "libc",
        "C Runtime",
        ("c",),
        (),
        (),
        True,
    ),
    LibraryDefinition(
        "libm",
        "Math Library",
        ("m",),
        (),
        ("math.h",),
        True,
    ),
    LibraryDefinition(
        "librt",
        "Realtime Library",
        ("rt",),
        (),
        (),
        True,
    ),
)


def get_library(library_id):
    return next(
        (
            entry for entry in LIBRARY_CATALOG
            if entry.library_id == library_id
        ),
        None,
    )


def identify_linker_library(name):
    if not isinstance(name, str):
        return None

    if name.startswith("-l"):
        name = name[2:]

    return next(
        (
            entry for entry in LIBRARY_CATALOG
            if name in entry.linker_names
        ),
        None,
    )


def identify_pkgconfig_library(name):
    if not isinstance(name, str):
        return None

    if name.endswith(".pc"):
        name = name[:-3]

    return next(
        (
            entry for entry in LIBRARY_CATALOG
            if name in entry.pkgconfig_names
        ),
        None,
    )


def resolve_linker_libraries(names):
    """Group linker names without inventing dependencies."""

    if not isinstance(names, (list, tuple)):
        raise ValueError("Invalid linker library list")

    recognized = {}
    unknown = []

    for name in names:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Invalid linker library name")

        entry = identify_linker_library(name)

        if entry is None:
            if name not in unknown:
                unknown.append(name)
            continue

        recognized.setdefault(
            entry.library_id, entry
        )

    return tuple(recognized.values()), tuple(unknown)
