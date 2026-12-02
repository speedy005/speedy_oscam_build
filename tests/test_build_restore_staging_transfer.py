"""Verified staging transfer regression tests."""

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from installer.restore_local_staging import (
    create_isolated_restore_staging,
)

from installer.restore_staging_transfer import (
    transfer_isolated_restore_staging,
    RestoreStagingTransferError,
)


@pytest.fixture
def fixture():
    with TemporaryDirectory(
        prefix="speedy-restore-staging-"
    ) as directory:
        sandbox = Path(directory).resolve()

        for name in (
            "program",
            "runtime",
            "control",
            "source-program",
            "source-runtime",
        ):
            (sandbox / name).mkdir(mode=0o700)

        program = sandbox / "source-program"
        runtime = sandbox / "source-runtime"

        (program / "VERSION").write_text("1.0.0")
        (runtime / "settings.json").write_text("{}")

        staging = create_isolated_restore_staging(
            sandbox
        )

        yield sandbox, staging, program, runtime


def test_verified_transfer(fixture):
    result = transfer_isolated_restore_staging(
        *fixture
    )

    assert result.content_verified
    assert not result.production_authorized
    assert result.transferred_files == 2
    assert result.transferred_bytes == 7
    assert len(result.manifest_sha256) == 64


def test_program_content(fixture):
    transfer_isolated_restore_staging(*fixture)

    staging = fixture[1]

    assert (
        staging.program.incoming / "VERSION"
    ).read_text() == "1.0.0"


def test_runtime_content(fixture):
    transfer_isolated_restore_staging(*fixture)

    staging = fixture[1]

    assert (
        staging.runtime.incoming / "settings.json"
    ).read_text() == "{}"


def test_nested_directories(fixture):
    program = fixture[2]

    nested = program / "app" / "frontend"
    nested.mkdir(parents=True)

    (nested / "index.html").write_text("test")

    transfer_isolated_restore_staging(*fixture)

    destination = (
        fixture[1].program.incoming
        / "app" / "frontend" / "index.html"
    )

    assert destination.read_text() == "test"


def test_empty_directory(fixture):
    (fixture[2] / "empty").mkdir()

    transfer_isolated_restore_staging(*fixture)

    assert (
        fixture[1].program.incoming / "empty"
    ).is_dir()


def test_file_mode_preserved(fixture):
    source = fixture[2] / "VERSION"
    source.chmod(0o750)

    transfer_isolated_restore_staging(*fixture)

    destination = (
        fixture[1].program.incoming / "VERSION"
    )

    assert destination.stat().st_mode & 0o777 == 0o750


def test_directory_mode_preserved(fixture):
    source = fixture[2] / "app"
    source.mkdir(mode=0o750)

    transfer_isolated_restore_staging(*fixture)

    destination = (
        fixture[1].program.incoming / "app"
    )

    assert destination.stat().st_mode & 0o777 == 0o750


def test_symbolic_link_preserved(fixture):
    (fixture[2] / "version-link").symlink_to(
        "VERSION"
    )

    transfer_isolated_restore_staging(*fixture)

    destination = (
        fixture[1].program.incoming / "version-link"
    )

    assert destination.is_symlink()
    assert destination.readlink() == Path("VERSION")


def test_progress_reporting(fixture):
    events = []

    transfer_isolated_restore_staging(
        *fixture,
        progress=lambda *args: events.append(args),
    )

    assert events == [
        ("restore_staging_transfer", 1, 2),
        ("restore_staging_transfer", 2, 2),
    ]


def test_insufficient_space(fixture):
    with pytest.raises(RestoreStagingTransferError):
        transfer_isolated_restore_staging(
            *fixture,
            reserve_bytes=10**30,
        )

    assert not any(
        fixture[1].program.incoming.iterdir()
    )

    assert not any(
        fixture[1].runtime.incoming.iterdir()
    )


@pytest.mark.parametrize("reserve", [-1, True, "1"])
def test_invalid_reserve(fixture, reserve):
    with pytest.raises(RestoreStagingTransferError):
        transfer_isolated_restore_staging(
            *fixture, reserve_bytes=reserve
        )


@pytest.mark.parametrize("scope_name", [
    "program", "runtime",
])
@pytest.mark.parametrize("directory", [
    "incoming", "rollback",
])
def test_existing_evidence_retained(
    fixture, scope_name, directory
):
    scope = getattr(fixture[1], scope_name)

    evidence = getattr(scope, directory) / "keep"

    evidence.write_text("preserve")

    with pytest.raises(RestoreStagingTransferError):
        transfer_isolated_restore_staging(*fixture)

    assert evidence.read_text() == "preserve"


def test_source_change_rejected(fixture):
    def change_source(*args):
        (fixture[2] / "VERSION").write_text(
            "changed"
        )

    with pytest.raises(RestoreStagingTransferError):
        transfer_isolated_restore_staging(
            *fixture, progress=change_source
        )


def test_interrupted_transfer_retained(fixture):
    def interrupt(*args):
        raise RuntimeError("Injected interruption")

    with pytest.raises(RestoreStagingTransferError):
        transfer_isolated_restore_staging(
            *fixture, progress=interrupt
        )

    assert (
        fixture[1].program.incoming / "VERSION"
    ).read_text() == "1.0.0"


def test_target_content_unchanged(fixture):
    sandbox = fixture[0]

    original = sandbox / "program" / "VERSION"
    original.write_text("old version")

    transfer_isolated_restore_staging(*fixture)

    assert original.read_text() == "old version"


def test_repeated_transfer_rejected(fixture):
    transfer_isolated_restore_staging(*fixture)

    with pytest.raises(RestoreStagingTransferError):
        transfer_isolated_restore_staging(*fixture)


def test_excluded_source_rejected(fixture):
    (fixture[2] / ".venv").mkdir()

    with pytest.raises(RestoreStagingTransferError):
        transfer_isolated_restore_staging(*fixture)


def test_overlapping_source_rejected(fixture):
    sandbox, staging, program, runtime = fixture

    with pytest.raises(RestoreStagingTransferError):
        transfer_isolated_restore_staging(
            sandbox, staging, program, program
        )


def test_large_file_transfer(fixture):
    content = b"0123456789" * 300000

    (fixture[2] / "large.bin").write_bytes(content)

    transfer_isolated_restore_staging(*fixture)

    assert (
        fixture[1].program.incoming / "large.bin"
    ).read_bytes() == content
