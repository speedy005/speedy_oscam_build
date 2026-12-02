"""Tests for safe managed source checkout paths."""

import pytest

from app.api.schemas.source import SourceInfo, SourceType
from app.services.source_manager.checkout import (
    SourceCheckoutError,
    managed_checkout_path,
)


def make_source(source_id, source_type=SourceType.GIT):
    return SourceInfo(
        id=source_id,
        name=source_id,
        source_type=source_type,
        url="https://example.org/oscam.git",
    )


def test_git_checkout_path(tmp_path):
    source = make_source("oscam-main")

    result = managed_checkout_path(source, source_dir=tmp_path)

    assert result == tmp_path / "oscam-main"
    assert not result.exists()


def test_svn_checkout_path(tmp_path):
    source = make_source("oscam-svn", SourceType.SVN)

    result = managed_checkout_path(source, source_dir=tmp_path)

    assert result == tmp_path / "oscam-svn"


@pytest.mark.parametrize(
    "source_id",
    [
        "",
        ".",
        "..",
        "../outside",
        "folder/name",
        "folder\\name",
        "/tmp/outside",
        "name\nother",
        "a" * 81,
    ],
)
def test_invalid_source_ids_are_rejected(tmp_path, source_id):
    source = make_source(source_id)

    with pytest.raises(SourceCheckoutError):
        managed_checkout_path(source, source_dir=tmp_path)


def test_local_sources_are_not_managed(tmp_path):
    source = make_source("local-oscam", SourceType.LOCAL)

    with pytest.raises(SourceCheckoutError, match="Local sources"):
        managed_checkout_path(source, source_dir=tmp_path)


def test_checkout_path_does_not_create_directories(tmp_path):
    root = tmp_path / "managed"
    source = make_source("oscam")

    result = managed_checkout_path(source, source_dir=root)

    assert result == root / "oscam"
    assert not root.exists()


def test_symlink_escape_is_rejected(tmp_path):
    root = tmp_path / "managed"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "oscam").symlink_to(outside, target_is_directory=True)

    source = make_source("oscam")

    with pytest.raises(SourceCheckoutError):
        managed_checkout_path(source, source_dir=root)


from app.services.source_manager.checkout import validate_git_revision


@pytest.mark.parametrize(
    "revision",
    [
        None,
        "master",
        "main",
        "develop",
        "release/1.2",
        "v1.2.3",
    ],
)
def test_valid_git_revisions(revision):
    assert validate_git_revision(revision) == revision


@pytest.mark.parametrize(
    "revision",
    [
        "",
        "-dangerous",
        "/invalid",
        "invalid/",
        "refs/heads/main",
        "../outside",
        "feature..broken",
        "feature name",
        "name\nother",
        "a" * 201,
    ],
)
def test_invalid_git_revisions(revision):
    with pytest.raises(SourceCheckoutError):
        validate_git_revision(revision)


