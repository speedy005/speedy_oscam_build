"""Independent installation and runtime storage layout."""

from dataclasses import dataclass
from pathlib import Path

INSTALLATION_NAME = "speedy_oscam_build"
RUNTIME_NAME = "speedy-oscam-build"


def default_runtime_root() -> Path:
    """Keep protected runtime data on native Linux storage."""
    return Path.home() / ".local" / "share" / RUNTIME_NAME


@dataclass(frozen=True)
class InstallationLayout:
    program_root: Path
    runtime_root: Path

    def __post_init__(self):
        program = self.program_root
        runtime = self.runtime_root

        for path in (program, runtime):
            if not isinstance(path, Path):
                raise ValueError("Expected a filesystem path.")

            if not path.is_absolute():
                raise ValueError("Absolute path required.")

            if path == Path("/") or ".." in path.parts:
                raise ValueError("Unsafe storage path.")

        program = program.resolve()
        runtime = runtime.resolve()

        if (
            program == runtime
            or program.is_relative_to(runtime)
            or runtime.is_relative_to(program)
        ):
            raise ValueError(
                "Program and runtime storage must be separate."
            )

        object.__setattr__(self, "program_root", program)
        object.__setattr__(self, "runtime_root", runtime)

    @property
    def application(self) -> Path:
        return self.program_root / "app"

    @property
    def virtual_environment(self) -> Path:
        return self.program_root / ".venv"

    @property
    def python(self) -> Path:
        return self.virtual_environment / "bin" / "python"

    @property
    def installer(self) -> Path:
        return self.program_root / "installer"

    @property
    def updater(self) -> Path:
        return self.program_root / "updater"

    @property
    def backups(self) -> Path:
        return self.program_root / "backups"

    @property
    def version_file(self) -> Path:
        return self.program_root / "VERSION"

    @property
    def changelog(self) -> Path:
        return self.program_root / "CHANGELOG.md"

    @property
    def launcher(self) -> Path:
        return self.program_root / "start.sh"

    @property
    def install_script(self) -> Path:
        return self.program_root / "install.sh"

    def backup_roots(self) -> dict[str, Path]:
        """Describe both storage areas without copying files."""
        return {
            "program": self.program_root,
            "runtime": self.runtime_root,
        }


    @property
    def installation_id(self) -> str:
        """Stable control namespace for the canonical program path."""

        import hashlib
        import os

        return hashlib.sha256(
            b"speedy-oscam-installation-v1\x00"
            + os.fsencode(self.program_root)
        ).hexdigest()

    @property
    def production_control_root(self) -> Path:
        """Derive independent persistent control storage.

        This property does not create or authorize storage.
        """

        base = (
            _trusted_production_home()
            / ".local"
            / "state"
            / RUNTIME_NAME
            / "installations"
        )

        root = base / self.installation_id

        if not root.is_absolute():
            raise ValueError("Absolute control path required.")

        if root.resolve() != root:
            raise ValueError("Noncanonical control storage path.")

        for protected in (
            self.program_root,
            self.runtime_root,
        ):

            if (
                root == protected
                or root.is_relative_to(protected)
                or protected.is_relative_to(root)
            ):

                raise ValueError(
                    "Control storage must be independent."
                )

        return root

    @property
    def production_backup_control(self) -> Path:
        return self.production_control_root / "backup-control"

    @property
    def production_archive_root(self) -> Path:
        return self.production_control_root / "archives"

    @property
    def production_preparation_root(self) -> Path:
        return self.production_control_root / "preparation"

    @property
    def production_recovery_root(self) -> Path:
        return self.production_control_root / "recovery"

    @property
    def production_authorization_root(self) -> Path:
        return self.production_control_root / "authorization"

    def production_control_roots(self) -> dict[str, Path]:
        """Describe control roles without creating directories."""

        return {
            "backup_control": self.production_backup_control,
            "archives": self.production_archive_root,
            "preparation": self.production_preparation_root,
            "recovery": self.production_recovery_root,
            "authorization": self.production_authorization_root,
        }


