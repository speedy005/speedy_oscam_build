"""Fail-closed foundations for installer process isolation.

This module does not authorize or execute installer processes.
"""

from pathlib import Path
import hashlib
import os
import stat


class ProcessIsolationError(RuntimeError):
    """Unsafe or unavailable process isolation."""


def validate_absolute_path(path):
    """Require an absolute, normalized, non-root path."""

    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or path == Path("/")
        or path.anchor != "/"
        or ".." in path.parts
        or any(
            ord(character) < 32 or ord(character) == 127
            for character in str(path)
        )
    ):
        raise ProcessIsolationError("Invalid isolation path.")

    return path


def paths_overlap(first, second):
    first = validate_absolute_path(first)
    second = validate_absolute_path(second)

    return (
        first == second
        or first in second.parents
        or second in first.parents
    )


def require_disjoint_paths(paths):
    paths = tuple(validate_absolute_path(p) for p in paths)

    for index, first in enumerate(paths):
        for second in paths[index + 1:]:
            if paths_overlap(first, second):
                raise ProcessIsolationError(
                    "Isolation paths overlap."
                )

    return paths


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def measure_isolation_backend():
    """Measure the fixed system backend without executing it.

    This is an integrity measurement, not execution authorization.
    """

    path = Path("/usr/bin/bwrap")
    maximum = 32 * 1024 * 1024

    try:
        for parent in reversed(path.parents):
            info = parent.lstat()

            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != 0
                or info.st_mode & 0o022
            ):
                raise ProcessIsolationError(
                    "Unsafe isolation backend directory."
                )

        descriptor = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != 0
                or before.st_mode & 0o022
                or before.st_mode & 0o7000
                or not before.st_mode & 0o111
                or not 0 < before.st_size <= maximum
            ):
                raise ProcessIsolationError(
                    "Unsafe isolation backend."
                )

            digest = hashlib.sha256()
            received = 0

            while True:
                chunk = stream.read(128 * 1024)

                if not chunk:
                    break

                received += len(chunk)

                if received > before.st_size:
                    raise ProcessIsolationError(
                        "Isolation backend size changed."
                    )

                digest.update(chunk)

            after = os.fstat(stream.fileno())
            current = path.lstat()

            if (
                received != before.st_size
                or _identity(before) != _identity(after)
                or _identity(after) != _identity(current)
            ):
                raise ProcessIsolationError(
                    "Isolation backend changed."
                )

            return digest.hexdigest()

    except OSError as exc:
        raise ProcessIsolationError(
            "Isolation backend unavailable."
        ) from exc


def require_production_isolation():
    """Production remains disabled until live isolation is verified."""

    raise ProcessIsolationError(
        "Production isolation capability unavailable."
    )



def inspect_mount_directory(path, *, owner_uid):
    """Inspect an existing directory and reject symlink components.

    This snapshot is not a pinned mount source or live authorization.
    """

    path = validate_absolute_path(path)

    if type(owner_uid) is not int or owner_uid < 0:
        raise ProcessIsolationError("Invalid mount owner.")

    try:
        identities = []

        for component in (*reversed(path.parents), path):
            info = component.lstat()

            if not stat.S_ISDIR(info.st_mode):
                raise ProcessIsolationError(
                    "Unsafe mount directory component."
                )

            identities.append(
                (info.st_dev, info.st_ino)
            )

        info = path.lstat()

        if path.resolve(strict=True) != path:
            raise ProcessIsolationError(
                "Noncanonical mount directory."
            )

        if info.st_uid != owner_uid:
            raise ProcessIsolationError(
                "Unexpected mount directory owner."
            )

        if info.st_mode & 0o022:
            raise ProcessIsolationError(
                "Unsafe mount directory permissions."
            )

        if identities[-1] != (
            info.st_dev, info.st_ino
        ):
            raise ProcessIsolationError(
                "Mount directory changed."
            )

        return tuple(identities)

    except OSError as exc:
        raise ProcessIsolationError(
            "Mount directory unavailable."
        ) from exc