def test_resolve_git_revision_with_local_repository(tmp_path):
    import shutil
    import subprocess

    from app.services.source_manager.checkout import resolve_git_revision

    if not shutil.which("git"):
        pytest.skip("Git is not installed")

    repository = tmp_path / "repository"
    repository.mkdir()

    def git(*arguments):
        return subprocess.run(
            ["git", *arguments],
            cwd=repository,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    git("init", "-b", "main")
    git("config", "user.name", "Checkout Test")
    git("config", "user.email", "checkout@example.invalid")

    (repository / "Makefile").write_text("all:\n\t@true\n")
    git("add", "Makefile")
    git("commit", "-m", "Initial test commit")

    git("branch", "release")
    git("tag", "v1.0")
    git("branch", "duplicate")
    git("tag", "duplicate")

    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("update-ref", "refs/remotes/origin/release", "HEAD")
    git("update-ref", "refs/remotes/origin/duplicate", "HEAD")

    assert resolve_git_revision(repository, "main") == (
        "branch", "refs/remotes/origin/main"
    )
    assert resolve_git_revision(repository, "release") == (
        "branch", "refs/remotes/origin/release"
    )
    assert resolve_git_revision(repository, "v1.0") == (
        "tag", "refs/tags/v1.0"
    )

    with pytest.raises(SourceCheckoutError, match="Ambiguous"):
        resolve_git_revision(repository, "duplicate")

    with pytest.raises(SourceCheckoutError, match="not found"):
        resolve_git_revision(repository, "missing")


def test_checkout_git_branch_and_tag(tmp_path, monkeypatch):
    import shutil
    import subprocess

    from app.services.source_manager.checkout import checkout_git

    if not shutil.which("git"):
        pytest.skip("Git is not installed")

    repository = tmp_path / "upstream"
    repository.mkdir()

    def git(*arguments):
        return subprocess.run(
            ["git", *arguments],
            cwd=repository,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    git("init", "-b", "main")
    git("config", "user.name", "Checkout Test")
    git("config", "user.email", "checkout@example.invalid")

    (repository / "Makefile").write_text("all:\n\t@true\n")
    git("add", "Makefile")
    git("commit", "-m", "Initial commit")
    git("tag", "v1.0")

    git("switch", "-c", "develop")
    (repository / "VERSION").write_text("develop\n")
    git("add", "VERSION")
    git("commit", "-m", "Develop commit")
    git("switch", "main")

    # Local test repositories only; no network access.
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")

    # Only this offline test may use its temporary local repository.
    monkeypatch.setattr(
        "app.services.source_manager.checkout.validate_git_url",
        lambda url: url,
    )

    source_dir = tmp_path / "managed"

    branch_source = SourceInfo(
        id="oscam-branch",
        name="oscam-branch",
        source_type=SourceType.GIT,
        url=repository.as_uri(),
        revision="develop",
    )

    branch_path = checkout_git(branch_source, source_dir=source_dir)

    branch_name = subprocess.check_output(
        ["git", "-C", str(branch_path), "branch", "--show-current"],
        text=True,
    ).strip()

    assert branch_name == "develop"
    assert (branch_path / "VERSION").read_text() == "develop\n"

    tag_source = SourceInfo(
        id="oscam-tag",
        name="oscam-tag",
        source_type=SourceType.GIT,
        url=repository.as_uri(),
        revision="v1.0",
    )

    tag_path = checkout_git(tag_source, source_dir=source_dir)

    tag_branch = subprocess.check_output(
        ["git", "-C", str(tag_path), "branch", "--show-current"],
        text=True,
    ).strip()

    assert tag_branch == ""
    assert not (tag_path / "VERSION").exists()


def test_failed_revision_does_not_leave_checkout(tmp_path, monkeypatch):
    import shutil
    import subprocess

    from app.services.source_manager.checkout import checkout_git

    if not shutil.which("git"):
        pytest.skip("Git is not installed")

    repository = tmp_path / "upstream"
    repository.mkdir()

    def git(*arguments):
        subprocess.run(
            ["git", *arguments],
            cwd=repository,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
        )

    git("init", "-b", "main")
    git("config", "user.name", "Checkout Test")
    git("config", "user.email", "checkout@example.invalid")

    (repository / "Makefile").write_text("all:\n\t@true\n")
    git("add", "Makefile")
    git("commit", "-m", "Initial commit")

    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")

    # Only this offline test may use its temporary local repository.
    monkeypatch.setattr(
        "app.services.source_manager.checkout.validate_git_url",
        lambda url: url,
    )

    source_dir = tmp_path / "managed"
    source = SourceInfo(
        id="oscam-missing-revision",
        name="oscam-missing-revision",
        source_type=SourceType.GIT,
        url=repository.as_uri(),
        revision="does-not-exist",
    )

    with pytest.raises(SourceCheckoutError, match="not found"):
        checkout_git(source, source_dir=source_dir)

    assert not (source_dir / source.id).exists()


def test_publish_checkout_exclusive_success(tmp_path):
    import sys

    from app.services.source_manager.checkout import publish_checkout_exclusive

    if sys.platform != "linux":
        pytest.skip("Atomic rename requires Linux")

    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "Makefile").write_text("test\n")

    destination = tmp_path / "destination"

    publish_checkout_exclusive(staging, destination)

    assert destination.is_dir()
    assert (destination / "Makefile").read_text() == "test\n"
    assert not staging.exists()


def test_publish_checkout_exclusive_preserves_existing_destination(tmp_path):
    import sys

    from app.services.source_manager.checkout import publish_checkout_exclusive

    if sys.platform != "linux":
        pytest.skip("Atomic rename requires Linux")

    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "new.txt").write_text("new\n")

    destination = tmp_path / "destination"
    destination.mkdir()
    (destination / "existing.txt").write_text("original\n")

    with pytest.raises(SourceCheckoutError, match="Could not publish"):
        publish_checkout_exclusive(staging, destination)

    assert (destination / "existing.txt").read_text() == "original\n"
    assert not (destination / "new.txt").exists()
    assert (staging / "new.txt").read_text() == "new\n"


