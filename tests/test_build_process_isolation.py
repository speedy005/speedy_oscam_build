"""Offline tests for the process isolation foundations."""

from pathlib import Path

import pytest

from installer.process_isolation import (
    ProcessIsolationError,
    validate_absolute_path,
    paths_overlap,
    require_disjoint_paths,
    require_production_isolation,
)


@pytest.mark.parametrize("path", [
    None,
    "",
    "/tmp/example",
    Path("."),
    Path("relative"),
    Path("/"),
    Path("//example"),
    Path("/tmp/../example"),
    Path("/tmp/bad" + chr(10)),
    Path("/tmp/bad" + chr(127)),
])
def test_invalid_isolation_paths(path):
    with pytest.raises(
        ProcessIsolationError,
        match="Invalid isolation path",
    ):
        validate_absolute_path(path)


@pytest.mark.parametrize("path", [
    Path("/tmp/example"),
    Path("/home/user/program/.venv"),
    Path("/usr/bin/bwrap"),
])
def test_valid_isolation_paths(path):
    assert validate_absolute_path(path) == path


@pytest.mark.parametrize("first,second,expected", [
    ("/tmp/a", "/tmp/a", True),
    ("/tmp/a", "/tmp/a/b", True),
    ("/tmp/a/b", "/tmp/a", True),
    ("/tmp/a", "/tmp/ab", False),
    ("/tmp/a", "/tmp/b", False),
])
def test_isolation_path_overlap(first, second, expected):
    assert paths_overlap(
        Path(first), Path(second)
    ) is expected


def test_disjoint_isolation_paths():
    paths = (
        Path("/tmp/bootstrap"),
        Path("/tmp/dependencies"),
        Path("/home/user/program/.venv"),
    )

    assert require_disjoint_paths(paths) == paths


@pytest.mark.parametrize("paths", [
    ("/tmp/a", "/tmp/a"),
    ("/tmp/a", "/tmp/a/b"),
    ("/tmp/a/b", "/tmp/a"),
])
def test_overlapping_isolation_paths_rejected(paths):
    with pytest.raises(
        ProcessIsolationError,
        match="Isolation paths overlap",
    ):
        require_disjoint_paths(map(Path, paths))


