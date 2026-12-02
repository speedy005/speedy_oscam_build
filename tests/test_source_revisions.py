"""Offline tests for managed Git revision discovery."""

import shutil
import subprocess

import pytest

from app.api.schemas.source import SourceInfo, SourceType
from app.services.source_manager.checkout import SourceCheckoutError
from app.services.source_manager.revisions import list_git_revisions


def git(*args, cwd):
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )


@pytest.mark.skipif(shutil.which("git") is None, reason="Git fehlt")
def test_list_git_revisions_reads_branches_and_tags(tmp_path):
    source_dir = tmp_path / "sources"
    checkout = source_dir / "oscam-test"
    checkout.mkdir(parents=True)

    git("init", "-b", "main", cwd=checkout)
    git("config", "user.name", "Test", cwd=checkout)
    git("config", "user.email", "test@example.invalid", cwd=checkout)

    (checkout / "README").write_text("test\n", encoding="utf-8")
    git("add", "README", cwd=checkout)
    git("commit", "-m", "Initial", cwd=checkout)
    git("branch", "development", cwd=checkout)
    git("tag", "v1.0", cwd=checkout)

    source = SourceInfo(
        id="oscam-test",
        name="oscam-test",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path=str(checkout),
        status="ready",
    )

    result = list_git_revisions(source, source_dir=source_dir)

    assert result == {
        "branches": ["development", "main"],
        "remote_branches": [],
        "tags": ["v1.0"],
    }

    assert git("branch", "--show-current", cwd=checkout).stdout.strip() == "main"


def test_list_git_revisions_requires_checkout(tmp_path):
    source = SourceInfo(
        id="oscam-missing",
        name="oscam-missing",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
    )

    with pytest.raises(SourceCheckoutError, match="noch kein Checkout"):
        list_git_revisions(source, source_dir=tmp_path)


def test_list_git_revisions_rejects_unregistered_path(tmp_path):
    source = SourceInfo(
        id="oscam-test",
        name="oscam-test",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path=str(tmp_path / "anderer-ordner"),
        status="ready",
    )

    with pytest.raises(SourceCheckoutError, match="ungültig"):
        list_git_revisions(source, source_dir=tmp_path)


@pytest.mark.skipif(shutil.which("git") is None, reason="Git fehlt")
def test_list_git_revisions_includes_remote_tracking_branches(tmp_path):
    source_dir = tmp_path / "sources"
    checkout = source_dir / "oscam-remote"
    checkout.mkdir(parents=True)

    git("init", "-b", "main", cwd=checkout)
    git("config", "user.name", "Test", cwd=checkout)
    git("config", "user.email", "test@example.invalid", cwd=checkout)

    (checkout / "README").write_text("test\n", encoding="utf-8")
    git("add", "README", cwd=checkout)
    git("commit", "-m", "Initial", cwd=checkout)

    # Remote-Tracking-Ref lokal erzeugen, ohne Netzwerkzugriff.
    git(
        "update-ref",
        "refs/remotes/origin/development",
        "HEAD",
        cwd=checkout,
    )
    git(
        "symbolic-ref",
        "refs/remotes/origin/HEAD",
        "refs/remotes/origin/main",
        cwd=checkout,
    )

    source = SourceInfo(
        id="oscam-remote",
        name="oscam-remote",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path=str(checkout),
        status="ready",
    )

    result = list_git_revisions(source, source_dir=source_dir)

    assert result["branches"] == ["main"]
    assert result["remote_branches"] == ["origin/development"]
    assert result["tags"] == []

    # Die Revisionsabfrage darf den Checkout nicht verändern.
    assert git("branch", "--show-current", cwd=checkout).stdout.strip() == "main"


@pytest.mark.parametrize(
    ("revision", "expected"),
    [
        ("main", ("branch", "main")),
        ("branch:main", ("branch", "main")),
        ("remote:origin/development", ("remote", "origin/development")),
        ("tag:v1.0", ("tag", "v1.0")),
        ("v1.0", ("tag", "v1.0")),
    ],
)
def test_validate_git_revision_selection_valid(revision, expected):
    from app.services.source_manager.revisions import (
        validate_git_revision_selection,
    )

    available = {
        "branches": ["main"],
        "remote_branches": ["origin/development"],
        "tags": ["v1.0"],
    }

    assert validate_git_revision_selection(revision, available) == expected