def require_distinct_mount_directories(paths, *, owner_uid):
    """Reject lexical overlap and observed directory aliases."""

    paths = require_disjoint_paths(paths)

    chains = tuple(
        inspect_mount_directory(
            path, owner_uid=owner_uid
        )
        for path in paths
    )

    for index, first in enumerate(chains):
        for second in chains[index + 1:]:
            if (
                first[-1] in second
                or second[-1] in first
            ):
                raise ProcessIsolationError(
                    "Mount directory identities overlap."
                )

    return paths


def validate_writable_environment(program_root, environment):
    """Require the exact private .venv under the supplied program root.

    The program root must later be bound to the live transaction.
    """

    program_root = validate_absolute_path(program_root)
    environment = validate_absolute_path(environment)

    if environment != program_root / ".venv":
        raise ProcessIsolationError(
            "Unexpected writable environment."
        )

    owner_uid = os.geteuid()

    root_chain = inspect_mount_directory(
        program_root,
        owner_uid=owner_uid,
    )

    environment_chain = inspect_mount_directory(
        environment,
        owner_uid=owner_uid,
    )

    if (
        environment_chain[:-1] != root_chain
        or environment_chain[-1] in root_chain
    ):
        raise ProcessIsolationError(
            "Writable environment identity mismatch."
        )

    return environment



def prepare_isolation_arguments(
    *,
    program_root,
    environment,
    package_directories,
):
    """Prepare a non-executable draft of isolation arguments.

    No subprocess is started. The returned arguments do not
    constitute production authorization or verified isolation.
    """

    environment = validate_writable_environment(
        program_root, environment
    )

    package_directories = tuple(package_directories)

    if not package_directories:
        raise ProcessIsolationError(
            "Missing isolated package directories."
        )

    require_distinct_mount_directories(
        (program_root, *package_directories),
        owner_uid=os.geteuid(),
    )

    protected_roots = (
        Path("/usr"),
        Path("/bin"),
        Path("/lib"),
        Path("/lib64"),
        Path("/etc"),
        Path("/dev"),
        Path("/proc"),
        Path("/sys"),
        Path("/run"),
        Path("/boot"),
        Path("/root"),
        Path("/var"),
        Path("/opt"),
        Path("/mnt"),
        Path("/media"),
        Path("/tmp"),
        Path("/home"),
    )

    for path in (environment, *package_directories):
        for protected in protected_roots:
            if protected in (
                Path("/tmp"),
                Path("/home"),
            ):
                if path == protected or path in protected.parents:
                    raise ProcessIsolationError(
                        "Protected isolation path."
                    )
                continue

            if paths_overlap(path, protected):
                raise ProcessIsolationError(
                    "Protected isolation path."
                )

    # Ubuntu/Debian pip requires the system CA bundle.
    # Only this exact root-owned regular file is exposed.
    import stat
    import ssl

    certificate = Path("/etc/ssl/certs/ca-certificates.crt")

    try:
        for component in (*certificate.parents, certificate):
            info = component.lstat()

            if (
                info.st_uid != 0
                or info.st_mode & 0o022
                or stat.S_ISLNK(info.st_mode)
            ):
                raise ProcessIsolationError(
                    "Unsafe system certificate path."
                )

        info = certificate.lstat()

        if (
            not stat.S_ISREG(info.st_mode)
            or not 0 < info.st_size <= 4 * 1024 * 1024
        ):
            raise ProcessIsolationError(
                "Invalid system certificate file."
            )

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=str(certificate))

        if context.cert_store_stats()["x509_ca"] <= 0:
            raise ProcessIsolationError(
                "Empty system certificate store."
            )

    except OSError as exc:
        raise ProcessIsolationError(
            "System certificate store unavailable."
        ) from exc

    arguments = [
        "--unshare-user",
        "--unshare-net",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        "--new-session",
        "--cap-drop", "ALL",
        "--clearenv",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind",
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/ssl/certs/ca-certificates.crt",
        "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        "--dir", "/tmp/installer-home",
        "--setenv", "HOME", "/tmp/installer-home",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "PATH", "/usr/bin:/bin",
        "--setenv", "LANG", "C",
        "--setenv", "PYTHONNOUSERSITE", "1",
        "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        "--setenv", "PIP_NO_INDEX", "1",
        "--setenv", "PIP_CONFIG_FILE", "/dev/null",
        "--setenv", "PIP_DISABLE_PIP_VERSION_CHECK", "1",
        "--setenv", "PIP_NO_INPUT", "1",
    ]

    if Path("/usr/lib64").is_dir():
        arguments.extend([
            "--symlink", "usr/lib64", "/lib64",
        ])

    for directory in package_directories:
        arguments.extend([
            "--ro-bind",
            str(directory),
            str(directory),
        ])

    arguments.extend([
        "--bind",
        str(environment),
        str(environment),
        "--chdir", str(environment),
    ])

    return tuple(arguments)