def test_production_isolation_remains_blocked():
    with pytest.raises(
        ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        require_production_isolation()



import os

from installer import process_isolation as isolation


def test_existing_mount_directory(tmp_path):
    target = tmp_path / "mount"
    target.mkdir(mode=0o700)

    identities = isolation.inspect_mount_directory(
        target,
        owner_uid=os.geteuid(),
    )

    info = target.stat()

    assert identities[-1] == (
        info.st_dev, info.st_ino
    )


@pytest.mark.parametrize("kind", [
    "missing",
    "file",
    "symlink",
    "dangling_symlink",
    "symlink_parent",
])
def test_unsafe_mount_directory(tmp_path, kind):
    target = tmp_path / "mount"

    if kind == "file":
        target.write_text("not a directory")

    elif kind == "symlink":
        real = tmp_path / "real"
        real.mkdir()
        target.symlink_to(
            real, target_is_directory=True
        )

    elif kind == "dangling_symlink":
        target.symlink_to(
            tmp_path / "missing",
            target_is_directory=True,
        )

    elif kind == "symlink_parent":
        real = tmp_path / "real"
        real.mkdir()
        (real / "child").mkdir()
        target.symlink_to(
            real, target_is_directory=True
        )
        target = target / "child"

    with pytest.raises(ProcessIsolationError):
        isolation.inspect_mount_directory(
            target,
            owner_uid=os.geteuid(),
        )


@pytest.mark.parametrize("mode", [
    0o777,
    0o770,
    0o702,
    0o720,
])
def test_unsafe_mount_permissions(tmp_path, mode):
    target = tmp_path / "mount"
    target.mkdir()
    target.chmod(mode)

    with pytest.raises(
        ProcessIsolationError,
        match="Unsafe mount directory permissions",
    ):
        isolation.inspect_mount_directory(
            target,
            owner_uid=os.geteuid(),
        )


def test_unexpected_mount_owner(tmp_path):
    target = tmp_path / "mount"
    target.mkdir(mode=0o700)

    with pytest.raises(
        ProcessIsolationError,
        match="Unexpected mount directory owner",
    ):
        isolation.inspect_mount_directory(
            target,
            owner_uid=os.geteuid() + 1,
        )


@pytest.mark.parametrize("owner", [
    None, True, -1, "1000",
])
def test_invalid_mount_owner(tmp_path, owner):
    with pytest.raises(
        ProcessIsolationError,
        match="Invalid mount owner",
    ):
        isolation.inspect_mount_directory(
            tmp_path,
            owner_uid=owner,
        )


def test_distinct_mount_directories(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"

    first.mkdir(mode=0o700)
    second.mkdir(mode=0o700)

    assert isolation.require_distinct_mount_directories(
        (first, second),
        owner_uid=os.geteuid(),
    ) == (first, second)


def test_mount_identity_alias_rejected(
    tmp_path, monkeypatch
):
    first = tmp_path / "first"
    second = tmp_path / "second"

    def simulated_identity(path, *, owner_uid):
        return ((1, 1), (1, 2))

    monkeypatch.setattr(
        isolation,
        "inspect_mount_directory",
        simulated_identity,
    )

    with pytest.raises(
        ProcessIsolationError,
        match="Mount directory identities overlap",
    ):
        isolation.require_distinct_mount_directories(
            (first, second),
            owner_uid=os.geteuid(),
        )


def test_exact_writable_environment(tmp_path):
    program = tmp_path / "program"
    program.mkdir(mode=0o700)

    environment = program / ".venv"
    environment.mkdir(mode=0o700)

    assert isolation.validate_writable_environment(
        program, environment
    ) == environment


@pytest.mark.parametrize("location", [
    "other",
    "outside",
    "nested",
    "program",
])
def test_wrong_writable_environment(tmp_path, location):
    program = tmp_path / "program"
    program.mkdir(mode=0o700)

    paths = {
        "other": program / "other",
        "outside": tmp_path / ".venv",
        "nested": program / "nested" / ".venv",
        "program": program,
    }

    with pytest.raises(
        ProcessIsolationError,
        match="Unexpected writable environment",
    ):
        isolation.validate_writable_environment(
            program, paths[location]
        )


def test_symlink_writable_environment(tmp_path):
    program = tmp_path / "program"
    program.mkdir(mode=0o700)

    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)

    environment = program / ".venv"
    environment.symlink_to(
        outside, target_is_directory=True
    )

    with pytest.raises(ProcessIsolationError):
        isolation.validate_writable_environment(
            program, environment
        )


def test_writable_environment_identity_changed(
    tmp_path, monkeypatch
):
    program = tmp_path / "program"
    environment = program / ".venv"

    def simulated_identity(path, *, owner_uid):
        if path == program:
            return ((1, 1), (1, 2))
        return ((1, 1), (1, 3), (1, 4))

    monkeypatch.setattr(
        isolation,
        "inspect_mount_directory",
        simulated_identity,
    )

    with pytest.raises(
        ProcessIsolationError,
        match="Writable environment identity mismatch",
    ):
        isolation.validate_writable_environment(
            program, environment
        )



def _isolation_argument_fixture(tmp_path):
    program = tmp_path / "program"
    program.mkdir(mode=0o700)

    environment = program / ".venv"
    environment.mkdir(mode=0o700)

    bootstrap = tmp_path / "bootstrap"
    bootstrap.mkdir(mode=0o700)

    dependencies = tmp_path / "dependencies"
    dependencies.mkdir(mode=0o700)

    return {
        "program_root": program,
        "environment": environment,
        "package_directories": (
            bootstrap, dependencies
        ),
    }


def test_prepare_isolation_arguments(tmp_path):
    settings = _isolation_argument_fixture(tmp_path)

    arguments = isolation.prepare_isolation_arguments(
        **settings
    )

    assert isinstance(arguments, tuple)
    assert "--unshare-net" in arguments
    assert "--unshare-pid" in arguments
    assert "--unshare-ipc" in arguments
    assert "--unshare-user" in arguments
    assert "--unshare-uts" in arguments
    assert "--die-with-parent" in arguments
    assert "--new-session" in arguments
    assert "--clearenv" in arguments

    index = arguments.index("--cap-drop")
    assert arguments[index + 1] == "ALL"

    assert "--share-net" not in arguments
    assert "--unshare-user-try" not in arguments
    assert "--ro-bind-try" not in arguments
    assert "--bind-try" not in arguments
    assert "--" not in arguments
    assert "/usr/bin/bwrap" not in arguments


def test_only_environment_writable_mount(tmp_path):
    settings = _isolation_argument_fixture(tmp_path)

    arguments = isolation.prepare_isolation_arguments(
        **settings
    )

    assert arguments.count("--bind") == 1

    index = arguments.index("--bind")
    environment = str(settings["environment"])

    assert arguments[index + 1:index + 3] == (
        environment, environment
    )


def test_package_mounts_read_only(tmp_path):
    settings = _isolation_argument_fixture(tmp_path)

    arguments = isolation.prepare_isolation_arguments(
        **settings
    )

    mounts = [
        arguments[index + 1:index + 3]
        for index, value in enumerate(arguments)
        if value == "--ro-bind"
    ]

    assert mounts == [
        ("/usr", "/usr"),
        ("/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/certs/ca-certificates.crt"),
        *[
            (str(path), str(path))
            for path in settings["package_directories"]
        ],
    ]

    assert ("/", "/") not in mounts
    assert ("/home", "/home") not in mounts
    assert ("/mnt", "/mnt") not in mounts


def test_private_isolation_environment(tmp_path):
    settings = _isolation_argument_fixture(tmp_path)

    arguments = isolation.prepare_isolation_arguments(
        **settings
    )

    variables = {
        arguments[index + 1]: arguments[index + 2]
        for index, value in enumerate(arguments)
        if value == "--setenv"
    }

    assert variables["HOME"] == "/tmp/installer-home"
    assert variables["TMPDIR"] == "/tmp"
    assert variables["PIP_NO_INDEX"] == "1"
    assert variables["PIP_CONFIG_FILE"] == "/dev/null"
    assert variables["PYTHONNOUSERSITE"] == "1"

    for name in (
        "SSH_AUTH_SOCK",
        "PYTHONPATH",
        "PYTHONHOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "GITHUB_TOKEN",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
    ):
        assert name not in variables


def test_missing_isolation_packages(tmp_path):
    settings = _isolation_argument_fixture(tmp_path)
    settings["package_directories"] = ()

    with pytest.raises(
        ProcessIsolationError,
        match="Missing isolated package directories",
    ):
        isolation.prepare_isolation_arguments(**settings)


@pytest.mark.parametrize("kind", [
    "duplicate",
    "program_root",
    "environment",
    "nested",
    "symlink",
    "missing",
    "file",
])
def test_unsafe_isolation_package_mounts(tmp_path, kind):
    settings = _isolation_argument_fixture(tmp_path)

    first, second = settings["package_directories"]

    if kind == "duplicate":
        second = first
    elif kind == "program_root":
        second = settings["program_root"]
    elif kind == "environment":
        second = settings["environment"]
    elif kind == "nested":
        second = first / "nested"
        second.mkdir(mode=0o700)
    elif kind == "symlink":
        second = tmp_path / "alias"
        second.symlink_to(
            first, target_is_directory=True
        )
    elif kind == "missing":
        second = tmp_path / "missing"
    elif kind == "file":
        second = tmp_path / "package"
        second.write_text("not a directory")

    settings["package_directories"] = (first, second)

    with pytest.raises(ProcessIsolationError):
        isolation.prepare_isolation_arguments(**settings)


@pytest.mark.parametrize("path", [
    "/usr",
    "/etc",
    "/proc",
    "/mnt/c",
    "/home",
    "/tmp",
    "/",
])
def test_protected_mount_sources_rejected(
    tmp_path, monkeypatch, path
):
    settings = _isolation_argument_fixture(tmp_path)

    settings["package_directories"] = (
        Path(path),
    )

    monkeypatch.setattr(
        isolation,
        "require_distinct_mount_directories",
        lambda paths, **kwargs: tuple(paths),
    )

    with pytest.raises(ProcessIsolationError):
        isolation.prepare_isolation_arguments(**settings)


def test_isolation_arguments_do_not_authorize(tmp_path):
    settings = _isolation_argument_fixture(tmp_path)

    assert isolation.prepare_isolation_arguments(
        **settings
    )

    with pytest.raises(
        ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        isolation.require_production_isolation()


import pytest as _isolation_pytest


@_isolation_pytest.mark.parametrize(
    "damage, expected_error, expected_calls",
    [
        ("valid", None, 2),
        ("wrong_type", "Exact verified preparation required.", 0),
        ("inactive", "Live isolation preparation unavailable.", 1),
        ("replacement", "Original live preparation required.", 1),
        ("missing_bootstrap", "Protected package sessions required.", 1),
        ("missing_dependency", "Protected package sessions required.", 1),
        ("bootstrap_root", "Isolation session binding mismatch.", 1),
        ("dependency_root", "Isolation session binding mismatch.", 1),
        ("program_root", "Isolation environment binding mismatch.", 1),
        ("environment_root", "Isolation environment binding mismatch.", 1),
        ("bootstrap_interpreter", "Isolation environment binding mismatch.", 1),
        ("dependency_interpreter", "Isolation environment binding mismatch.", 1),
        ("changed_checkpoint", "Live isolation preparation changed.", 2),
        ("expired_checkpoint", "Live isolation preparation unavailable.", 2),
    ],
)
def test_transaction_isolation_binding(
    tmp_path,
    monkeypatch,
    damage,
    expected_error,
    expected_calls,
):
    """Test binding logic using explicitly simulated live evidence."""

    from types import SimpleNamespace
    from installer import process_isolation as isolation
    from installer import transaction_integration as transaction

    program = tmp_path / "program"
    environment = program / ".venv"
    bootstrap_root = tmp_path / "bootstrap"
    dependency_root = tmp_path / "dependencies"

    for directory in (
        program,
        environment,
        bootstrap_root,
        dependency_root,
    ):
        directory.mkdir(mode=0o700)

    interpreter = environment / "bin" / "python"

    bootstrap = SimpleNamespace(
        root=bootstrap_root,
        environment=SimpleNamespace(
            program_root=program,
            environment_root=environment,
            interpreter=interpreter,
        ),
    )

    dependency = SimpleNamespace(
        root=dependency_root,
        plan=SimpleNamespace(interpreter=interpreter),
    )

    preparation = object.__new__(
        transaction.VerifiedPreparation
    )

    fields = {
        "bootstrap_session": bootstrap,
        "dependency_session": dependency,
        "bootstrap_session_root": bootstrap_root,
        "dependency_session_root": dependency_root,
        "preflight": SimpleNamespace(program_root=program),
    }

    for name, value in fields.items():
        object.__setattr__(preparation, name, value)

    if damage == "missing_bootstrap":
        object.__setattr__(
            preparation, "bootstrap_session", None
        )

    elif damage == "missing_dependency":
        object.__setattr__(
            preparation, "dependency_session", None
        )

    elif damage == "bootstrap_root":
        bootstrap.root = tmp_path / "other-bootstrap"

    elif damage == "dependency_root":
        dependency.root = tmp_path / "other-dependency"

    elif damage == "program_root":
        bootstrap.environment.program_root = (
            tmp_path / "other-program"
        )

    elif damage == "environment_root":
        bootstrap.environment.environment_root = (
            program / "other-environment"
        )

    elif damage == "bootstrap_interpreter":
        bootstrap.environment.interpreter = (
            environment / "bin" / "other-python"
        )

    elif damage == "dependency_interpreter":
        dependency.plan.interpreter = (
            environment / "bin" / "other-python"
        )

    calls = []
    generated = []

    original_generator = isolation.prepare_isolation_arguments

    def simulated_verify(candidate):
        calls.append(candidate)

        assert candidate is preparation

        if damage == "inactive":
            raise transaction.TransactionIntegrationError(
                "Simulated inactive preparation."
            )

        if damage == "replacement":
            return object()

        if len(calls) == 2:
            if damage == "changed_checkpoint":
                return object()

            if damage == "expired_checkpoint":
                raise transaction.TransactionIntegrationError(
                    "Simulated expired preparation."
                )

        return preparation

    def observe_generator(**kwargs):
        generated.append(kwargs)
        return original_generator(**kwargs)

    monkeypatch.setattr(
        transaction,
        "verify_live_preparation",
        simulated_verify,
    )

    monkeypatch.setattr(
        isolation,
        "prepare_isolation_arguments",
        observe_generator,
    )

    candidate = (
        SimpleNamespace()
        if damage == "wrong_type"
        else preparation
    )

    if expected_error is None:
        arguments = (
            isolation.prepare_transaction_isolation_arguments(
                candidate
            )
        )

        assert arguments == original_generator(
            program_root=program,
            environment=environment,
            package_directories=(
                bootstrap_root,
                dependency_root,
            ),
        )

        assert "--unshare-net" in arguments
        assert "--clearenv" in arguments
        assert arguments.count("--bind") == 1

        index = arguments.index("--bind")

        assert arguments[index + 1] == str(environment)
        assert arguments[index + 2] == str(environment)

    else:
        with _isolation_pytest.raises(
            isolation.ProcessIsolationError
        ) as captured:
            isolation.prepare_transaction_isolation_arguments(
                candidate
            )

        assert str(captured.value) == expected_error

    assert len(calls) == expected_calls

    if damage in (
        "valid",
        "changed_checkpoint",
        "expired_checkpoint",
    ):
        assert generated == [{
            "program_root": program,
            "environment": environment,
            "package_directories": (
                bootstrap_root,
                dependency_root,
            ),
        }]
    else:
        assert generated == []

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        isolation.require_production_isolation()


def test_pinned_mount_directory(tmp_path):
    import os
    from installer import process_isolation as isolation

    directory = tmp_path / "mount"
    directory.mkdir(mode=0o700)

    expected = directory.stat()

    with isolation.pin_mount_directory(
        directory,
        owner_uid=os.geteuid(),
    ) as fd:

        actual = os.fstat(fd)

        assert actual.st_dev == expected.st_dev
        assert actual.st_ino == expected.st_ino
        assert not os.get_inheritable(fd)

    with _isolation_pytest.raises(OSError):
        os.fstat(fd)


def test_pinned_mount_survives_path_replacement(tmp_path):
    import os
    from installer import process_isolation as isolation

    directory = tmp_path / "mount"
    directory.mkdir(mode=0o700)

    (directory / "original.txt").write_text("original")

    expected = directory.stat()

    with isolation.pin_mount_directory(
        directory,
        owner_uid=os.geteuid(),
    ) as fd:

        moved = tmp_path / "original-mount"
        directory.rename(moved)

        directory.mkdir(mode=0o700)

        (directory / "replacement.txt").write_text(
            "replacement"
        )

        actual = os.fstat(fd)

        assert actual.st_dev == expected.st_dev
        assert actual.st_ino == expected.st_ino

        assert directory.stat().st_ino != actual.st_ino

        marker = os.open(
            "original.txt",
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=fd,
        )

        try:
            assert os.read(marker, 100) == b"original"
        finally:
            os.close(marker)

        with _isolation_pytest.raises(FileNotFoundError):
            os.stat("replacement.txt", dir_fd=fd)

    with _isolation_pytest.raises(OSError):
        os.fstat(fd)


@_isolation_pytest.mark.parametrize(
    "damage",
    (
        "missing",
        "file",
        "symlink",
        "symlink_parent",
        "unsafe_permissions",
        "wrong_owner",
    ),
)
def test_unsafe_pinned_mount_rejected(tmp_path, damage):
    import os
    from installer import process_isolation as isolation

    directory = tmp_path / "mount"
    owner = os.geteuid()

    if damage == "file":
        directory.write_text("not a directory")

    elif damage == "symlink":
        original = tmp_path / "original"
        original.mkdir(mode=0o700)
        directory.symlink_to(original, target_is_directory=True)

    elif damage == "symlink_parent":
        original = tmp_path / "original"
        original.mkdir(mode=0o700)

        (original / "mount").mkdir(mode=0o700)

        alias = tmp_path / "alias"
        alias.symlink_to(original, target_is_directory=True)

        directory = alias / "mount"

    elif damage == "unsafe_permissions":
        directory.mkdir(mode=0o700)
        directory.chmod(0o777)

    elif damage == "wrong_owner":
        directory.mkdir(mode=0o700)
        owner += 1

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError
    ):
        with isolation.pin_mount_directory(
            directory,
            owner_uid=owner,
        ):
            raise AssertionError(
                "Unsafe mount unexpectedly accepted."
            )


def test_pinned_mount_descriptor_cleanup_on_error(tmp_path):
    import os
    from installer import process_isolation as isolation

    directory = tmp_path / "mount"
    directory.mkdir(mode=0o700)

    class SimulatedFailure(Exception):
        pass

    with _isolation_pytest.raises(SimulatedFailure):
        with isolation.pin_mount_directory(
            directory,
            owner_uid=os.geteuid(),
        ) as fd:

            assert os.fstat(fd)
            raise SimulatedFailure()

    with _isolation_pytest.raises(OSError):
        os.fstat(fd)


def test_pinned_mount_identity_exchange_rejected(
    tmp_path,
    monkeypatch,
):
    import os
    from installer import process_isolation as isolation

    directory = tmp_path / "mount"
    directory.mkdir(mode=0o700)

    original_inspect = isolation.inspect_mount_directory
    calls = []

    def inspect_and_replace(path, *, owner_uid):
        identity = original_inspect(
            path,
            owner_uid=owner_uid,
        )

        calls.append(path)

        if len(calls) == 1:
            directory.rename(tmp_path / "old-mount")
            directory.mkdir(mode=0o700)

        return identity

    monkeypatch.setattr(
        isolation,
        "inspect_mount_directory",
        inspect_and_replace,
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Mount directory identity changed",
    ):
        with isolation.pin_mount_directory(
            directory,
            owner_uid=os.geteuid(),
        ):
            raise AssertionError(
                "Replaced mount unexpectedly accepted."
            )


def test_pinned_mount_does_not_authorize_execution(tmp_path):
    import os
    from installer import process_isolation as isolation

    directory = tmp_path / "mount"
    directory.mkdir(mode=0o700)

    with isolation.pin_mount_directory(
        directory,
        owner_uid=os.geteuid(),
    ):
        with _isolation_pytest.raises(
            isolation.ProcessIsolationError,
            match="Production isolation capability unavailable",
        ):
            isolation.require_production_isolation()


@_isolation_pytest.mark.parametrize(
    "encoded, decoded",
    [
        ("/tmp/plain", "/tmp/plain"),
        (r"/tmp/a\040b", "/tmp/a b"),
        (r"/tmp/a\011b", "/tmp/a\tb"),
        (r"/tmp/a\012b", "/tmp/a\nb"),
        (r"/tmp/a\134b", "/tmp/a\\b"),
        (r"/tmp/a\134040b", r"/tmp/a\040b"),
    ],
)
def test_mountinfo_path_decoding(encoded, decoded):
    from installer import process_isolation as isolation

    assert isolation.decode_mountinfo_path(encoded) == decoded


@_isolation_pytest.mark.parametrize(
    "encoded",
    (
        "",
        None,
        r"/tmp/a\999b",
        r"/tmp/a\04",
        "/tmp/a\\",
    ),
)
def test_invalid_mountinfo_escape(encoded):
    from installer import process_isolation as isolation

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError
    ):
        isolation.decode_mountinfo_path(encoded)