def test_validate_git_revision_selection_rejects_ambiguous_name():
    from app.services.source_manager.revisions import (
        validate_git_revision_selection,
    )

    available = {
        "branches": ["release"],
        "remote_branches": [],
        "tags": ["release"],
    }

    with pytest.raises(SourceCheckoutError, match="mehrdeutig"):
        validate_git_revision_selection("release", available)

    assert validate_git_revision_selection(
        "branch:release", available
    ) == ("branch", "release")

    assert validate_git_revision_selection(
        "tag:release", available
    ) == ("tag", "release")


@pytest.mark.parametrize(
    "revision",
    [
        "missing",
        "branch:missing",
        "remote:origin/missing",
        "tag:missing",
    ],
)
def test_validate_git_revision_selection_rejects_unknown(revision):
    from app.services.source_manager.revisions import (
        validate_git_revision_selection,
    )

    available = {
        "branches": ["main"],
        "remote_branches": ["origin/development"],
        "tags": ["v1.0"],
    }

    with pytest.raises(SourceCheckoutError, match="nicht gefunden"):
        validate_git_revision_selection(revision, available)


@pytest.mark.parametrize(
    "revision",
    [
        "",
        "branch:",
        "remote:",
        "tag:",
        "branch:bad name",
        "remote:origin/bad name",
        "tag:bad name",
        "branch:feature..broken",
        "tag:release.lock",
        "branch:-invalid",
        "tag:refs/tags/v1.0",
        "branch:main~1",
        "remote:origin/main^",
        "tag:v1.0:extra",
    ],
)
def test_validate_git_revision_selection_rejects_invalid_names(revision):
    from app.services.source_manager.revisions import (
        validate_git_revision_selection,
    )

    available = {
        "branches": ["main"],
        "remote_branches": ["origin/development"],
        "tags": ["v1.0"],
    }

    with pytest.raises(SourceCheckoutError):
        validate_git_revision_selection(revision, available)


@pytest.mark.skipif(shutil.which("git") is None, reason="Git fehlt")
def test_ensure_clean_git_worktree(tmp_path):
    from app.services.source_manager.revisions import (
        ensure_clean_git_worktree,
    )

    checkout = tmp_path / "managed-checkout"
    checkout.mkdir()

    git("init", "-b", "main", cwd=checkout)
    git("config", "user.name", "Test", cwd=checkout)
    git("config", "user.email", "test@example.invalid", cwd=checkout)

    tracked = checkout / "README"
    tracked.write_text("original\n", encoding="utf-8")

    git("add", "README", cwd=checkout)
    git("commit", "-m", "Initial", cwd=checkout)

    # 1. Sauberes Arbeitsverzeichnis
    ensure_clean_git_worktree(checkout)

    # 2. Geänderte, versionierte Datei
    tracked.write_text("modified\n", encoding="utf-8")

    with pytest.raises(SourceCheckoutError, match="lokale Änderungen"):
        ensure_clean_git_worktree(checkout)

    # Ursprünglichen Inhalt wiederherstellen
    tracked.write_text("original\n", encoding="utf-8")
    ensure_clean_git_worktree(checkout)

    # 3. Neue, unversionierte Datei
    untracked = checkout / "new-file.txt"
    untracked.write_text("new\n", encoding="utf-8")

    with pytest.raises(SourceCheckoutError, match="lokale Änderungen"):
        ensure_clean_git_worktree(checkout)

    # Auch nach Entfernen der Testdatei muss die Prüfung funktionieren.
    untracked.unlink()
    ensure_clean_git_worktree(checkout)


def test_ensure_clean_git_worktree_rejects_missing_directory(tmp_path):
    from app.services.source_manager.revisions import (
        ensure_clean_git_worktree,
    )

    with pytest.raises(SourceCheckoutError, match="existiert nicht"):
        ensure_clean_git_worktree(tmp_path / "missing")


@pytest.mark.skipif(shutil.which("git") is None, reason="Git fehlt")
def test_ensure_git_repository_root_accepts_repository(tmp_path):
    from app.services.source_manager.revisions import (
        ensure_git_repository_root,
    )

    checkout = tmp_path / "managed-checkout"
    checkout.mkdir()

    git("init", "-b", "main", cwd=checkout)

    ensure_git_repository_root(checkout)