def prepare_transaction_isolation_arguments(preparation):
    """Derive draft isolation arguments from original live evidence.

    No process is executed. No production authority is granted.
    Mount source identities are observed, not pinned.
    """

    from installer.transaction_integration import (
        VerifiedPreparation,
        TransactionIntegrationError,
        verify_live_preparation,
    )

    if type(preparation) is not VerifiedPreparation:
        raise ProcessIsolationError(
            "Exact verified preparation required."
        )

    try:
        actual = verify_live_preparation(preparation)

        if actual is not preparation:
            raise ProcessIsolationError(
                "Original live preparation required."
            )

        bootstrap = actual.bootstrap_session
        dependency = actual.dependency_session
        preflight = actual.preflight

        if bootstrap is None or dependency is None:
            raise ProcessIsolationError(
                "Protected package sessions required."
            )

        if (
            bootstrap.root != actual.bootstrap_session_root
            or dependency.root != actual.dependency_session_root
        ):
            raise ProcessIsolationError(
                "Isolation session binding mismatch."
            )

        program = preflight.program_root
        environment = bootstrap.environment.environment_root

        if (
            bootstrap.environment.program_root != program
            or environment != program / ".venv"
            or bootstrap.environment.interpreter
                != environment / "bin" / "python"
            or dependency.plan.interpreter
                != bootstrap.environment.interpreter
        ):
            raise ProcessIsolationError(
                "Isolation environment binding mismatch."
            )

        packages = (
            bootstrap.root,
            dependency.root,
        )

        arguments = prepare_isolation_arguments(
            program_root=program,
            environment=environment,
            package_directories=packages,
        )

        if verify_live_preparation(preparation) is not preparation:
            raise ProcessIsolationError(
                "Live isolation preparation changed."
            )

        return arguments

    except TransactionIntegrationError as exc:
        raise ProcessIsolationError(
            "Live isolation preparation unavailable."
        ) from exc


from contextlib import contextmanager as _isolation_contextmanager