def _isolation_mountinfo_record(mount_id, destination):
    return (
        f"{mount_id} 1 0:42 / {destination} "
        "rw,relatime - tmpfs tmpfs rw\n"
    )


@_isolation_pytest.mark.parametrize(
    "destination, rejected",
    [
        ("/tmp", False),
        ("/tmp/other", False),
        ("/tmp/protected-other", False),
        ("/tmp/protected", True),
        ("/tmp/protected/child", True),
        ("/tmp/protected/child/deep", True),
        (r"/tmp/protected/a\040b", True),
        (r"/tmp/protected/a\134b", True),
    ],
)
def test_nested_mount_detection(destination, rejected):
    from pathlib import Path
    from installer import process_isolation as isolation

    snapshot = (
        _isolation_mountinfo_record(1, "/")
        + _isolation_mountinfo_record(2, destination)
    )

    protected = (Path("/tmp/protected"),)

    if rejected:
        with _isolation_pytest.raises(
            isolation.ProcessIsolationError,
            match="Unexpected protected directory mount",
        ):
            isolation.require_no_nested_mounts(
                protected,
                mountinfo=snapshot,
            )
    else:
        isolation.require_no_nested_mounts(
            protected,
            mountinfo=snapshot,
        )


@_isolation_pytest.mark.parametrize(
    "content",
    [
        "",
        "invalid record",
        "1 1 0:42 / / rw tmpfs tmpfs rw",
        "x 1 0:42 / / rw - tmpfs tmpfs rw",
        "1 1 invalid / / rw - tmpfs tmpfs rw",
        "1 1 0:42 / relative rw - tmpfs tmpfs rw",
        "1 1 0:42 / /tmp/../etc rw - tmpfs tmpfs rw",
        "1 1 0:42 / /tmp rw - tmpfs tmpfs rw",
    ],
)
def test_invalid_mountinfo_snapshot(content):
    from installer import process_isolation as isolation

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError
    ):
        isolation.parse_mountinfo_paths(content)