def layout_for_patch_manager(
    patch_manager_root: Path,
    *,
    runtime_root: Path | None = None,
) -> InstallationLayout:
    """Derive the installation path from the actual parent."""

    if not isinstance(patch_manager_root, Path):
        raise ValueError("Expected Patch Manager path.")

    if (
        not patch_manager_root.is_absolute()
        or patch_manager_root == Path("/")
        or ".." in patch_manager_root.parts
    ):
        raise ValueError("Invalid Patch Manager path.")

    target = patch_manager_root / INSTALLATION_NAME

    if target.is_symlink():
        raise ValueError("Installation target is a symlink.")

    if target.exists() and not target.is_dir():
        raise ValueError("Installation target is not a directory.")

    return InstallationLayout(
        program_root=target,
        runtime_root=(
            default_runtime_root()
            if runtime_root is None
            else runtime_root
        ),
    )

def _open_production_control_directory(layout, *, create=False):
    """Open the independent control root without following symlinks."""

    import os
    import stat

    if type(layout) is not InstallationLayout:
        raise ValueError("Verified installation layout required.")

    if type(create) is not bool:
        raise ValueError("Explicit creation mode required.")

    root = layout.production_control_root
    home = _trusted_production_home()

    if not home.is_absolute() or home.resolve() != home:
        raise ValueError("Canonical home directory required.")

    if not root.is_relative_to(home):
        raise ValueError("Control root outside home directory.")

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    def identity(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_uid,
            info.st_mode,
        )

    def validate(info, *, private):

        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o022
        ):
            raise ValueError("Unsafe control directory.")

        if private and stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("Private control directory required.")

    descriptor = os.open("/", flags)

    try:

        # Traverse every home path component without following links.

        for component in home.parts[1:]:

            child = os.open(
                component,
                flags,
                dir_fd=descriptor,
            )

            os.close(descriptor)
            descriptor = child

        validate(
            os.fstat(descriptor),
            private=False,
        )

        relative = root.relative_to(home)

        for index, component in enumerate(relative.parts):

            created = False

            try:

                child = os.open(
                    component,
                    flags,
                    dir_fd=descriptor,
                )

            except FileNotFoundError:

                if not create:
                    raise

                try:

                    os.mkdir(
                        component,
                        mode=0o700,
                        dir_fd=descriptor,
                    )

                    created = True

                except FileExistsError:
                    pass

                child = os.open(
                    component,
                    flags,
                    dir_fd=descriptor,
                )

            try:

                # Existing .local and state directories may be
                # shared with other applications. Application-owned
                # descendants must be strictly private.

                validate(
                    os.fstat(child),
                    private=index >= 2,
                )

                current = os.stat(
                    component,
                    dir_fd=descriptor,
                    follow_symlinks=False,
                )

                if identity(current) != identity(os.fstat(child)):
                    raise ValueError("Control directory changed.")

                if created:
                    os.fsync(child)
                    os.fsync(descriptor)

            except BaseException:

                os.close(child)
                raise

            os.close(descriptor)
            descriptor = child

        current = root.stat(follow_symlinks=False)

        if identity(current) != identity(os.fstat(descriptor)):
            raise ValueError("Control root identity changed.")

        return descriptor

    except BaseException:

        os.close(descriptor)
        raise