from app.services.source_manager.checkout import validate_git_url


@pytest.mark.parametrize(
    "url",
    [
        "https://git.example.org/oscam.git",
        "http://git.example.org/oscam.git",
        "ssh://git.example.org/oscam.git",
        "ssh://git.example.org:2222/oscam.git",
        "git://git.example.org/oscam.git",
        "https://git.streamboard.tv/common/oscam.git",
    ],
)
def test_valid_git_urls(url):
    assert validate_git_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "",
        "file:///tmp/oscam.git",
        "/tmp/oscam.git",
        "../oscam.git",
        "git@example.org:oscam.git",
        "ftp://example.org/oscam.git",
        "ext::command",
        "https://user:password@example.org/oscam.git",
        "https://example.org/oscam.git#fragment",
        "https://example.org:invalid/oscam.git",
        "https://example.org",
        "https://example.org/oscam.git\nmalicious",
        "https://example.org/" + "a" * 2050,
    ],
)
def test_invalid_git_urls(url):
    with pytest.raises(SourceCheckoutError):
        validate_git_url(url)


def test_checkout_git_rejects_local_url_before_filesystem_changes(
    tmp_path, monkeypatch
):
    from app.services.source_manager.checkout import checkout_git

    source_dir = tmp_path / "managed"
    source = SourceInfo(
        id="oscam-local-url",
        name="oscam-local-url",
        source_type=SourceType.GIT,
        url="file:///tmp/oscam.git",
    )

    def unexpected_git_call(*args, **kwargs):
        pytest.fail("Git must not be started for an invalid repository URL.")

    monkeypatch.setattr(
        "subprocess.run",
        unexpected_git_call,
    )

    with pytest.raises(
        SourceCheckoutError,
        match="Unsupported Git repository URL scheme",
    ):
        checkout_git(source, source_dir=source_dir)

    assert not source_dir.exists()


def test_checkout_git_preserves_existing_destination(tmp_path, monkeypatch):
    from app.services.source_manager.checkout import checkout_git

    source_dir = tmp_path / "managed"
    destination = source_dir / "oscam-existing"
    destination.mkdir(parents=True)

    original_file = destination / "important.txt"
    original_file.write_text("Do not modify\n")

    source = SourceInfo(
        id="oscam-existing",
        name="oscam-existing",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        revision="main",
    )

    def unexpected_git_call(*args, **kwargs):
        pytest.fail("Git must not run when the checkout already exists.")

    monkeypatch.setattr("subprocess.run", unexpected_git_call)

    with pytest.raises(SourceCheckoutError, match="already exists"):
        checkout_git(source, source_dir=source_dir)

    assert original_file.read_text() == "Do not modify\n"
    assert sorted(path.name for path in source_dir.iterdir()) == [
        "oscam-existing"
    ]


def test_checkout_git_preserves_destination_created_during_clone(
    tmp_path, monkeypatch
):
    import shutil
    import subprocess

    from app.services.source_manager.checkout import checkout_git

    if not shutil.which("git"):
        pytest.skip("Git is not installed")

    repository = tmp_path / "upstream"
    repository.mkdir()

    def git(*arguments):
        subprocess.run(
            ["git", *arguments],
            cwd=repository,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
        )

    git("init", "-b", "main")
    git("config", "user.name", "Checkout Test")
    git("config", "user.email", "checkout@example.invalid")
    (repository / "Makefile").write_text("all:\n\t@true\n")
    git("add", "Makefile")
    git("commit", "-m", "Initial commit")

    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setattr(
        "app.services.source_manager.checkout.validate_git_url",
        lambda url: url,
    )

    import app.services.source_manager.checkout as checkout_module

    original_publish = checkout_module.publish_checkout_exclusive

    def create_conflicting_destination(staging, destination):
        destination.mkdir()
        (destination / "important.txt").write_text("Keep me\n")
        return original_publish(staging, destination)

    monkeypatch.setattr(
        checkout_module,
        "publish_checkout_exclusive",
        create_conflicting_destination,
    )

    source_dir = tmp_path / "managed"
    source = SourceInfo(
        id="oscam-race",
        name="oscam-race",
        source_type=SourceType.GIT,
        url=repository.as_uri(),
    )

    with pytest.raises(SourceCheckoutError, match="Could not publish"):
        checkout_git(source, source_dir=source_dir)

    destination = source_dir / source.id

    assert (destination / "important.txt").read_text() == "Keep me\n"
    assert not (destination / ".git").exists()
    assert sorted(path.name for path in source_dir.iterdir()) == [
        "oscam-race"
    ]


