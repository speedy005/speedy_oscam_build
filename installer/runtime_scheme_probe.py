"""Fixed diagnostic target interpreter probe.

Command construction does not execute a process
or grant installation authorization.
"""

from pathlib import Path

from installer.bootstrap_target import BootstrapTargets


class RuntimeSchemeProbeError(ValueError):
    """Invalid target interpreter probe."""


PROBE_SOURCE = """\
import json
import sys
import sysconfig

paths = sysconfig.get_paths()

report = {
    "version": 1,
    "interpreter": sys.executable,
    "python_version": list(sys.version_info[:3]),
    "scheme": sysconfig.get_default_scheme(),
    "paths": {
        name: paths[name]
        for name in (
            "purelib",
            "platlib",
            "scripts",
            "data",
        )
    },
}

sys.stdout.write(
    json.dumps(
        report,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ) + "\\n"
)
"""


def prepare_runtime_scheme_probe(targets):
    """Return the fixed command for exact bootstrap targets."""

    if type(targets) is not BootstrapTargets:
        raise RuntimeSchemeProbeError(
            "Exact bootstrap targets required."
        )

    if (
        targets.static_paths_verified is not True
        or targets.installation_authorized is not False
    ):
        raise RuntimeSchemeProbeError(
            "Invalid bootstrap target state."
        )

    root = targets.environment_root

    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root.name != ".venv"
        or ".." in root.parts
        or str(root).startswith("//")
        or any(
            ord(char) < 32 or ord(char) == 127
            for char in str(root)
        )
    ):
        raise RuntimeSchemeProbeError(
            "Invalid probe environment root."
        )

    version = targets.python_version

    if (
        type(version) is not tuple
        or len(version) != 3
        or any(
            type(part) is not int or part < 0
            for part in version
        )
        or version[0] != 3
        or version[1] < 11
    ):
        raise RuntimeSchemeProbeError(
            "Invalid probe Python version."
        )

    site = (
        root / "lib"
        / f"python{version[0]}.{version[1]}"
        / "site-packages"
    )

    expected = {
        "purelib": site,
        "platlib": site,
        "scripts": root / "bin",
        "data": root,
        "headers_root": root / "include",
    }

    for name, destination in expected.items():
        if getattr(targets, name) != destination:
            raise RuntimeSchemeProbeError(
                "Invalid probe destination: " + name
            )

    return (
        str(root / "bin/python"),
        "-I",
        "-B",
        "-c",
        PROBE_SOURCE,
    )


def collect_isolation_observations():
    """Collect Linux isolation observations without granting authority."""
    import os

    namespaces = {}

    for name in ("user", "net", "pid", "mnt", "ipc", "uts"):
        value = os.readlink("/proc/self/ns/" + name)

        prefix = name + ":["

        if (
            not value.startswith(prefix)
            or not value.endswith("]")
            or not value[len(prefix):-1].isdigit()
        ):
            raise RuntimeSchemeProbeError(
                "Invalid namespace identity: " + name
            )

        namespaces[name] = value

    with open(
        "/proc/self/mountinfo",
        "rb",
    ) as stream:
        mountinfo = stream.read(1024 * 1024 + 1)

    if not mountinfo or len(mountinfo) > 1024 * 1024:
        raise RuntimeSchemeProbeError(
            "Invalid mount information size."
        )

    mounts = []

    for line in mountinfo.decode("utf-8", errors="strict").splitlines():
        left, separator, right = line.partition(" - ")

        fields = left.split()
        filesystem = right.split()

        if (
            not separator
            or len(fields) < 6
            or len(filesystem) < 3
        ):
            raise RuntimeSchemeProbeError(
                "Invalid mount information."
            )

        mounts.append((
            fields[4],
            tuple(fields[5].split(",")),
            filesystem[0],
            tuple(filesystem[2].split(",")),
        ))

    with open("/proc/net/dev", "rb") as stream:
        network = stream.read(65537)

    if not network or len(network) > 65536:
        raise RuntimeSchemeProbeError(
            "Invalid network observation size."
        )

    interfaces = []

    for line in network.decode("ascii").splitlines()[2:]:
        name, separator, counters = line.partition(":")
        name = name.strip()

        if (
            not separator
            or not name
            or len(name) > 15
            or name in interfaces
            or len(counters.split()) != 16
            or not all(
                value.isdigit()
                for value in counters.split()
            )
        ):
            raise RuntimeSchemeProbeError(
                "Invalid network interface observation."
            )

        interfaces.append(name)

    if not interfaces:
        raise RuntimeSchemeProbeError(
            "Missing network interfaces."
        )

    return {
        "namespaces": namespaces,
        "mounts": tuple(mounts),
        "network_interfaces": tuple(sorted(interfaces)),
        "evidence_only": True,
        "filesystem_isolation_verified": False,
        "network_isolation_verified": False,
        "installation_authorized": False,
    }


def prepare_extended_runtime_scheme_probe(targets):
    """Prepare an extended diagnostic report.

    Observations only; no execution authority.
    """
    import inspect
    import textwrap

    command = prepare_runtime_scheme_probe(targets)

    collector = textwrap.dedent(
        inspect.getsource(collect_isolation_observations)
    )

    marker = "sys.stdout.write("

    if PROBE_SOURCE.count(marker) != 1:
        raise RuntimeSchemeProbeError(
            "Unexpected diagnostic source structure."
        )

    source = (
        "class RuntimeSchemeProbeError(ValueError):\n"
        "    pass\n\n"
        + collector
        + "\n"
        + PROBE_SOURCE.replace(
            marker,
            'report["version"] = 2\n'
            'report["isolation"] = '
            'collect_isolation_observations()\n\n'
            + marker,
            1,
        )
    )

    compile(source, "<extended-runtime-probe>", "exec")

    return (*command[:-1], source)