def test_duplicate_mountinfo_identity():
    from installer import process_isolation as isolation

    snapshot = (
        _isolation_mountinfo_record(1, "/")
        + _isolation_mountinfo_record(1, "/tmp")
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Duplicate mountinfo identity",
    ):
        isolation.parse_mountinfo_paths(snapshot)


def test_real_mountinfo_snapshot(tmp_path):
    from pathlib import Path
    from installer import process_isolation as isolation

    content = Path("/proc/self/mountinfo").read_text(
        encoding="utf-8",
        errors="surrogateescape",
    )

    mounts = isolation.parse_mountinfo_paths(content)

    assert Path("/") in mounts

    directory = tmp_path / "protected"
    directory.mkdir(mode=0o700)

    isolation.require_no_nested_mounts((directory,))

    print("Reale Linux-Mount-Tabelle erfolgreich geprueft.")


def test_multiple_protected_mount_roots():
    from pathlib import Path
    from installer import process_isolation as isolation

    snapshot = (
        _isolation_mountinfo_record(1, "/")
        + _isolation_mountinfo_record(
            2, "/tmp/dependencies/nested"
        )
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Unexpected protected directory mount",
    ):
        isolation.require_no_nested_mounts(
            (
                Path("/tmp/program/.venv"),
                Path("/tmp/bootstrap"),
                Path("/tmp/dependencies"),
            ),
            mountinfo=snapshot,
        )


def test_mountinfo_check_does_not_authorize():
    from pathlib import Path
    from installer import process_isolation as isolation

    isolation.require_no_nested_mounts(
        (Path("/tmp/protected"),),
        mountinfo=_isolation_mountinfo_record(1, "/"),
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        isolation.require_production_isolation()


def _isolation_pinned_layout(tmp_path):
    program = tmp_path / "program"
    environment = program / ".venv"

    bootstrap = tmp_path / "bootstrap"
    dependencies = tmp_path / "dependencies"

    for path in (
        program,
        environment,
        bootstrap,
        dependencies,
    ):
        path.mkdir(mode=0o700)

    return {
        "program_root": program,
        "environment": environment,
        "package_directories": (
            bootstrap,
            dependencies,
        ),
    }


def test_descriptor_backed_isolation_arguments(tmp_path):
    import os
    from installer import process_isolation as isolation

    layout = _isolation_pinned_layout(tmp_path)

    expected = (
        layout["environment"],
        *layout["package_directories"],
    )

    with isolation.prepare_pinned_isolation_arguments(
        **layout
    ) as result:

        arguments, descriptors = result

        assert type(arguments) is tuple
        assert type(descriptors) is tuple
        assert len(descriptors) == 3
        assert len(set(descriptors)) == 3

        for path, fd in zip(expected, descriptors):

            actual = os.fstat(fd)
            original = path.stat()

            assert actual.st_dev == original.st_dev
            assert actual.st_ino == original.st_ino
            assert not os.get_inheritable(fd)

            assert (
                str(fd)
            ) in arguments

        mounts = [
            arguments[index:index + 3]
            for index, value in enumerate(arguments)
            if value in (
                "--bind",
                "--ro-bind",
                "--bind-fd",
                "--ro-bind-fd",
            )
        ]

        assert mounts == [
            ("--ro-bind", "/usr", "/usr"),
            (
                "--ro-bind",
                "/etc/ssl/certs/ca-certificates.crt",
                "/etc/ssl/certs/ca-certificates.crt",
            ),
            (
                "--ro-bind-fd",
                str(descriptors[1]),
                str(expected[1]),
            ),
            (
                "--ro-bind-fd",
                str(descriptors[2]),
                str(expected[2]),
            ),
            (
                "--bind-fd",
                str(descriptors[0]),
                str(expected[0]),
            ),
        ]

        assert arguments.count("--bind-fd") == 1
        assert arguments.count("--ro-bind-fd") == 2
        assert "--bind" not in arguments
        assert not any(
            value.startswith("/proc/self/fd/")
            for value in arguments
        )
        assert "--unshare-net" in arguments
        assert "--clearenv" in arguments

    for fd in descriptors:
        with _isolation_pytest.raises(OSError):
            os.fstat(fd)


def test_descriptor_handoff_cleanup_on_error(tmp_path):
    import os
    from installer import process_isolation as isolation

    layout = _isolation_pinned_layout(tmp_path)

    class SimulatedFailure(Exception):
        pass

    with _isolation_pytest.raises(SimulatedFailure):
        with isolation.prepare_pinned_isolation_arguments(
            **layout
        ) as result:

            _, descriptors = result

            raise SimulatedFailure()

    for fd in descriptors:
        with _isolation_pytest.raises(OSError):
            os.fstat(fd)


@_isolation_pytest.mark.parametrize(
    "checkpoint",
    (1, 2),
)
def test_descriptor_handoff_mount_rejection(
    tmp_path,
    monkeypatch,
    checkpoint,
):
    import os
    from contextlib import contextmanager
    from installer import process_isolation as isolation

    layout = _isolation_pinned_layout(tmp_path)

    original_check = isolation.require_no_nested_mounts
    original_pin = isolation.pin_mount_directory

    checks = []
    descriptors = []

    def check(paths):
        checks.append(paths)

        if len(checks) == checkpoint:
            raise isolation.ProcessIsolationError(
                "Simulated unexpected nested mount."
            )

        original_check(paths)

    @contextmanager
    def observe_pin(path, *, owner_uid):
        with original_pin(
            path,
            owner_uid=owner_uid,
        ) as fd:

            descriptors.append(fd)
            yield fd

    monkeypatch.setattr(
        isolation,
        "require_no_nested_mounts",
        check,
    )

    monkeypatch.setattr(
        isolation,
        "pin_mount_directory",
        observe_pin,
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Simulated unexpected nested mount",
    ):
        with isolation.prepare_pinned_isolation_arguments(
            **layout
        ):
            raise AssertionError(
                "Unsafe handoff accepted."
            )

    assert len(checks) == checkpoint

    if checkpoint == 1:
        assert descriptors == []
    else:
        assert len(descriptors) == 3

    for fd in descriptors:
        with _isolation_pytest.raises(OSError):
            os.fstat(fd)


@_isolation_pytest.mark.parametrize(
    "damage",
    (
        "unknown_source",
        "wrong_destination",
        "wrong_mode",
        "duplicate",
        "missing",
    ),
)
def test_descriptor_handoff_rejects_invalid_mounts(
    tmp_path,
    monkeypatch,
    damage,
):
    import os
    from contextlib import contextmanager
    from installer import process_isolation as isolation

    layout = _isolation_pinned_layout(tmp_path)

    original = isolation.prepare_isolation_arguments(
        **layout
    )

    altered = list(original)

    index = altered.index("--bind")

    if damage == "unknown_source":
        altered[index + 1] = str(tmp_path / "unknown")

    elif damage == "wrong_destination":
        altered[index + 2] = str(tmp_path / "unknown")

    elif damage == "wrong_mode":
        altered[index] = "--ro-bind"

    elif damage == "duplicate":
        altered.extend(altered[index:index + 3])

    elif damage == "missing":
        del altered[index:index + 3]

    original_pin = isolation.pin_mount_directory
    descriptors = []

    @contextmanager
    def observe_pin(path, *, owner_uid):
        with original_pin(
            path,
            owner_uid=owner_uid,
        ) as fd:

            descriptors.append(fd)
            yield fd

    monkeypatch.setattr(
        isolation,
        "prepare_isolation_arguments",
        lambda **kwargs: tuple(altered),
    )

    monkeypatch.setattr(
        isolation,
        "pin_mount_directory",
        observe_pin,
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError
    ):
        with isolation.prepare_pinned_isolation_arguments(
            **layout
        ):
            raise AssertionError(
                "Invalid mount unexpectedly accepted."
            )

    assert len(descriptors) == 3

    for fd in descriptors:
        with _isolation_pytest.raises(OSError):
            os.fstat(fd)


def test_descriptor_handoff_path_exchange(
    tmp_path,
    monkeypatch,
):
    import os
    from contextlib import contextmanager
    from installer import process_isolation as isolation

    layout = _isolation_pinned_layout(tmp_path)

    original_pin = isolation.pin_mount_directory
    descriptors = []

    @contextmanager
    def exchange_pin(path, *, owner_uid):
        with original_pin(
            path,
            owner_uid=owner_uid,
        ) as fd:

            descriptors.append(fd)

            if path == layout["environment"]:
                path.rename(
                    path.parent / "old-environment"
                )

                path.mkdir(mode=0o700)

            yield fd

    monkeypatch.setattr(
        isolation,
        "pin_mount_directory",
        exchange_pin,
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Mount identity changed before handoff",
    ):
        with isolation.prepare_pinned_isolation_arguments(
            **layout
        ):
            raise AssertionError(
                "Exchanged mount unexpectedly accepted."
            )

    assert len(descriptors) == 3

    for fd in descriptors:
        with _isolation_pytest.raises(OSError):
            os.fstat(fd)


def test_pinned_transaction_invalid_preparation():
    from installer import process_isolation as isolation

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Exact verified preparation required",
    ):
        with isolation.prepare_pinned_transaction_isolation(
            None
        ):
            raise AssertionError(
                "Invalid preparation accepted."
            )