@pytest.mark.skipif(shutil.which("git") is None, reason="Git fehlt")
def test_ensure_git_repository_root_rejects_subdirectory(tmp_path):
    from app.services.source_manager.revisions import (
        ensure_git_repository_root,
    )

    checkout = tmp_path / "managed-checkout"
    checkout.mkdir()

    git("init", "-b", "main", cwd=checkout)

    subdirectory = checkout / "src"
    subdirectory.mkdir()

    with pytest.raises(
        SourceCheckoutError,
        match="nicht das Stammverzeichnis",
    ):
        ensure_git_repository_root(subdirectory)


def test_ensure_git_repository_root_rejects_non_repository(tmp_path):
    from app.services.source_manager.revisions import (
        ensure_git_repository_root,
    )

    directory = tmp_path / "not-a-repository"
    directory.mkdir()

    with pytest.raises(
        SourceCheckoutError,
        match="kein gültiger Git-Checkout",
    ):
        ensure_git_repository_root(directory)


@pytest.mark.skipif(shutil.which("git") is None, reason="Git fehlt")
def test_switch_git_revision_between_branch_and_tag(tmp_path):
    from app.services.source_manager.revisions import switch_git_revision

    source_dir = tmp_path / "sources"
    checkout = source_dir / "oscam-switch"
    checkout.mkdir(parents=True)

    git("init", "-b", "main", cwd=checkout)
    git("config", "user.name", "Test", cwd=checkout)
    git("config", "user.email", "test@example.invalid", cwd=checkout)

    tracked = checkout / "README"
    tracked.write_text("initial\n", encoding="utf-8")
    git("add", "README", cwd=checkout)
    git("commit", "-m", "Initial", cwd=checkout)
    git("tag", "v1.0", cwd=checkout)

    git("branch", "development", cwd=checkout)
    git("switch", "development", cwd=checkout)

    tracked.write_text("development\n", encoding="utf-8")
    git("add", "README", cwd=checkout)
    git("commit", "-m", "Development", cwd=checkout)

    source = SourceInfo(
        id="oscam-switch",
        name="oscam-switch",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path=str(checkout),
        status="ready",
    )

    result = switch_git_revision(
        source, "tag:v1.0", source_dir=source_dir
    )

    assert result == ("tag", "v1.0")
    assert tracked.read_text(encoding="utf-8") == "initial\n"
    assert git("branch", "--show-current", cwd=checkout).stdout.strip() == ""

    result = switch_git_revision(
        source, "branch:main", source_dir=source_dir
    )

    assert result == ("branch", "main")
    assert git("branch", "--show-current", cwd=checkout).stdout.strip() == "main"

    result = switch_git_revision(
        source, "branch:development", source_dir=source_dir
    )

    assert result == ("branch", "development")
    assert tracked.read_text(encoding="utf-8") == "development\n"


@pytest.mark.skipif(shutil.which("git") is None, reason="Git fehlt")
def test_switch_git_revision_preserves_local_changes(tmp_path):
    from app.services.source_manager.revisions import switch_git_revision

    source_dir = tmp_path / "sources"
    checkout = source_dir / "oscam-protected"
    checkout.mkdir(parents=True)

    git("init", "-b", "main", cwd=checkout)
    git("config", "user.name", "Test", cwd=checkout)
    git("config", "user.email", "test@example.invalid", cwd=checkout)

    tracked = checkout / "README"
    tracked.write_text("original\n", encoding="utf-8")

    git("add", "README", cwd=checkout)
    git("commit", "-m", "Initial", cwd=checkout)
    git("branch", "development", cwd=checkout)

    source = SourceInfo(
        id="oscam-protected",
        name="oscam-protected",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path=str(checkout),
        status="ready",
    )

    # Geänderte, versionierte Datei darf nicht überschrieben werden.
    tracked.write_text("meine Änderungen\n", encoding="utf-8")

    with pytest.raises(SourceCheckoutError, match="lokale Änderungen"):
        switch_git_revision(
            source, "branch:development", source_dir=source_dir
        )

    assert tracked.read_text(encoding="utf-8") == "meine Änderungen\n"
    assert git("branch", "--show-current", cwd=checkout).stdout.strip() == "main"

    # Datei wieder in den ursprünglichen Zustand bringen.
    tracked.write_text("original\n", encoding="utf-8")

    # Auch unversionierte Dateien müssen geschützt bleiben.
    untracked = checkout / "meine-notizen.txt"
    untracked.write_text("nicht löschen\n", encoding="utf-8")

    with pytest.raises(SourceCheckoutError, match="lokale Änderungen"):
        switch_git_revision(
            source, "branch:development", source_dir=source_dir
        )

    assert untracked.read_text(encoding="utf-8") == "nicht löschen\n"
    assert git("branch", "--show-current", cwd=checkout).stdout.strip() == "main"