def _verify_production_control_roles(layout, directory, *, create=False):
    """Validate or initialize the five independent control roles."""

    import os
    import stat

    if type(create) is not bool:
        raise ValueError("Explicit creation mode required.")

    root = layout.production_control_root

    def identity(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_uid,
            info.st_mode,
        )

    def checkpoint():

        fresh = _open_production_control_directory(
            layout,
            create=False,
        )

        try:

            if identity(os.fstat(fresh)) != identity(
                os.fstat(directory)
            ):
                raise ValueError("Control root replaced.")

        finally:
            os.close(fresh)

    checkpoint()

    roles = layout.production_control_roots()

    identities = {}

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    for role, path in roles.items():

        if path.parent != root:
            raise ValueError("Invalid control role path.")

        checkpoint()

        created = False

        try:

            child = os.open(
                path.name,
                flags,
                dir_fd=directory,
            )

        except FileNotFoundError:

            if not create:
                raise

            try:

                os.mkdir(
                    path.name,
                    mode=0o700,
                    dir_fd=directory,
                )

                created = True

            except FileExistsError:
                pass

            child = os.open(
                path.name,
                flags,
                dir_fd=directory,
            )

        try:

            info = os.fstat(child)

            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700
            ):
                raise ValueError("Unsafe control role directory.")

            current = os.stat(
                path.name,
                dir_fd=directory,
                follow_symlinks=False,
            )

            if identity(info) != identity(current):
                raise ValueError("Control role changed.")

            if created:
                os.fsync(child)
                os.fsync(directory)

            identities[role] = identity(info)

        finally:
            os.close(child)

    if len({
        value[:2]
        for value in identities.values()
    }) != len(roles):
        raise ValueError("Control roles share directory identity.")

    checkpoint()

    for role, path in roles.items():

        current = os.stat(
            path.name,
            dir_fd=directory,
            follow_symlinks=False,
        )

        if identity(current) != identities[role]:
            raise ValueError("Control role identity changed.")

    checkpoint()

    return identities


def initialize_production_control_storage(layout, *, confirmed=False):
    """Create private control directories without authorizing execution."""

    import os

    if confirmed is not True:
        raise ValueError("Explicit control initialization required.")

    directory = _open_production_control_directory(
        layout,
        create=True,
    )

    try:

        identities = _verify_production_control_roles(
            layout,
            directory,
            create=True,
        )

        os.fsync(directory)

        if _verify_production_control_roles(
            layout,
            directory,
            create=False,
        ) != identities:
            raise ValueError("Control storage changed.")

        return identities

    finally:
        os.close(directory)


def inspect_production_control_storage(layout):
    """Inspect existing private control storage without creating files."""

    import os

    directory = _open_production_control_directory(
        layout,
        create=False,
    )

    try:

        return _verify_production_control_roles(
            layout,
            directory,
            create=False,
        )

    finally:
        os.close(directory)

PRODUCTION_BINDING_NAME = "installation-binding.json"
MAX_PRODUCTION_BINDING_BYTES = 65536


def _production_binding_document(layout, directory):
    """Create canonical, non-authorizing installation evidence."""

    import json
    import os

    identities = _verify_production_control_roles(
        layout,
        directory,
        create=False,
    )

    info = os.fstat(directory)

    document = {
        "schema": 1,
        "installation_id": layout.installation_id,
        "program_root": str(layout.program_root),
        "runtime_root": str(layout.runtime_root),
        "owner_uid": os.geteuid(),
        "control_root": str(layout.production_control_root),
        "control_identity": [
            info.st_dev,
            info.st_ino,
            info.st_uid,
            info.st_mode,
        ],
        "role_identities": {
            role: list(identity)
            for role, identity in identities.items()
        },
        "initial_state": "unverified",
        "production_authorized": False,
    }

    raw = (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("ascii")
        + b"\n"
    )

    if not 0 < len(raw) <= MAX_PRODUCTION_BINDING_BYTES:
        raise ValueError("Installation binding size invalid.")

    return raw


def _read_production_installation_binding(directory, expected):
    """Read exact canonical binding evidence without modifying it."""

    import os
    import stat
    import hmac

    if (
        type(expected) is not bytes
        or not 0 < len(expected) <= MAX_PRODUCTION_BINDING_BYTES
    ):
        raise ValueError("Invalid expected installation binding.")

    descriptor = os.open(
        PRODUCTION_BINDING_NAME,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory,
    )

    def identity(info):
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

    try:

        before = os.fstat(descriptor)

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_size != len(expected)
        ):
            raise ValueError("Unsafe installation binding.")

        chunks = []
        total = 0

        while True:

            chunk = os.read(descriptor, 4096)

            if not chunk:
                break

            total += len(chunk)

            if total > MAX_PRODUCTION_BINDING_BYTES:
                raise ValueError("Installation binding too large.")

            chunks.append(chunk)

        raw = b"".join(chunks)

        after = os.fstat(descriptor)

        current = os.stat(
            PRODUCTION_BINDING_NAME,
            dir_fd=directory,
            follow_symlinks=False,
        )

        if not (
            identity(before)
            == identity(after)
            == identity(current)
        ):
            raise ValueError("Installation binding changed.")

        if not hmac.compare_digest(raw, expected):
            raise ValueError("Installation binding mismatch.")

        return identity(before)

    finally:
        os.close(descriptor)