def test_descriptor_handoff_does_not_authorize(tmp_path):
    from installer import process_isolation as isolation

    layout = _isolation_pinned_layout(tmp_path)

    with isolation.prepare_pinned_isolation_arguments(
        **layout
    ):
        with _isolation_pytest.raises(
            isolation.ProcessIsolationError,
            match="Production isolation capability unavailable",
        ):
            isolation.require_production_isolation()




@_isolation_pytest.mark.parametrize(
    "invalid_digest",
    [
        None,
        True,
        123,
        b"a" * 64,
        "",
        "a" * 63,
        "a" * 65,
        "A" * 64,
        "g" * 64,
        " " + "a" * 63,
        "a" * 63 + "\n",
    ],
)
def test_backend_identity_invalid_digest(
    monkeypatch, invalid_digest
):
    from installer import process_isolation as isolation

    def forbidden():
        raise AssertionError(
            "Backend measurement must not be called."
        )

    monkeypatch.setattr(
        isolation,
        "measure_isolation_backend",
        forbidden,
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Invalid expected isolation backend digest",
    ):
        isolation.verify_isolation_backend_identity(
            invalid_digest
        )


def test_backend_identity_exact_match(monkeypatch):
    from installer import process_isolation as isolation

    calls = []

    def measure():
        calls.append(True)
        return "a" * 64

    monkeypatch.setattr(
        isolation,
        "measure_isolation_backend",
        measure,
    )

    assert (
        isolation.verify_isolation_backend_identity(
            "a" * 64
        )
        == "a" * 64
    )

    assert calls == [True]


def test_backend_identity_mismatch(monkeypatch):
    from installer import process_isolation as isolation

    monkeypatch.setattr(
        isolation,
        "measure_isolation_backend",
        lambda: "b" * 64,
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Isolation backend identity mismatch",
    ):
        isolation.verify_isolation_backend_identity(
            "a" * 64
        )


def test_backend_identity_measurement_failure(
    monkeypatch
):
    from installer import process_isolation as isolation

    def unavailable():
        raise isolation.ProcessIsolationError(
            "Isolation backend unavailable."
        )

    monkeypatch.setattr(
        isolation,
        "measure_isolation_backend",
        unavailable,
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Isolation backend unavailable",
    ):
        isolation.verify_isolation_backend_identity(
            "a" * 64
        )


def test_backend_identity_changed_between_checks(
    monkeypatch
):
    from installer import process_isolation as isolation

    values = iter(("a" * 64, "b" * 64))

    monkeypatch.setattr(
        isolation,
        "measure_isolation_backend",
        lambda: next(values),
    )

    assert (
        isolation.verify_isolation_backend_identity(
            "a" * 64
        )
        == "a" * 64
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Isolation backend identity mismatch",
    ):
        isolation.verify_isolation_backend_identity(
            "a" * 64
        )