@_isolation_contextmanager
def pin_mount_directory(path, *, owner_uid):
    """Hold a verified directory descriptor without following symlinks.

    This primitive does not grant execution authorization.
    Nested mounts and mutable directory contents require separate checks.
    """

    expected = inspect_mount_directory(
        path,
        owner_uid=owner_uid,
    )

    flags = (
        os.O_PATH
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    descriptors = []

    try:
        root_fd = os.open("/", flags)
        descriptors.append(root_fd)

        root_info = os.fstat(root_fd)

        observed = [
            (root_info.st_dev, root_info.st_ino)
        ]

        for component in path.parts[1:]:
            fd = os.open(
                component,
                flags,
                dir_fd=descriptors[-1],
            )

            descriptors.append(fd)

            info = os.fstat(fd)

            if not stat.S_ISDIR(info.st_mode):
                raise ProcessIsolationError(
                    "Unsafe pinned mount directory."
                )

            observed.append(
                (info.st_dev, info.st_ino)
            )

        final_fd = descriptors[-1]
        final_info = os.fstat(final_fd)

        if (
            final_info.st_uid != owner_uid
            or final_info.st_mode & 0o022
        ):
            raise ProcessIsolationError(
                "Unsafe pinned mount ownership."
            )

        if tuple(observed) != expected:
            raise ProcessIsolationError(
                "Mount directory identity changed."
            )

        if inspect_mount_directory(
            path,
            owner_uid=owner_uid,
        ) != expected:
            raise ProcessIsolationError(
                "Mount directory identity changed."
            )

        if os.get_inheritable(final_fd):
            raise ProcessIsolationError(
                "Unexpected inheritable mount descriptor."
            )

        yield final_fd

    except OSError as exc:
        raise ProcessIsolationError(
            "Mount directory pinning failed."
        ) from exc

    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def decode_mountinfo_path(value):
    """Decode Linux mountinfo path escapes without recursive decoding."""

    if not isinstance(value, str) or not value:
        raise ProcessIsolationError(
            "Invalid mountinfo path."
        )

    escapes = {
        "040": " ",
        "011": "\t",
        "012": "\n",
        "134": "\\",
    }

    result = []
    index = 0

    while index < len(value):
        character = value[index]

        if character != "\\":
            result.append(character)
            index += 1
            continue

        encoded = value[index + 1:index + 4]

        if encoded not in escapes:
            raise ProcessIsolationError(
                "Invalid mountinfo escape."
            )

        result.append(escapes[encoded])
        index += 4

    return "".join(result)


def parse_mountinfo_paths(content):
    """Extract mount destinations from a Linux mountinfo snapshot."""

    if not isinstance(content, str) or not content.strip():
        raise ProcessIsolationError(
            "Invalid mountinfo snapshot."
        )

    mounts = []
    mount_ids = set()

    for line in content.splitlines():
        fields = line.split(" ")

        if (
            len(fields) < 10
            or "" in fields
            or "-" not in fields[6:]
        ):
            raise ProcessIsolationError(
                "Invalid mountinfo record."
            )

        separator = fields.index("-", 6)

        if (
            len(fields) != separator + 4
            or not fields[0].isdigit()
            or not fields[1].isdigit()
            or not all(
                part.isdigit()
                for part in fields[2].split(":")
            )
            or fields[2].count(":") != 1
        ):
            raise ProcessIsolationError(
                "Invalid mountinfo record."
            )

        mount_id = int(fields[0])

        if mount_id in mount_ids:
            raise ProcessIsolationError(
                "Duplicate mountinfo identity."
            )

        mount_ids.add(mount_id)

        decoded = decode_mountinfo_path(fields[4])

        if (
            not decoded.startswith("/")
            or decoded.startswith("//")
            or "\x00" in decoded
            or ".." in Path(decoded).parts
            or str(Path(decoded)) != decoded
        ):
            raise ProcessIsolationError(
                "Invalid mountinfo destination."
            )

        mounts.append(Path(decoded))

    if Path("/") not in mounts:
        raise ProcessIsolationError(
            "Missing root mount."
        )

    return tuple(mounts)


def require_no_nested_mounts(paths, *, mountinfo=None):
    """Reject mounts at or below protected directory roots.

    Ancestor mounts are allowed. This is a snapshot check,
    not a guarantee against subsequent mount changes.
    """

    if type(paths) is not tuple or not paths:
        raise ProcessIsolationError(
            "Protected mount paths required."
        )

    for path in paths:
        validate_absolute_path(path)

    if mountinfo is None:
        try:
            with Path("/proc/self/mountinfo").open(
                "r",
                encoding="utf-8",
                errors="surrogateescape",
            ) as stream:
                mountinfo = stream.read(
                    16 * 1024 * 1024 + 1
                )

        except OSError as exc:
            raise ProcessIsolationError(
                "Mountinfo inspection failed."
            ) from exc

    if (
        not isinstance(mountinfo, str)
        or len(mountinfo) > 16 * 1024 * 1024
    ):
        raise ProcessIsolationError(
            "Invalid mountinfo snapshot."
        )

    mounts = parse_mountinfo_paths(mountinfo)

    for protected in paths:
        for mounted in mounts:
            if (
                mounted == protected
                or protected in mounted.parents
            ):
                raise ProcessIsolationError(
                    "Unexpected protected directory mount."
                )


from contextlib import ExitStack as _IsolationExitStack


@_isolation_contextmanager
def prepare_pinned_isolation_arguments(
    *,
    program_root,
    environment,
    package_directories,
):
    """Prepare descriptor-backed mount arguments.

    Descriptors remain valid only inside this context.
    No subprocess is started and no authority is granted.
    Actual backend descriptor handling requires separate verification.
    """

    original = prepare_isolation_arguments(
        program_root=program_root,
        environment=environment,
        package_directories=package_directories,
    )

    protected = (
        environment,
        *package_directories,
    )

    require_no_nested_mounts(protected)

    owner = os.geteuid()

    identities = {
        path: inspect_mount_directory(
            path,
            owner_uid=owner,
        )
        for path in protected
    }

    with _IsolationExitStack() as stack:

        descriptors = {}

        for path in protected:

            fd = stack.enter_context(
                pin_mount_directory(
                    path,
                    owner_uid=owner,
                )
            )

            info = os.fstat(fd)

            if (
                info.st_dev,
                info.st_ino,
            ) != identities[path][-1]:
                raise ProcessIsolationError(
                    "Pinned mount identity mismatch."
                )

            descriptors[path] = fd

        pass_fds = tuple(
            descriptors[path]
            for path in protected
        )

        if len(set(pass_fds)) != len(protected):
            raise ProcessIsolationError(
                "Duplicate mount descriptors."
            )

        updated = list(original)
        replaced = set()

        index = 0

        while index < len(updated):

            option = updated[index]

            if option not in ("--bind", "--ro-bind"):
                index += 1
                continue

            if index + 2 >= len(updated):
                raise ProcessIsolationError(
                    "Incomplete isolation mount arguments."
                )

            source = Path(updated[index + 1])
            destination = Path(updated[index + 2])

            if source in (
                Path("/usr"),
                Path("/etc/ssl/certs/ca-certificates.crt"),
            ):
                if (
                    option != "--ro-bind"
                    or destination != source
                ):
                    raise ProcessIsolationError(
                        "Unexpected system mount."
                    )

                index += 3
                continue

            if (
                source not in descriptors
                or source != destination
                or source in replaced
            ):
                raise ProcessIsolationError(
                    "Unexpected isolation mount source."
                )

            expected_option = (
                "--bind"
                if source == environment
                else "--ro-bind"
            )

            if option != expected_option:
                raise ProcessIsolationError(
                    "Unexpected isolation mount mode."
                )

            fd = descriptors[source]

            updated[index] = (
                "--bind-fd"
                if option == "--bind"
                else "--ro-bind-fd"
            )

            updated[index + 1] = str(fd)

            replaced.add(source)
            index += 3

        if replaced != set(protected):
            raise ProcessIsolationError(
                "Incomplete pinned mount binding."
            )

        require_no_nested_mounts(protected)

        for path, fd in descriptors.items():

            if inspect_mount_directory(
                path,
                owner_uid=owner,
            ) != identities[path]:
                raise ProcessIsolationError(
                    "Mount identity changed before handoff."
                )

            info = os.fstat(fd)

            if (
                info.st_dev,
                info.st_ino,
            ) != identities[path][-1]:
                raise ProcessIsolationError(
                    "Pinned mount identity mismatch."
                )

            if os.get_inheritable(fd):
                raise ProcessIsolationError(
                    "Unexpected inheritable mount descriptor."
                )

        yield tuple(updated), pass_fds


@_isolation_contextmanager
def prepare_pinned_transaction_isolation(preparation):
    """Bind descriptor-backed arguments to active transaction evidence."""

    original = prepare_transaction_isolation_arguments(
        preparation
    )

    program = preparation.preflight.program_root

    environment = (
        preparation.bootstrap_session
        .environment.environment_root
    )

    packages = (
        preparation.bootstrap_session.root,
        preparation.dependency_session.root,
    )

    with prepare_pinned_isolation_arguments(
        program_root=program,
        environment=environment,
        package_directories=packages,
    ) as result:

        if prepare_transaction_isolation_arguments(
            preparation
        ) != original:
            raise ProcessIsolationError(
                "Transaction isolation arguments changed."
            )

        yield result




def verify_isolation_backend_identity(expected_sha256):
    """Compare the measured backend with an expected identity.

    Identity matching alone does not prove compatibility,
    isolation capability or production authorization.
    """

    if (
        type(expected_sha256) is not str
        or len(expected_sha256) != 64
        or any(
            character not in "0123456789abcdef"
            for character in expected_sha256
        )
    ):
        raise ProcessIsolationError(
            "Invalid expected isolation backend digest."
        )

    actual = measure_isolation_backend()

    if actual != expected_sha256:
        raise ProcessIsolationError(
            "Isolation backend identity mismatch."
        )

    return actual
