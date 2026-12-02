"""Installation startup permission regression."""

import pytest

from installer.installation_startup_guard import (
    inspect_startup_permission,
    require_installation_startup,
    InstallationStartupRefused,
)

from installer.installation_integration import (
    _persist_state,
    STATE_NAME,
)

from installer.foundation import (
    installer_control_root,
    REQUIRED_PROGRAM_FILES,
    REQUIRED_ENVIRONMENT_FILES,
)


@pytest.fixture
def environment(tmp_path):
    parent = tmp_path / "Patch Manager"
    runtime = tmp_path / "runtime"
    home = tmp_path / "home"

    for root in (parent, runtime, home):
        root.mkdir(mode=0o700)

    (runtime / "settings").write_text("unchanged")

    return parent, runtime, home


def inspect(environment):
    parent, runtime, home = environment

    return inspect_startup_permission(
        parent,
        runtime_root=runtime,
        home=home,
    )


def assert_blocked(environment):
    parent, runtime, home = environment

    decision = inspect(environment)

    assert not decision.startup_authorized
    assert not decision.production_authorized

    with pytest.raises(InstallationStartupRefused):
        require_installation_startup(
            parent,
            runtime_root=runtime,
            home=home,
        )

    assert (
        runtime / "settings"
    ).read_text() == "unchanged"

    return decision


def populate(environment):
    root = environment[0] / "speedy_oscam_build"

    for relative in (
        REQUIRED_PROGRAM_FILES
        + REQUIRED_ENVIRONMENT_FILES
    ):
        path = root / relative

        path.parent.mkdir(
            parents=True, exist_ok=True
        )

        path.write_text(
            "1.0.0\n"
            if relative == "VERSION"
            else "fixture\n"
        )

    (root / ".venv/bin/python").chmod(0o700)

    return root


def control_root(environment):
    root = installer_control_root(environment[2])
    root.mkdir(parents=True, mode=0o700)
    return root


def test_missing_installation(environment):
    decision = assert_blocked(environment)

    assert decision.status == "not_installed"
    assert not (
        environment[0] / "speedy_oscam_build"
    ).exists()

    assert not installer_control_root(
        environment[2]
    ).exists()


def test_complete_files_without_receipt(environment):
    populate(environment)

    decision = assert_blocked(environment)

    assert decision.status == "verification_required"
    assert decision.reason == "production_receipt_required"


def test_incomplete_installation(environment):
    root = populate(environment)

    (root / "requirements.txt").unlink()

    decision = assert_blocked(environment)

    assert decision.status == "repair_required"


def test_unsafe_installation(environment):
    root = populate(environment)

    version = root / "VERSION"
    version.unlink()
    version.symlink_to(environment[1] / "settings")

    decision = assert_blocked(environment)

    assert decision.status == "blocked"


@pytest.mark.parametrize(
    "state,reason",
    [
        ("preparing", "installation_interrupted"),
        ("files_deployed", "installation_interrupted"),
        ("environment_verified", "installation_interrupted"),
        ("failed", "installation_failed"),
        ("simulation_complete", "simulation_not_authorized"),
    ],
)
def test_persisted_states(environment, state, reason):
    populate(environment)

    control = control_root(environment)

    _persist_state(control, "1.0.0", state)

    path = control / STATE_NAME
    original = path.read_bytes()

    decision = assert_blocked(environment)

    assert decision.reason == reason
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "content",
    [
        b"invalid",
        b"{}",
        b'{"startup_authorized":true}',
        b'{"state":"complete"}',
    ],
)
def test_invalid_status(environment, content):
    populate(environment)

    control = control_root(environment)

    path = control / STATE_NAME
    path.write_bytes(content)
    path.chmod(0o600)

    decision = assert_blocked(environment)

    assert decision.reason == "invalid_installation_state"
    assert path.read_bytes() == content


def test_unsafe_status_permissions(environment):
    populate(environment)

    control = control_root(environment)

    _persist_state(
        control, "1.0.0", "simulation_complete"
    )

    (control / STATE_NAME).chmod(0o644)

    decision = assert_blocked(environment)

    assert decision.reason == "invalid_installation_state"


def test_status_symlink(environment):
    populate(environment)

    control = control_root(environment)

    (control / STATE_NAME).symlink_to(
        environment[1] / "settings"
    )

    decision = assert_blocked(environment)

    assert decision.reason == "invalid_installation_state"


def test_unsafe_control_directory(environment):
    populate(environment)

    control = control_root(environment)
    control.chmod(0o755)

    decision = assert_blocked(environment)

    assert decision.reason == "invalid_installation_state"


def test_repeated_inspection(environment):
    populate(environment)

    first = assert_blocked(environment)
    second = assert_blocked(environment)

    assert first == second