def test_backend_identity_does_not_authorize(
    monkeypatch
):
    from installer import process_isolation as isolation

    monkeypatch.setattr(
        isolation,
        "measure_isolation_backend",
        lambda: "a" * 64,
    )

    isolation.verify_isolation_backend_identity(
        "a" * 64
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        isolation.require_production_isolation()



@_isolation_pytest.mark.parametrize(
    "phase",
    [
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    ],
)
def test_isolated_process_preparation(
    tmp_path, monkeypatch, phase
):
    import os
    from contextlib import contextmanager
    from types import SimpleNamespace

    from installer import process_execution as execution
    from installer import process_isolation as isolation
    from installer import transaction_integration as transaction

    program = tmp_path / "program"
    environment = program / ".venv"
    bootstrap = tmp_path / "bootstrap"
    dependency = tmp_path / "dependency"

    for path in (
        program, environment, bootstrap, dependency
    ):
        path.mkdir(mode=0o700)

    interpreter = environment / "bin" / "python"

    commands = {
        "offline_bootstrap": (
            str(interpreter), "-I", "-B",
            "-m", "pip", "bootstrap-test",
        ),
        "offline_dependencies": (
            str(interpreter), "-I", "-B",
            "-m", "pip", "dependency-test",
        ),
        "dependency_check": (
            str(interpreter), "-I", "-B",
            "-m", "pip", "check",
        ),
    }

    preparation = object.__new__(
        transaction.VerifiedPreparation
    )

    values = {
        "preflight": SimpleNamespace(
            program_root=program,
            bootstrap=SimpleNamespace(
                command=commands["offline_bootstrap"]
            ),
        ),
        "bootstrap_session": SimpleNamespace(
            root=bootstrap,
            environment=SimpleNamespace(
                program_root=program,
                environment_root=environment,
                interpreter=interpreter,
            ),
        ),
        "dependency_session": SimpleNamespace(
            root=dependency,
            plan=SimpleNamespace(
                interpreter=interpreter,
                installation_command=commands[
                    "offline_dependencies"
                ],
                verification_command=commands[
                    "dependency_check"
                ],
            ),
        ),
        "bootstrap_session_root": bootstrap,
        "dependency_session_root": dependency,
    }

    for name, value in values.items():
        object.__setattr__(preparation, name, value)

    verification_calls = []
    backend_calls = []

    def verify(value):
        assert value is preparation
        verification_calls.append(value)
        return preparation

    def measure(expected):
        assert expected == "a" * 64
        backend_calls.append(expected)
        return expected

    monkeypatch.setattr(
        transaction, "verify_live_preparation", verify
    )

    monkeypatch.setattr(
        isolation,
        "verify_isolation_backend_identity",
        measure,
    )

    def forbidden(*args, **kwargs):
        raise AssertionError(
            "Process execution is forbidden."
        )

    monkeypatch.setattr(
        execution.subprocess, "Popen", forbidden
    )

    with execution.prepare_isolated_installer_process(
        preparation,
        phase=phase,
        expected_backend_sha256="a" * 64,
        timeout=60,
    ) as result:

        command, descriptors, timeout = result

        assert command[0] == "/usr/bin/bwrap"
        assert command.count("--bind-fd") == 1
        assert command.count("--ro-bind-fd") == 2
        assert "--bind" not in command
        assert command[command.index("--") + 1:] == (
            commands[phase]
        )

        assert timeout == 60
        assert len(descriptors) == 3
        assert len(set(descriptors)) == 3

        for fd, path in zip(
            descriptors,
            (environment, bootstrap, dependency),
        ):
            info = os.fstat(fd)
            expected = path.stat()

            assert (
                info.st_dev, info.st_ino
            ) == (
                expected.st_dev, expected.st_ino
            )

            assert not os.get_inheritable(fd)

    for fd in descriptors:
        with _isolation_pytest.raises(OSError):
            os.fstat(fd)

    assert len(verification_calls) >= 2
    assert backend_calls == ["a" * 64] * 2

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        isolation.require_production_isolation()


@_isolation_pytest.mark.parametrize(
    "phase",
    [
        None,
        True,
        "",
        "unknown",
        "shell",
        ("dependency_check",),
    ],
)
def test_isolated_process_invalid_phase(phase):
    from installer import process_execution as execution

    with _isolation_pytest.raises(
        execution.ProcessExecutionError,
        match="Unknown isolated process phase",
    ):
        with execution.prepare_isolated_installer_process(
            None,
            phase=phase,
            expected_backend_sha256="a" * 64,
        ):
            raise AssertionError("Unexpected preparation.")


@_isolation_pytest.mark.parametrize(
    "timeout",
    [None, True, 0, -1, 1801, 1.5, "300"],
)
def test_isolated_process_invalid_timeout(timeout):
    from installer import process_execution as execution

    with _isolation_pytest.raises(
        execution.ProcessExecutionError,
        match="Invalid isolated process timeout",
    ):
        with execution.prepare_isolated_installer_process(
            None,
            phase="dependency_check",
            expected_backend_sha256="a" * 64,
            timeout=timeout,
        ):
            raise AssertionError("Unexpected preparation.")


def test_isolated_process_invalid_preparation():
    from installer import process_execution as execution

    with _isolation_pytest.raises(
        execution.ProcessExecutionError,
        match="Exact verified preparation required",
    ):
        with execution.prepare_isolated_installer_process(
            None,
            phase="dependency_check",
            expected_backend_sha256="a" * 64,
        ):
            raise AssertionError("Unexpected preparation.")



@_isolation_pytest.mark.parametrize(
    "damage,expected",
    [
        (
            "expired",
            "Live process preparation unavailable",
        ),
        (
            "replacement",
            "Original live process preparation required",
        ),
        (
            "missing_bootstrap",
            "Protected process sessions required",
        ),
        (
            "missing_dependency",
            "Protected process sessions required",
        ),
        (
            "wrong_environment",
            "Isolated process interpreter mismatch",
        ),
        (
            "wrong_interpreter",
            "Isolated process interpreter mismatch",
        ),
        (
            "wrong_dependency_interpreter",
            "Isolated process interpreter mismatch",
        ),
        (
            "command_list",
            "Invalid isolated process command",
        ),
        (
            "empty_command",
            "Invalid isolated process command",
        ),
        (
            "foreign_executable",
            "Invalid isolated process command",
        ),
        (
            "empty_argument",
            "Invalid isolated process command",
        ),
        (
            "nul_argument",
            "Invalid isolated process command",
        ),
        (
            "non_string_argument",
            "Invalid isolated process command",
        ),
        (
            "backend_initial",
            "Isolation backend identity mismatch",
        ),
        (
            "backend_final",
            "Isolation backend identity mismatch",
        ),
        (
            "changed_command",
            "Isolated process command changed",
        ),
        (
            "expired_final",
            "Live process preparation unavailable",
        ),
        (
            "replacement_final",
            "Original live process preparation required",
        ),
        (
            "duplicate_descriptors",
            "Invalid isolated process descriptors",
        ),
        (
            "missing_descriptor",
            "Invalid isolated process descriptors",
        ),
        (
            "standard_descriptor",
            "Invalid isolated process descriptors",
        ),
        (
            "boolean_descriptor",
            "Invalid isolated process descriptors",
        ),
        (
            "descriptor_list",
            "Invalid isolated process descriptors",
        ),
        (
            "empty_arguments",
            "Invalid isolated process descriptors",
        ),
        (
            "inheritable_descriptor",
            "Unexpected inheritable process descriptor",
        ),
    ],
)
def test_isolated_process_manipulation_rejected(
    tmp_path, monkeypatch, damage, expected
):
    import os

    from contextlib import contextmanager
    from types import SimpleNamespace

    from installer import process_execution as execution
    from installer import process_isolation as isolation
    from installer import transaction_integration as transaction

    program = tmp_path / "program"
    environment = program / ".venv"
    bootstrap = tmp_path / "bootstrap"
    dependency = tmp_path / "dependency"

    for path in (
        program,
        environment,
        bootstrap,
        dependency,
    ):
        path.mkdir(mode=0o700)

    interpreter = environment / "bin" / "python"

    command = (
        str(interpreter),
        "-I",
        "-B",
        "-m",
        "pip",
        "check",
    )

    preparation = object.__new__(
        transaction.VerifiedPreparation
    )

    values = {
        "preflight": SimpleNamespace(
            program_root=program,
            bootstrap=SimpleNamespace(
                command=command,
            ),
        ),
        "bootstrap_session": SimpleNamespace(
            root=bootstrap,
            environment=SimpleNamespace(
                program_root=program,
                environment_root=environment,
                interpreter=interpreter,
            ),
        ),
        "dependency_session": SimpleNamespace(
            root=dependency,
            plan=SimpleNamespace(
                interpreter=interpreter,
                installation_command=command,
                verification_command=command,
            ),
        ),
        "bootstrap_session_root": bootstrap,
        "dependency_session_root": dependency,
    }

    for name, value in values.items():
        object.__setattr__(
            preparation, name, value
        )

    plan = preparation.dependency_session.plan
    boot = preparation.bootstrap_session.environment

    if damage == "missing_bootstrap":
        object.__setattr__(
            preparation,
            "bootstrap_session",
            None,
        )

    elif damage == "missing_dependency":
        object.__setattr__(
            preparation,
            "dependency_session",
            None,
        )

    elif damage == "wrong_environment":
        boot.environment_root = tmp_path / "foreign"

    elif damage == "wrong_interpreter":
        boot.interpreter = tmp_path / "foreign-python"

    elif damage == "wrong_dependency_interpreter":
        plan.interpreter = tmp_path / "foreign-python"

    elif damage == "command_list":
        plan.verification_command = list(command)

    elif damage == "empty_command":
        plan.verification_command = ()

    elif damage == "foreign_executable":
        plan.verification_command = (
            "/usr/bin/python3",
            *command[1:],
        )

    elif damage == "empty_argument":
        plan.verification_command = command + ("",)

    elif damage == "nul_argument":
        plan.verification_command = command + (
            "invalid\x00argument",
        )

    elif damage == "non_string_argument":
        plan.verification_command = command + (123,)

    verify_calls = []
    backend_calls = []
    mount_calls = []
    opened = []
    closed = []

    def verify(value):
        assert value is preparation

        verify_calls.append(value)
        number = len(verify_calls)

        if (
            damage == "expired"
            or (
                damage == "expired_final"
                and number == 2
            )
        ):
            raise transaction.TransactionIntegrationError(
                "Expired test preparation."
            )

        if (
            damage == "replacement"
            or (
                damage == "replacement_final"
                and number == 2
            )
        ):
            return object.__new__(
                transaction.VerifiedPreparation
            )

        if (
            damage == "changed_command"
            and number == 2
        ):
            plan.verification_command = command + (
                "changed-test-argument",
            )

        return preparation

    def measure(expected_digest):
        assert expected_digest == "a" * 64

        backend_calls.append(expected_digest)
        number = len(backend_calls)

        if (
            damage == "backend_initial"
            or (
                damage == "backend_final"
                and number == 2
            )
        ):
            raise isolation.ProcessIsolationError(
                "Isolation backend identity mismatch."
            )

        return expected_digest

    @contextmanager
    def pinned(value):
        assert value is preparation

        mount_calls.append(True)

        try:
            for directory in (
                environment,
                bootstrap,
                dependency,
            ):
                fd = os.open(
                    directory,
                    os.O_PATH
                    | os.O_DIRECTORY
                    | os.O_NOFOLLOW
                    | os.O_CLOEXEC,
                )

                opened.append(fd)

            descriptors = tuple(opened)

            arguments = (
                "--bind-fd",
                str(opened[0]),
                str(environment),
                "--ro-bind-fd",
                str(opened[1]),
                str(bootstrap),
                "--ro-bind-fd",
                str(opened[2]),
                str(dependency),
            )

            if damage == "duplicate_descriptors":
                descriptors = (
                    opened[0],
                    opened[0],
                    opened[2],
                )

            elif damage == "missing_descriptor":
                descriptors = tuple(opened[:2])

            elif damage == "standard_descriptor":
                descriptors = (
                    0,
                    opened[1],
                    opened[2],
                )

            elif damage == "boolean_descriptor":
                descriptors = (
                    True,
                    opened[1],
                    opened[2],
                )

            elif damage == "descriptor_list":
                descriptors = list(opened)

            elif damage == "empty_arguments":
                arguments = ()

            elif damage == "inheritable_descriptor":
                os.set_inheritable(
                    opened[0], True
                )

            yield arguments, descriptors

        finally:
            for fd in reversed(opened):
                os.close(fd)
                closed.append(fd)

    monkeypatch.setattr(
        transaction,
        "verify_live_preparation",
        verify,
    )

    monkeypatch.setattr(
        isolation,
        "verify_isolation_backend_identity",
        measure,
    )

    monkeypatch.setattr(
        isolation,
        "prepare_pinned_transaction_isolation",
        pinned,
    )

    def forbidden(*args, **kwargs):
        raise AssertionError(
            "Process execution is forbidden."
        )

    monkeypatch.setattr(
        execution.subprocess,
        "Popen",
        forbidden,
    )

    with _isolation_pytest.raises(
        (
            execution.ProcessExecutionError,
            isolation.ProcessIsolationError,
        ),
        match=expected,
    ):
        with execution.prepare_isolated_installer_process(
            preparation,
            phase="dependency_check",
            expected_backend_sha256="a" * 64,
        ):
            raise AssertionError(
                "Manipulated preparation accepted."
            )

    assert sorted(opened) == sorted(closed)

    for fd in opened:
        with _isolation_pytest.raises(OSError):
            os.fstat(fd)

    if damage in (
        "expired",
        "replacement",
        "missing_bootstrap",
        "missing_dependency",
        "wrong_environment",
        "wrong_interpreter",
        "wrong_dependency_interpreter",
        "command_list",
        "empty_command",
        "foreign_executable",
        "empty_argument",
        "nul_argument",
        "non_string_argument",
    ):
        assert backend_calls == []
        assert mount_calls == []
        assert opened == []

    elif damage == "backend_initial":
        assert len(backend_calls) == 1
        assert mount_calls == []
        assert opened == []

    else:
        assert mount_calls == [True]
        assert len(opened) == 3
        assert len(closed) == 3

    if damage == "backend_final":
        assert len(backend_calls) == 2

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        isolation.require_production_isolation()


def test_protected_runner_production_gate(monkeypatch):
    from installer import process_execution as execution
    from installer import process_isolation as isolation

    def forbidden(*args, **kwargs):
        raise AssertionError(
            "Production gate was bypassed."
        )

    monkeypatch.setattr(
        execution,
        "prepare_isolated_installer_process",
        forbidden,
    )

    monkeypatch.setattr(
        execution.subprocess,
        "Popen",
        forbidden,
    )

    with _isolation_pytest.raises(
        isolation.ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        execution.run_isolated_installer_process(
            None,
            phase="dependency_check",
            expected_backend_sha256="a" * 64,
        )


@_isolation_pytest.mark.parametrize(
    "scenario",
    [
        "success",
        "nonzero",
        "negative",
        "invalid_returncode",
        "boolean_returncode",
        "spawn_failure",
        "timeout",
        "timeout_already_exited",
        "timeout_missing_process",
        "keyboard_interrupt",
        "wait_failure",
        "cleanup_signal_failure",
        "cleanup_wait_failure",
        "cleanup_invalid_returncode",
        "cleanup_poll_failure",
        "invalid_command",
        "foreign_backend",
        "duplicate_descriptors",
        "missing_descriptor",
        "standard_descriptor",
        "boolean_descriptor",
        "descriptor_list",
        "inheritable_descriptor",
        "wrong_timeout",
        "boolean_timeout",
    ],
)
def test_protected_runner_simulated_execution(
    tmp_path, monkeypatch, scenario
):
    import os
    import signal
    import subprocess

    from contextlib import contextmanager

    from installer import process_execution as execution
    from installer import process_isolation as isolation

    preparation = object()
    opened = []
    closed = []
    launches = []
    waits = []
    signals = []
    authorizations = []
    preparations = []
    polls = []

    expected_command = (
        "/usr/bin/bwrap",
        "--unshare-net",
        "--",
        "/test/.venv/bin/python",
        "-I",
        "-B",
        "-m",
        "pip",
        "check",
    )

    def authorize():
        authorizations.append(True)

    monkeypatch.setattr(
        isolation,
        "require_production_isolation",
        authorize,
    )

    @contextmanager
    def prepare(
        value,
        *,
        phase,
        expected_backend_sha256,
        timeout,
    ):
        assert value is preparation
        assert phase == "dependency_check"
        assert expected_backend_sha256 == "a" * 64
        assert timeout == 60

        preparations.append(True)

        try:
            for name in (
                "environment",
                "bootstrap",
                "dependency",
            ):
                directory = tmp_path / name
                directory.mkdir(mode=0o700)

                fd = os.open(
                    directory,
                    os.O_PATH
                    | os.O_DIRECTORY
                    | os.O_NOFOLLOW
                    | os.O_CLOEXEC,
                )

                opened.append(fd)

            command = expected_command
            descriptors = tuple(opened)
            verified_timeout = 60

            if scenario == "invalid_command":
                command = list(command)

            elif scenario == "foreign_backend":
                command = (
                    "/bin/sh",
                    *command[1:],
                )

            elif scenario == "duplicate_descriptors":
                descriptors = (
                    opened[0],
                    opened[0],
                    opened[2],
                )

            elif scenario == "missing_descriptor":
                descriptors = tuple(opened[:2])

            elif scenario == "standard_descriptor":
                descriptors = (
                    0, opened[1], opened[2]
                )

            elif scenario == "boolean_descriptor":
                descriptors = (
                    True, opened[1], opened[2]
                )

            elif scenario == "descriptor_list":
                descriptors = list(opened)

            elif scenario == "inheritable_descriptor":
                os.set_inheritable(opened[0], True)

            elif scenario == "wrong_timeout":
                verified_timeout = 61

            elif scenario == "boolean_timeout":
                verified_timeout = True

            yield (
                command,
                descriptors,
                verified_timeout,
            )

        finally:
            for fd in reversed(opened):
                os.close(fd)
                closed.append(fd)

    monkeypatch.setattr(
        execution,
        "prepare_isolated_installer_process",
        prepare,
    )

    class FakeProcess:
        pid = 987654

        def poll(self):
            polls.append(True)

            if scenario == "cleanup_poll_failure":
                raise OSError("Simulated poll failure.")

            if scenario == "timeout_already_exited":
                return 0

            return None

        def wait(self, *, timeout):
            waits.append(timeout)

            if len(waits) == 1:
                assert timeout == 60

                if scenario == "success":
                    return 0

                if scenario == "nonzero":
                    return 7

                if scenario == "negative":
                    return -9

                if scenario == "invalid_returncode":
                    return None

                if scenario == "boolean_returncode":
                    return False

                if scenario == "keyboard_interrupt":
                    raise KeyboardInterrupt()

                if scenario == "wait_failure":
                    raise OSError(
                        "Simulated wait failure."
                    )

                raise subprocess.TimeoutExpired(
                    expected_command,
                    timeout,
                )

            assert timeout == 10

            if scenario == "cleanup_wait_failure":
                raise subprocess.TimeoutExpired(
                    expected_command,
                    timeout,
                )

            if scenario == "cleanup_invalid_returncode":
                return None

            if scenario == "timeout_already_exited":
                return 0

            return -9

    def fake_popen(command, **kwargs):
        launches.append((command, kwargs))

        assert command == expected_command

        assert kwargs == {
            "cwd": "/",
            "env": {
                "PATH": "/usr/bin:/bin",
                "LANG": "C",
                "LC_ALL": "C",
            },
            "shell": False,
            "stdin": subprocess.DEVNULL,
            "close_fds": True,
            "pass_fds": tuple(opened),
            "start_new_session": True,
        }

        for fd in opened:
            os.fstat(fd)
            assert not os.get_inheritable(fd)

        if scenario == "spawn_failure":
            raise OSError(
                "Simulated process start failure."
            )

        return FakeProcess()

    def fake_killpg(pid, sig):
        assert pid == FakeProcess.pid
        assert sig == signal.SIGKILL

        signals.append((pid, sig))

        if scenario == "timeout_missing_process":
            raise ProcessLookupError()

        if scenario == "cleanup_signal_failure":
            raise PermissionError(
                "Simulated signal failure."
            )

    monkeypatch.setattr(
        execution.subprocess,
        "Popen",
        fake_popen,
    )

    monkeypatch.setattr(
        execution.os,
        "killpg",
        fake_killpg,
    )

    def forbidden(*args, **kwargs):
        raise AssertionError(
            "Unprotected fallback attempted."
        )

    monkeypatch.setattr(
        execution,
        "run_installer_process",
        forbidden,
    )

    def run():
        return execution.run_isolated_installer_process(
            preparation,
            phase="dependency_check",
            expected_backend_sha256="a" * 64,
            timeout=60,
        )

    invalid_handoffs = {
        "invalid_command",
        "foreign_backend",
        "duplicate_descriptors",
        "missing_descriptor",
        "standard_descriptor",
        "boolean_descriptor",
        "descriptor_list",
        "wrong_timeout",
        "boolean_timeout",
    }

    cleanup_failures = {
        "cleanup_signal_failure",
        "cleanup_wait_failure",
        "cleanup_invalid_returncode",
        "cleanup_poll_failure",
    }

    if scenario == "success":
        result = run()

        assert type(result) is (
            execution.ProcessExecutionResult
        )
        assert result.returncode == 0

    elif scenario == "keyboard_interrupt":
        with _isolation_pytest.raises(
            KeyboardInterrupt
        ):
            run()

    elif scenario == "wait_failure":
        with _isolation_pytest.raises(
            OSError,
            match="Simulated wait failure",
        ):
            run()

    else:
        if scenario in invalid_handoffs:
            expected = (
                "Invalid protected process handoff"
            )

        elif scenario == "inheritable_descriptor":
            expected = (
                "Unexpected inheritable process descriptor"
            )

        elif scenario in cleanup_failures:
            expected = (
                "Isolated process cleanup failed; "
                "recovery required"
            )

        elif scenario == "spawn_failure":
            expected = (
                "Isolated installer process could not be started"
            )

        elif scenario in (
            "invalid_returncode",
            "boolean_returncode",
        ):
            expected = (
                "Invalid isolated process return code"
            )

        elif scenario == "nonzero":
            expected = (
                "Isolated installer process failed: 7"
            )

        elif scenario == "negative":
            expected = (
                "Isolated installer process failed: -9"
            )

        else:
            expected = (
                "Isolated installer process timed out"
            )

        with _isolation_pytest.raises(
            execution.ProcessExecutionError,
            match=expected,
        ):
            run()

    assert authorizations == [True]
    assert preparations == [True]

    assert len(opened) == 3
    assert closed == list(reversed(opened))

    for fd in opened:
        with _isolation_pytest.raises(OSError):
            os.fstat(fd)

    if (
        scenario in invalid_handoffs
        or scenario == "inheritable_descriptor"
    ):
        assert launches == []
        assert waits == []
        assert signals == []
        assert polls == []

    else:
        assert len(launches) == 1

    if scenario in (
        "success",
        "nonzero",
        "negative",
        "invalid_returncode",
        "boolean_returncode",
    ):
        assert waits == [60]
        assert signals == []
        assert polls == []

    elif scenario == "spawn_failure":
        assert waits == []
        assert signals == []
        assert polls == []

    elif scenario in (
        "timeout",
        "timeout_missing_process",
        "keyboard_interrupt",
        "wait_failure",
        "cleanup_wait_failure",
        "cleanup_invalid_returncode",
    ):
        assert waits == [60, 10]
        assert signals == [
            (FakeProcess.pid, signal.SIGKILL)
        ]
        assert polls == [True]

    elif scenario == "timeout_already_exited":
        assert waits == [60, 10]
        assert signals == []
        assert polls == [True]

    elif scenario == "cleanup_signal_failure":
        assert waits == [60]
        assert signals == [
            (FakeProcess.pid, signal.SIGKILL)
        ]
        assert polls == [True]

    elif scenario == "cleanup_poll_failure":
        assert waits == [60]
        assert signals == []
        assert polls == [True]