def inspect_production_installation_binding(layout):
    """Verify the persistent installation binding without creating files."""

    import os

    directory = _open_production_control_directory(
        layout,
        create=False,
    )

    try:

        expected = _production_binding_document(
            layout,
            directory,
        )

        identity = _read_production_installation_binding(
            directory,
            expected,
        )

        if _production_binding_document(
            layout,
            directory,
        ) != expected:
            raise ValueError("Installation identity changed.")

        if _read_production_installation_binding(
            directory,
            expected,
        ) != identity:
            raise ValueError("Installation binding replaced.")

        return expected, identity

    finally:
        os.close(directory)


def publish_production_installation_binding(layout, *, confirmed=False):
    """Publish initial non-authorizing evidence exclusively.

    Existing evidence must match exactly.
    Missing control directories are never created here.
    """

    import os

    if confirmed is not True:
        raise ValueError("Explicit installation binding required.")

    directory = _open_production_control_directory(
        layout,
        create=False,
    )

    try:

        expected = _production_binding_document(
            layout,
            directory,
        )

        try:

            identity = _read_production_installation_binding(
                directory,
                expected,
            )

        except FileNotFoundError:

            # Exclusive creation: never overwrite existing evidence.

            descriptor = os.open(
                PRODUCTION_BINDING_NAME,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                0o600,
                dir_fd=directory,
            )

            try:

                os.fchmod(descriptor, 0o600)

                remaining = memoryview(expected)

                while remaining:

                    written = os.write(
                        descriptor,
                        remaining,
                    )

                    if written <= 0:
                        raise ValueError(
                            "Installation binding write failed."
                        )

                    remaining = remaining[written:]

                os.fsync(descriptor)

                written_info = os.fstat(descriptor)

            finally:
                os.close(descriptor)

            os.fsync(directory)

            identity = _read_production_installation_binding(
                directory,
                expected,
            )

            if identity[:2] != (
                written_info.st_dev,
                written_info.st_ino,
            ):
                raise ValueError("Published binding replaced.")

        else:

            # Resume an exact existing publication without rewriting.

            descriptor = os.open(
                PRODUCTION_BINDING_NAME,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
                dir_fd=directory,
            )

            try:

                info = os.fstat(descriptor)

                if identity[:2] != (
                    info.st_dev,
                    info.st_ino,
                ):
                    raise ValueError("Existing binding replaced.")

                if _read_production_installation_binding(
                    directory,
                    expected,
                ) != identity:
                    raise ValueError("Existing binding changed.")

                os.fsync(descriptor)

            finally:
                os.close(descriptor)

            os.fsync(directory)

        if _production_binding_document(
            layout,
            directory,
        ) != expected:
            raise ValueError("Installation identity changed.")

        if _read_production_installation_binding(
            directory,
            expected,
        ) != identity:
            raise ValueError("Installation binding changed.")

        return expected, identity

    finally:
        os.close(directory)

def _trusted_production_home():
    """Resolve the production control home independently of HOME."""

    import os
    import pwd
    import stat

    uid = os.geteuid()
    account = pwd.getpwuid(uid)

    if account.pw_uid != uid:
        raise ValueError("Production account identity mismatch.")

    home = Path(account.pw_dir)

    if (
        not home.is_absolute()
        or home == Path("/")
        or home.resolve() != home
    ):
        raise ValueError("Canonical production account home required.")

    info = home.stat(follow_symlinks=False)

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != uid
        or info.st_mode & 0o022
    ):
        raise ValueError("Unsafe production account home.")

    return home

PRODUCTION_INSTALLATION_MARKER = ".speedy-managed-installation"