@pytest.fixture
def receipt_guard_fixture(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from installer import installation_startup_guard as guard

    from installer.installation_receipt import (
        InstallationReceipt,
    )

    control = tmp_path / "receipt-control"
    control.mkdir(mode=0o700)

    program = tmp_path / "speedy_oscam_build"
    program.mkdir()

    runtime = tmp_path / "receipt-runtime"
    runtime.mkdir(mode=0o700)

    plan = SimpleNamespace(
        control_root=control,
        layout=SimpleNamespace(
            program_root=program,
            runtime_root=runtime,
        ),
        version="1.0.0",
        status="verification_required",
    )

    receipt = InstallationReceipt(
        version=plan.version,
        program_root=str(program),
        release_manifest_sha256="a" * 64,
        dependency_lock_sha256="b" * 64,
        verified_files=20,
        verified_bytes=4096,
    )

    monkeypatch.setattr(
        guard,
        "plan_installation",
        lambda *args, **kwargs: plan,
    )

    return SimpleNamespace(
        guard=guard,
        plan=plan,
        control=control,
        receipt=receipt,
        root=tmp_path,
    )


def _receipt_guard_decision(fixture):
    decision = fixture.guard.inspect_startup_permission(
        fixture.root
    )

    assert decision.startup_authorized is False
    assert decision.production_authorized is False

    return decision


def test_receipt_guard_missing(receipt_guard_fixture):
    fixture = receipt_guard_fixture

    decision = _receipt_guard_decision(fixture)

    assert decision.status == "verification_required"
    assert decision.reason == "production_receipt_required"


def test_receipt_guard_valid_evidence(
    receipt_guard_fixture,
):
    from installer.installation_receipt import (
        publish_installation_receipt,
    )

    fixture = receipt_guard_fixture

    publish_installation_receipt(
        fixture.control,
        fixture.receipt,
    )

    decision = _receipt_guard_decision(fixture)

    assert decision.status == "verification_required"
    assert decision.reason == (
        "receipt_not_production_authorized"
    )

    with pytest.raises(
        fixture.guard.InstallationStartupRefused,
        match="receipt_not_production_authorized",
    ):
        fixture.guard.require_installation_startup(
            fixture.root
        )


@pytest.mark.parametrize(
    "damage",
    [
        "malformed",
        "checksum",
        "symlink",
        "permissions",
    ],
)
def test_receipt_guard_invalid_evidence(
    receipt_guard_fixture, damage
):
    from installer.installation_receipt import (
        RECEIPT_NAME,
        publish_installation_receipt,
    )

    fixture = receipt_guard_fixture
    path = fixture.control / RECEIPT_NAME

    if damage == "malformed":
        path.write_bytes(b"invalid")
        path.chmod(0o600)

    elif damage == "symlink":
        path.symlink_to(
            fixture.root / "missing.json"
        )

    else:
        publish_installation_receipt(
            fixture.control,
            fixture.receipt,
        )

        if damage == "checksum":
            path.write_bytes(
                path.read_bytes().replace(
                    b"1.0.0", b"2.0.0"
                )
            )

        elif damage == "permissions":
            path.chmod(0o644)

    decision = _receipt_guard_decision(fixture)

    assert decision.status == "blocked"
    assert decision.reason == (
        "invalid_installation_receipt"
    )


@pytest.mark.parametrize(
    "damage,reason",
    [
        (
            "version",
            "receipt_version_mismatch",
        ),
        (
            "program_root",
            "receipt_program_root_mismatch",
        ),
    ],
)
def test_receipt_guard_mismatched_evidence(
    receipt_guard_fixture, damage, reason
):
    from dataclasses import replace

    from installer.installation_receipt import (
        publish_installation_receipt,
    )

    fixture = receipt_guard_fixture

    if damage == "version":
        receipt = replace(
            fixture.receipt,
            version="2.0.0",
        )

    else:
        receipt = replace(
            fixture.receipt,
            program_root=str(
                fixture.root
                / "other"
                / "speedy_oscam_build"
            ),
        )

    publish_installation_receipt(
        fixture.control,
        receipt,
    )

    decision = _receipt_guard_decision(fixture)

    assert decision.status == "repair_required"
    assert decision.reason == reason


@pytest.mark.parametrize(
    "state,reason",
    [
        ("failed", "installation_failed"),
        ("preparing", "installation_interrupted"),
        ("files_deployed", "installation_interrupted"),
        ("environment_verified", "installation_interrupted"),
        ("simulation_complete", "simulation_not_authorized"),
    ],
)
def test_receipt_guard_state_priority(
    receipt_guard_fixture,
    monkeypatch,
    state,
    reason,
):
    from installer.installation_receipt import (
        publish_installation_receipt,
    )

    fixture = receipt_guard_fixture

    publish_installation_receipt(
        fixture.control,
        fixture.receipt,
    )

    monkeypatch.setattr(
        fixture.guard,
        "read_installation_state",
        lambda control: {"state": state},
    )

    decision = _receipt_guard_decision(fixture)

    assert decision.reason == reason


@pytest.mark.parametrize(
    "status,reason",
    [
        ("not_installed", "installation_required"),
        ("unsafe", "unsafe_installation"),
        ("incomplete", "installation_incomplete"),
    ],
)
def test_receipt_guard_layout_priority(
    receipt_guard_fixture, status, reason
):
    from installer.installation_receipt import (
        publish_installation_receipt,
    )

    fixture = receipt_guard_fixture

    publish_installation_receipt(
        fixture.control,
        fixture.receipt,
    )

    fixture.plan.status = status

    decision = _receipt_guard_decision(fixture)

    assert decision.reason == reason


def test_receipt_guard_read_only(
    receipt_guard_fixture,
):
    from installer.installation_receipt import (
        RECEIPT_NAME,
        publish_installation_receipt,
    )

    fixture = receipt_guard_fixture

    publish_installation_receipt(
        fixture.control,
        fixture.receipt,
    )

    path = fixture.control / RECEIPT_NAME

    original = path.read_bytes()
    before = path.stat()

    for _ in range(3):
        _receipt_guard_decision(fixture)

    after = path.stat()

    assert path.read_bytes() == original
    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns
    assert before.st_ctime_ns == after.st_ctime_ns