@pytest.mark.skipif(shutil.which("git") is None, reason="Git fehlt")
def test_switch_git_revision_to_remote_tracking_branch(tmp_path):
    from app.services.source_manager.revisions import switch_git_revision

    source_dir = tmp_path / "sources"
    checkout = source_dir / "oscam-remote-switch"
    checkout.mkdir(parents=True)

    git("init", "-b", "main", cwd=checkout)
    git(
        "remote", "add", "origin",
        "https://example.invalid/oscam.git",
        cwd=checkout,
    )
    git("config", "user.name", "Test", cwd=checkout)
    git("config", "user.email", "test@example.invalid", cwd=checkout)

    tracked = checkout / "README"
    tracked.write_text("initial\n", encoding="utf-8")
    git("add", "README", cwd=checkout)
    git("commit", "-m", "Initial", cwd=checkout)

    # Einen zweiten Commit als simulierten Remote-Branch erzeugen.
    git("switch", "-c", "temporary", cwd=checkout)
    tracked.write_text("remote development\n", encoding="utf-8")
    git("add", "README", cwd=checkout)
    git("commit", "-m", "Remote development", cwd=checkout)

    git(
        "update-ref",
        "refs/remotes/origin/development",
        "HEAD",
        cwd=checkout,
    )

    git("switch", "main", cwd=checkout)
    git("branch", "-D", "temporary", cwd=checkout)

    source = SourceInfo(
        id="oscam-remote-switch",
        name="oscam-remote-switch",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path=str(checkout),
        status="ready",
    )

    result = switch_git_revision(
        source,
        "remote:origin/development",
        source_dir=source_dir,
    )

    assert result == ("remote", "origin/development")
    assert git("branch", "--show-current", cwd=checkout).stdout.strip() == (
        "development"
    )
    assert tracked.read_text(encoding="utf-8") == "remote development\n"

    upstream = git(
        "rev-parse",
        "--abbrev-ref",
        "--symbolic-full-name",
        "@{upstream}",
        cwd=checkout,
    ).stdout.strip()

    assert upstream == "origin/development"


@pytest.mark.skipif(shutil.which("git") is None, reason="Git fehlt")
def test_inspect_git_update_readiness_accepts_clean_checkout(tmp_path):
    from app.services.source_manager.revisions import (
        inspect_git_update_readiness,
    )

    source_dir = tmp_path / "sources"
    checkout = source_dir / "oscam-update-test"
    checkout.mkdir(parents=True)

    git("init", "-b", "main", cwd=checkout)
    git("config", "user.name", "Test", cwd=checkout)
    git("config", "user.email", "test@example.invalid", cwd=checkout)

    tracked = checkout / "README"
    tracked.write_text("initial\\n", encoding="utf-8")
    git("add", "README", cwd=checkout)
    git("commit", "-m", "Initial", cwd=checkout)

    expected_commit = git("rev-parse", "HEAD", cwd=checkout).stdout.strip()

    source = SourceInfo(
        id="oscam-update-test",
        name="oscam-update-test",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path=str(checkout),
        status="ready",
    )

    result = inspect_git_update_readiness(source, source_dir=source_dir)

    assert result["source_id"] == source.id
    assert result["checkout_path"] == str(checkout.resolve())
    assert result["head_commit"] == expected_commit
    assert result["status"] == "ready_for_update_check"
    assert git("rev-parse", "HEAD", cwd=checkout).stdout.strip() == expected_commit