def test_failed_git_clone_cleans_up_staging(tmp_path, monkeypatch):
    import subprocess

    from app.services.source_manager.checkout import checkout_git

    source_dir = tmp_path / "managed"
    source = SourceInfo(
        id="oscam-clone-failure",
        name="oscam-clone-failure",
        source_type=SourceType.GIT,
        url="https://example.invalid/oscam.git",
    )

    def failed_clone(command, **kwargs):
        assert command[0] == "git"
        assert "clone" in command
        return subprocess.CompletedProcess(
            command,
            returncode=128,
            stdout="",
            stderr="fatal: simulated clone failure",
        )

    monkeypatch.setattr("subprocess.run", failed_clone)

    with pytest.raises(
        SourceCheckoutError,
        match="simulated clone failure",
    ):
        checkout_git(source, source_dir=source_dir)

    assert source_dir.is_dir()
    assert list(source_dir.iterdir()) == []


from app.services.source_manager.checkout import validate_svn_url


@pytest.mark.parametrize(
    "url",
    [
        "https://svn.example.org/oscam/trunk",
        "http://svn.example.org/oscam/trunk",
        "svn://svn.example.org/oscam/trunk",
        "https://svn.example.org:8443/oscam/branches/develop",
        "https://svn.example.org/oscam/tags/v1.0",
    ],
)
def test_valid_svn_urls(url):
    assert validate_svn_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "",
        "file:///tmp/oscam",
        "/tmp/oscam",
        "../oscam",
        "ftp://example.org/oscam",
        "svn+ssh://example.org/oscam",
        "https://user:password@example.org/oscam",
        "https://example.org/oscam#fragment",
        "https://example.org:invalid/oscam",
        "https://example.org",
        "https://example.org/oscam\nmalicious",
        "https://example.org/" + "a" * 2050,
    ],
)
def test_invalid_svn_urls(url):
    with pytest.raises(SourceCheckoutError):
        validate_svn_url(url)