def is_managed_production_installation(program):
    """Conservatively recognize an installation requiring production checks."""

    import os

    if not isinstance(program, Path):
        raise ValueError("Production program path required.")

    if not program.is_absolute() or program.resolve() != program:
        raise ValueError("Canonical production program path required.")

    if program.name == INSTALLATION_NAME:
        return True

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    directory = os.open("/", flags)

    try:

        for component in program.parts[1:]:

            child = os.open(
                component,
                flags,
                dir_fd=directory,
            )

            os.close(directory)
            directory = child

        def identity(info):
            return (
                info.st_dev,
                info.st_ino,
                info.st_uid,
                info.st_mode,
            )

        before = identity(os.fstat(directory))

        if before != identity(
            program.stat(follow_symlinks=False)
        ):
            raise ValueError("Production program directory changed.")

        def marker_present():

            try:

                os.stat(
                    PRODUCTION_INSTALLATION_MARKER,
                    dir_fd=directory,
                    follow_symlinks=False,
                )

            except FileNotFoundError:
                return False

            # Any existing object is sufficient to require
            # managed verification, including damaged evidence.

            return True

        first = marker_present()
        second = marker_present()

        if before != identity(os.fstat(directory)):
            raise ValueError("Production program directory changed.")

        if before != identity(
            program.stat(follow_symlinks=False)
        ):
            raise ValueError("Production program directory changed.")

        if first != second:
            raise ValueError("Production installation marker changed.")

        return first

    finally:

        os.close(directory)

PRODUCTION_INSTALLATION_MARKER_DOCUMENT = (
    b'{"managed":true,"production_authorized":false,"schema":1}\n'
)


