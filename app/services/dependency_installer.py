from dataclasses import dataclass


@dataclass(frozen=True)
class DependencyMapping:
    package: str
    description: str


UBUNTU_PACKAGES = {
    # Command-line tools
    "dialog": DependencyMapping("dialog", "Terminal-Dialoge"),
    "grep": DependencyMapping("grep", "Textsuche"),
    "gawk": DependencyMapping("gawk", "GNU AWK"),
    "wget": DependencyMapping("wget", "Downloads"),
    "tar": DependencyMapping("tar", "Archivverwaltung"),
    "bzip2": DependencyMapping("bzip2", "BZIP2-Unterstützung"),
    "git": DependencyMapping("git", "Git-Quellcodeverwaltung"),
    "bc": DependencyMapping("bc", "Rechner"),
    "xz": DependencyMapping("xz-utils", "XZ-Archivunterstützung"),
    "upx": DependencyMapping("upx-ucl", "Executable-Komprimierung"),
    "patch": DependencyMapping("patch", "Patch-Verarbeitung"),
    "gcc": DependencyMapping("gcc", "GNU C Compiler"),
    "g++": DependencyMapping("g++", "GNU C++ Compiler"),
    "make": DependencyMapping("make", "Build-System"),
    "automake": DependencyMapping("automake", "Automake"),
    "autoconf": DependencyMapping("autoconf", "Autoconf"),
    "libtool": DependencyMapping("libtool", "Libtool"),
    "jq": DependencyMapping("jq", "JSON-Verarbeitung"),
    "scp": DependencyMapping("openssh-client", "SSH-Dateitransfer"),
    "sshpass": DependencyMapping("sshpass", "SSH-Passwortunterstützung"),
    "openssl": DependencyMapping("openssl", "OpenSSL-Werkzeuge"),
    "dos2unix": DependencyMapping("dos2unix", "Zeilenenden-Konvertierung"),
    "curl": DependencyMapping("curl", "HTTP-Downloads"),

    # Development headers
    "crypto.h": DependencyMapping("libssl-dev", "OpenSSL-Entwicklungsdateien"),
    "opensslconf.h": DependencyMapping("libssl-dev", "OpenSSL-Konfiguration"),
    "libusb.h": DependencyMapping("libusb-1.0-0-dev", "USB-Entwicklungsdateien"),
    "pcsclite.h": DependencyMapping("libpcsclite-dev", "PC/SC-Entwicklungsdateien"),
    "pthread.h": DependencyMapping("libc6-dev", "POSIX-Thread-Header"),
    "dvbcsa.h": DependencyMapping("libdvbcsa-dev", "DVB-CSA-Entwicklungsdateien"),

    # Libraries and build tools
    "libccidtwin.so": DependencyMapping("libccid", "CCID-Treiber"),
    "zlib32": DependencyMapping("lib32z1", "32-Bit-Zlib-Laufzeit"),
    "autoconf-archive": DependencyMapping(
        "autoconf-archive",
        "Zusätzliche Autoconf-Makros",
    ),
}


def create_installation_preview(
    check_result: dict,
) -> dict:
    """
    Erstellt ausschließlich einen Installationsplan.
    Es werden keine Pakete installiert und keine Systembefehle ausgeführt.
    """

    package_manager = check_result.get("package_manager")
    operating_system = check_result.get("operating_system", {})
    distro_id = (operating_system.get("id") or "").lower()

    if package_manager != "apt-get" or distro_id not in {
        "ubuntu",
        "debian",
    }:
        return {
            "supported": False,
            "reason": "Dieser Installationsadapter unterstützt aktuell nur Ubuntu und Debian mit APT.",
            "packages": [],
            "unmapped": list(check_result.get("missing", [])),
            "command_preview": None,
            "installation_performed": False,
        }

    packages = {}
    unmapped = []

    for name in check_result.get("missing", []):
        mapping = UBUNTU_PACKAGES.get(name)

        if mapping is None:
            unmapped.append(name)
            continue

        packages[mapping.package] = {
            "name": mapping.package,
            "description": mapping.description,
            "required_for": [],
        }
        packages[mapping.package]["required_for"].append(name)

    package_names = sorted(packages)

    command_preview = (
        ["sudo", "apt-get", "install", "--no-install-recommends", "-y"]
        + package_names
        if package_names
        else None
    )

    return {
        "supported": True,
        "distribution": distro_id,
        "package_manager": package_manager,
        "packages": list(packages.values()),
        "unmapped": unmapped,
        "command_preview": command_preview,
        "installation_performed": False,
        "approval_required": True,
    }