def test_checkout_svn_with_numeric_revision(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path

    from app.services.source_manager.checkout import checkout_svn

    source_dir = tmp_path / "managed"
    source = SourceInfo(
        id="oscam-svn",
        name="oscam-svn",
        source_type=SourceType.SVN,
        url="https://svn.example.org/oscam/trunk",
        revision="1234",
    )

    commands = []

    def simulated_svn(command, **kwargs):
        commands.append(command)

        assert command[:4] == [
            "svn",
            "--non-interactive",
            "--no-auth-cache",
            "checkout",
        ]
        assert command[4:6] == ["--revision", "1234"]
        assert command[6] == source.url
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["timeout"] == 300

        staging = Path(command[7])
        staging.mkdir(exist_ok=True)
        (staging / "Makefile").write_text("all:\n\t@true\n")

        return subprocess.CompletedProcess(
            command,
            returncode=0,
            stdout="Checked out revision 1234.",
            stderr="",
        )

    import shutil

    monkeypatch.setattr(
        shutil,
        "which",
        lambda executable: "/usr/bin/svn" if executable == "svn" else None,
    )
    monkeypatch.setattr("subprocess.run", simulated_svn)

    destination = checkout_svn(source, source_dir=source_dir)

    assert destination == source_dir / source.id
    assert (destination / "Makefile").read_text() == "all:\n\t@true\n"
    assert len(commands) == 1
    assert sorted(path.name for path in source_dir.iterdir()) == [
        "oscam-svn"
    ]


@pytest.mark.parametrize(
    "revision",
    ["main", "tags/v1", "-1", "1:2", "", "１２３", "1234567890123"],
)
def test_checkout_svn_rejects_invalid_revision(tmp_path, revision):
    from app.services.source_manager.checkout import checkout_svn

    source = SourceInfo(
        id="svn-invalid-revision",
        name="svn-invalid-revision",
        source_type=SourceType.SVN,
        url="https://svn.example.org/oscam/trunk",
        revision=revision,
    )

    with pytest.raises(SourceCheckoutError, match="numeric revision"):
        checkout_svn(source, source_dir=tmp_path / "managed")

    assert not (tmp_path / "managed").exists()


def test_failed_svn_checkout_cleans_up_staging(tmp_path, monkeypatch):
    import shutil
    import subprocess
    from pathlib import Path

    from app.services.source_manager.checkout import checkout_svn

    source_dir = tmp_path / "managed"
    source = SourceInfo(
        id="svn-clone-failure",
        name="svn-clone-failure",
        source_type=SourceType.SVN,
        url="https://svn.example.org/oscam/trunk",
    )

    def failed_checkout(command, **kwargs):
        staging = Path(command[-1])
        (staging / "partial.txt").write_text("incomplete")

        return subprocess.CompletedProcess(
            command,
            returncode=1,
            stdout="",
            stderr="svn: simulated checkout failure",
        )

    monkeypatch.setattr(shutil, "which", lambda executable: "/usr/bin/svn")
    monkeypatch.setattr(subprocess, "run", failed_checkout)

    with pytest.raises(SourceCheckoutError, match="simulated checkout failure"):
        checkout_svn(source, source_dir=source_dir)

    assert source_dir.is_dir()
    assert list(source_dir.iterdir()) == []


def test_checkout_svn_preserves_existing_destination(tmp_path, monkeypatch):
    import subprocess

    from app.services.source_manager.checkout import checkout_svn

    source_dir = tmp_path / "managed"
    destination = source_dir / "svn-existing"
    destination.mkdir(parents=True)
    (destination / "important.txt").write_text("keep me")

    source = SourceInfo(
        id="svn-existing",
        name="svn-existing",
        source_type=SourceType.SVN,
        url="https://svn.example.org/oscam/trunk",
    )

    def unexpected_run(*args, **kwargs):
        raise AssertionError("SVN must not run for an existing checkout")

    monkeypatch.setattr(subprocess, "run", unexpected_run)

    with pytest.raises(SourceCheckoutError, match="already exists"):
        checkout_svn(source, source_dir=source_dir)

    assert (destination / "important.txt").read_text() == "keep me"
    assert sorted(path.name for path in source_dir.iterdir()) == ["svn-existing"]


def test_checkout_svn_preserves_destination_created_during_checkout(
    tmp_path, monkeypatch
):
    import shutil
    import subprocess
    from pathlib import Path

    from app.services.source_manager.checkout import checkout_svn

    source_dir = tmp_path / "managed"
    source = SourceInfo(
        id="svn-race",
        name="svn-race",
        source_type=SourceType.SVN,
        url="https://svn.example.org/oscam/trunk",
    )

    def simulated_checkout(command, **kwargs):
        staging = Path(command[-1])
        (staging / "Makefile").write_text("temporary checkout")

        destination = source_dir / source.id
        destination.mkdir()
        (destination / "important.txt").write_text("keep me")

        return subprocess.CompletedProcess(
            command,
            returncode=0,
            stdout="Checked out revision 1234.",
            stderr="",
        )

    monkeypatch.setattr(
        shutil, "which",
        lambda executable: "/usr/bin/svn" if executable == "svn" else None,
    )
    monkeypatch.setattr(subprocess, "run", simulated_checkout)

    with pytest.raises(SourceCheckoutError, match="publish"):
        checkout_svn(source, source_dir=source_dir)

    destination = source_dir / source.id
    assert (destination / "important.txt").read_text() == "keep me"
    assert not (destination / "Makefile").exists()
    assert sorted(path.name for path in source_dir.iterdir()) == ["svn-race"]


def test_checkout_git_explicit_default_branch(tmp_path, monkeypatch):
    import os
    import subprocess

    from app.services.source_manager.checkout import checkout_git

    def git(*args, cwd=None):
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        )

    repository = tmp_path / "repository"
    repository.mkdir()

    git("init", "-b", "main", str(repository))
    git("config", "user.email", "test@example.invalid", cwd=repository)
    git("config", "user.name", "Test User", cwd=repository)

    (repository / "Makefile").write_text("all:\n\t@true\n")
    git("add", "Makefile", cwd=repository)
    git("commit", "-m", "Initial test commit", cwd=repository)

    source = SourceInfo(
        id="oscam-default-branch",
        name="oscam-default-branch",
        source_type=SourceType.GIT,
        url=repository.as_uri(),
        revision="main",
    )

    monkeypatch.setattr(
        "app.services.source_manager.checkout.validate_git_url",
        lambda url: url,
    )
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")

    destination = checkout_git(
        source,
        source_dir=tmp_path / "managed",
    )

    result = git("branch", "--show-current", cwd=destination)

    assert result.stdout.strip() == "main"
    assert (destination / "Makefile").exists()