@pytest.mark.skipif(shutil.which("git") is None, reason="Git fehlt")
def test_inspect_git_update_readiness_rejects_local_changes(tmp_path):
    from app.services.source_manager.revisions import (
        inspect_git_update_readiness,
    )

    source_dir = tmp_path / "sources"
    checkout = source_dir / "oscam-update-test"
    checkout.mkdir(parents=True)

    git("init", "-b", "main", cwd=checkout)
    git("config", "user.name", "Test", cwd=checkout)
    git("config", "user.email", "test@example.invalid", cwd=checkout)

    tracked = checkout / "README"
    tracked.write_text("initial\\n", encoding="utf-8")
    git("add", "README", cwd=checkout)
    git("commit", "-m", "Initial", cwd=checkout)

    source = SourceInfo(
        id="oscam-update-test",
        name="oscam-update-test",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path=str(checkout),
        status="ready",
    )

    tracked.write_text("modified\\n", encoding="utf-8")

    with pytest.raises(SourceCheckoutError, match="lokale Änderungen"):
        inspect_git_update_readiness(source, source_dir=source_dir)

    assert tracked.read_text(encoding="utf-8") == "modified\\n"


def test_inspect_git_update_readiness_rejects_invalid_checkout_path(tmp_path):
    from app.services.source_manager.revisions import (
        inspect_git_update_readiness,
    )

    source_dir = tmp_path / "sources"
    source_dir.mkdir()

    source = SourceInfo(
        id="oscam-update-test",
        name="oscam-update-test",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path=str(tmp_path / "anderer-ordner"),
        status="ready",
    )

    with pytest.raises(SourceCheckoutError, match="ungültig"):
        inspect_git_update_readiness(source, source_dir=source_dir)


@pytest.mark.skipif(shutil.which("git") is None, reason="Git fehlt")
def test_preview_git_update_statuses(tmp_path):
    from app.services.source_manager.revisions import preview_git_update

    source_dir = tmp_path / "sources"
    checkout = source_dir / "preview-test"
    checkout.mkdir(parents=True)

    git("init", "-b", "main", cwd=checkout)
    git("config", "user.name", "Test", cwd=checkout)
    git("config", "user.email", "test@example.invalid", cwd=checkout)

    tracked = checkout / "README"
    tracked.write_text("initial\n", encoding="utf-8")
    git("add", "README", cwd=checkout)
    git("commit", "-m", "Initial", cwd=checkout)

    initial_commit = git("rev-parse", "HEAD", cwd=checkout).stdout.strip()

    # Dummy-Remote nur für die lokale Testkonfiguration.
    # Kein Fetch und keine Netzwerkverbindung.
    git("remote", "add", "origin", str(tmp_path / "dummy-origin"), cwd=checkout)

    git(
        "update-ref",
        "refs/remotes/origin/main",
        initial_commit,
        cwd=checkout,
    )
    git(
        "branch",
        "--set-upstream-to=origin/main",
        "main",
        cwd=checkout,
    )

    source = SourceInfo(
        id="preview-test",
        name="preview-test",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path=str(checkout),
        status="ready",
    )

    # 1. Lokaler und Remote-Tracking-Commit sind identisch.
    result = preview_git_update(source, source_dir=source_dir)
    assert result["update_status"] == "up_to_date"
    assert result["ahead"] == 0
    assert result["behind"] == 0

    # 2. Neuer Commit wird nur in der lokalen Remote-Referenz eingetragen.
    tracked.write_text("new remote commit\n", encoding="utf-8")
    git("add", "README", cwd=checkout)
    git("commit", "-m", "Remote simulation", cwd=checkout)
    newer_commit = git("rev-parse", "HEAD", cwd=checkout).stdout.strip()

    git(
        "update-ref",
        "refs/remotes/origin/main",
        newer_commit,
        cwd=checkout,
    )
    git("reset", "--hard", initial_commit, cwd=checkout)

    result = preview_git_update(source, source_dir=source_dir)
    assert result["update_status"] == "fast_forward_available"
    assert result["ahead"] == 0
    assert result["behind"] == 1
    assert result["remote_commit"] == newer_commit

    # 3. Abgetrennter HEAD: Kein automatisches Update anbieten.
    git("switch", "--detach", initial_commit, cwd=checkout)
    result = preview_git_update(source, source_dir=source_dir)
    assert result["update_status"] == "detached_head"

    # 4. Lokale Änderungen müssen die Vorschau sperren.
    tracked.write_text("local modification\n", encoding="utf-8")
    with pytest.raises(SourceCheckoutError, match="lokale Änderungen"):
        preview_git_update(source, source_dir=source_dir)

    assert tracked.read_text(encoding="utf-8") == "local modification\n"