def publish_production_installation_marker(layout, *, confirmed=False):
    """Publish a durable recognition marker without granting authorization."""

    import os
    import stat
    import hmac

    if confirmed is not True:
        raise ValueError("Explicit installation marker confirmation required.")

    if type(layout) is not InstallationLayout:
        raise ValueError("Verified installation layout required.")

    program = layout.program_root
    expected = PRODUCTION_INSTALLATION_MARKER_DOCUMENT
    name = PRODUCTION_INSTALLATION_MARKER

    if not program.is_absolute() or program.resolve() != program:
        raise ValueError("Canonical production program directory required.")

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    directory = os.open("/", flags)

    try:

        for component in program.parts[1:]:

            child = os.open(
                component,
                flags,
                dir_fd=directory,
            )

            os.close(directory)
            directory = child

        def directory_identity(info):
            return (
                info.st_dev,
                info.st_ino,
                info.st_uid,
                info.st_mode,
            )

        def file_identity(info):
            return (
                info.st_dev,
                info.st_ino,
                info.st_uid,
                info.st_gid,
                info.st_mode,
                info.st_nlink,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        baseline = os.fstat(directory)

        if (
            not stat.S_ISDIR(baseline.st_mode)
            or baseline.st_uid != os.geteuid()
            or baseline.st_mode & 0o022
        ):
            raise ValueError("Unsafe production program directory.")

        def checkpoint():

            if directory_identity(
                os.fstat(directory)
            ) != directory_identity(baseline):

                raise ValueError("Production program directory changed.")

            if directory_identity(
                program.stat(follow_symlinks=False)
            ) != directory_identity(baseline):

                raise ValueError("Production program path changed.")

            if program.resolve() != program:
                raise ValueError("Production program path redirected.")

        def read_marker():

            checkpoint()

            descriptor = os.open(
                name,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
                dir_fd=directory,
            )

            try:

                before = os.fstat(descriptor)

                if (
                    not stat.S_ISREG(before.st_mode)
                    or before.st_uid != os.geteuid()
                    or before.st_nlink != 1
                    or stat.S_IMODE(before.st_mode) != 0o600
                    or before.st_size != len(expected)
                ):
                    raise ValueError("Unsafe installation marker.")

                chunks = []
                remaining = len(expected) + 1

                while remaining:

                    chunk = os.read(descriptor, remaining)

                    if not chunk:
                        break

                    chunks.append(chunk)
                    remaining -= len(chunk)

                actual = b"".join(chunks)

                if not hmac.compare_digest(actual, expected):
                    raise ValueError("Installation marker content mismatch.")

                identity = file_identity(before)

                if file_identity(
                    os.fstat(descriptor)
                ) != identity:

                    raise ValueError("Installation marker changed.")

                if file_identity(
                    os.stat(
                        name,
                        dir_fd=directory,
                        follow_symlinks=False,
                    )
                ) != identity:

                    raise ValueError("Installation marker replaced.")

                os.fsync(descriptor)
                os.fsync(directory)

                checkpoint()

                if file_identity(
                    os.fstat(descriptor)
                ) != identity:

                    raise ValueError("Installation marker changed.")

                if file_identity(
                    os.stat(
                        name,
                        dir_fd=directory,
                        follow_symlinks=False,
                    )
                ) != identity:

                    raise ValueError("Installation marker replaced.")

                return identity

            finally:
                os.close(descriptor)

        checkpoint()

        try:

            descriptor = os.open(
                name,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                0o600,
                dir_fd=directory,
            )

        except FileExistsError:

            # Existing evidence is never overwritten.
            # Only the exact canonical document can be resumed.

            return read_marker()

        try:

            os.fchmod(descriptor, 0o600)

            remaining = memoryview(expected)

            while remaining:

                written = os.write(descriptor, remaining)

                if written <= 0:
                    raise OSError("Installation marker write failed.")

                remaining = remaining[written:]

            os.fsync(descriptor)

            created = os.fstat(descriptor)

        finally:

            os.close(descriptor)

        os.fsync(directory)

        checkpoint()

        identity = read_marker()

        if identity[:2] != (
            created.st_dev,
            created.st_ino,
        ):
            raise ValueError("Published installation marker replaced.")

        return identity

    finally:

        os.close(directory)

PRODUCTION_PROTECTED_PROGRAM_OBJECTS = frozenset({
    PRODUCTION_INSTALLATION_MARKER,
})


def is_protected_production_program_path(relative):
    """Recognize installer-owned objects outside release ownership."""

    if type(relative) is not str:
        raise ValueError("Canonical relative program path required.")

    if (
        not relative
        or relative.startswith("/")
        or "\\" in relative
        or "\x00" in relative
    ):
        raise ValueError("Invalid relative program path.")

    components = relative.split("/")

    if any(
        component in ("", ".", "..")
        for component in components
    ):
        raise ValueError("Noncanonical relative program path.")

    return components[0].casefold() in {
        name.casefold()
        for name in PRODUCTION_PROTECTED_PROGRAM_OBJECTS
    }


def require_production_release_path_clear(relative):
    """Reject release ownership of installer-controlled objects."""

    if is_protected_production_program_path(relative):
        raise ValueError(
            "Release path overlaps protected installation object: "
            + relative
        )

def inspect_production_installation_marker(layout):
    """Verify installer-owned marker without changing filesystem evidence."""

    import os
    import stat
    import hmac

    if type(layout) is not InstallationLayout:
        raise ValueError("Verified installation layout required.")

    program = layout.program_root
    name = PRODUCTION_INSTALLATION_MARKER
    expected = PRODUCTION_INSTALLATION_MARKER_DOCUMENT

    if not program.is_absolute() or program.resolve() != program:
        raise ValueError("Canonical production program directory required.")

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    directory = os.open("/", flags)

    try:

        for component in program.parts[1:]:

            child = os.open(
                component,
                flags,
                dir_fd=directory,
            )

            os.close(directory)
            directory = child

        def directory_identity(info):

            return (
                info.st_dev,
                info.st_ino,
                info.st_uid,
                info.st_mode,
            )

        def file_identity(info):

            return (
                info.st_dev,
                info.st_ino,
                info.st_uid,
                info.st_gid,
                info.st_mode,
                info.st_nlink,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        baseline = os.fstat(directory)

        if (
            not stat.S_ISDIR(baseline.st_mode)
            or baseline.st_uid != os.geteuid()
            or baseline.st_mode & 0o022
        ):

            raise ValueError("Unsafe production program directory.")

        def checkpoint():

            if directory_identity(
                os.fstat(directory)
            ) != directory_identity(baseline):

                raise ValueError("Production program directory changed.")

            if directory_identity(
                program.stat(follow_symlinks=False)
            ) != directory_identity(baseline):

                raise ValueError("Production program path changed.")

            if program.resolve() != program:

                raise ValueError("Production program path redirected.")

        checkpoint()

        descriptor = os.open(
            name,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

        try:

            before = os.fstat(descriptor)

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.geteuid()
                or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) != 0o600
                or before.st_size != len(expected)
            ):

                raise ValueError("Unsafe installation marker.")

            identity = file_identity(before)

            chunks = []
            remaining = len(expected) + 1

            while remaining:

                chunk = os.read(
                    descriptor,
                    remaining,
                )

                if not chunk:
                    break

                chunks.append(chunk)
                remaining -= len(chunk)

            actual = b"".join(chunks)

            if not hmac.compare_digest(actual, expected):

                raise ValueError("Installation marker content mismatch.")

            def verify_identity():

                if file_identity(
                    os.fstat(descriptor)
                ) != identity:

                    raise ValueError("Installation marker changed.")

                if file_identity(
                    os.stat(
                        name,
                        dir_fd=directory,
                        follow_symlinks=False,
                    )
                ) != identity:

                    raise ValueError("Installation marker replaced.")

            verify_identity()
            checkpoint()
            verify_identity()
            checkpoint()

            return identity

        finally:

            os.close(descriptor)

    finally:

        os.close(directory)


def inspect_protected_production_program_objects(layout):
    """Return verified installer-owned program objects separately."""

    identity = inspect_production_installation_marker(layout)

    return {
        PRODUCTION_INSTALLATION_MARKER: identity,
    }


def _inspect_production_marker_at_program(program):
    """Verify installer-owned marker without changing filesystem evidence."""

    import os
    import stat
    import hmac

    if not isinstance(program, Path):
        raise ValueError("Canonical program path required.")
    name = PRODUCTION_INSTALLATION_MARKER
    expected = PRODUCTION_INSTALLATION_MARKER_DOCUMENT

    if not program.is_absolute() or program.resolve() != program:
        raise ValueError("Canonical production program directory required.")

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    directory = os.open("/", flags)

    try:

        for component in program.parts[1:]:

            child = os.open(
                component,
                flags,
                dir_fd=directory,
            )

            os.close(directory)
            directory = child

        def directory_identity(info):

            return (
                info.st_dev,
                info.st_ino,
                info.st_uid,
                info.st_mode,
            )

        def file_identity(info):

            return (
                info.st_dev,
                info.st_ino,
                info.st_uid,
                info.st_gid,
                info.st_mode,
                info.st_nlink,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        baseline = os.fstat(directory)

        if (
            not stat.S_ISDIR(baseline.st_mode)
            or baseline.st_uid != os.geteuid()
            or baseline.st_mode & 0o022
        ):

            raise ValueError("Unsafe production program directory.")

        def checkpoint():

            if directory_identity(
                os.fstat(directory)
            ) != directory_identity(baseline):

                raise ValueError("Production program directory changed.")

            if directory_identity(
                program.stat(follow_symlinks=False)
            ) != directory_identity(baseline):

                raise ValueError("Production program path changed.")

            if program.resolve() != program:

                raise ValueError("Production program path redirected.")

        checkpoint()

        descriptor = os.open(
            name,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

        try:

            before = os.fstat(descriptor)

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.geteuid()
                or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) != 0o600
                or before.st_size != len(expected)
            ):

                raise ValueError("Unsafe installation marker.")

            identity = file_identity(before)

            chunks = []
            remaining = len(expected) + 1

            while remaining:

                chunk = os.read(
                    descriptor,
                    remaining,
                )

                if not chunk:
                    break

                chunks.append(chunk)
                remaining -= len(chunk)

            actual = b"".join(chunks)

            if not hmac.compare_digest(actual, expected):

                raise ValueError("Installation marker content mismatch.")

            def verify_identity():

                if file_identity(
                    os.fstat(descriptor)
                ) != identity:

                    raise ValueError("Installation marker changed.")

                if file_identity(
                    os.stat(
                        name,
                        dir_fd=directory,
                        follow_symlinks=False,
                    )
                ) != identity:

                    raise ValueError("Installation marker replaced.")

            verify_identity()
            checkpoint()
            verify_identity()
            checkpoint()

            return identity

        finally:

            os.close(descriptor)

    finally:

        os.close(directory)
