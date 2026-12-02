"""Read Git branches and tags from existing managed checkouts."""

from __future__ import annotations

import os

import subprocess
from pathlib import Path

from app.api.schemas.source import SourceInfo, SourceType
from app.services.source_manager.checkout import (
    SourceCheckoutError,
    managed_checkout_path,
)


def list_git_revisions(
    source: SourceInfo,
    *,
    source_dir: Path | None = None,
    timeout_seconds: int = 15,
) -> dict[str, list[str]]:
    """List locally available Git branches and tags without network access."""
    if source.source_type != SourceType.GIT:
        raise SourceCheckoutError("Revisionsliste wird nur für Git unterstützt.")

    root = managed_checkout_path(
        source,
        source_dir=source_dir,
    ) if source_dir is not None else managed_checkout_path(source)

    if source.checkout_path is None:
        raise SourceCheckoutError("Für diese Quelle existiert noch kein Checkout.")

    registered = Path(source.checkout_path).expanduser().resolve()
    if registered != root or not root.is_dir():
        raise SourceCheckoutError("Der registrierte Checkout-Pfad ist ungültig.")

    command = [
        "git",
        "-C",
        str(root),
        "for-each-ref",
        "--format=%(refname:short)",
    ]

    def read_refs(namespace: str) -> list[str]:
        try:
            result = subprocess.run(
                [*command, namespace],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceCheckoutError(
                f"Git-Revisionen konnten nicht gelesen werden: {exc}"
            ) from exc

        if result.returncode != 0:
            raise SourceCheckoutError(
                "Git-Revisionen konnten nicht gelesen werden."
            )

        return sorted(
            line.strip()
            for line in result.stdout.splitlines()
            if line.strip()
        )

    remote_branches = [
        name
        for name in read_refs("refs/remotes")
        if not name.endswith("/HEAD")
    ]

    return {
        "branches": read_refs("refs/heads"),
        "remote_branches": remote_branches,
        "tags": read_refs("refs/tags"),
    }



def get_git_head_commit(
    checkout_path: Path,
    *,
    timeout_seconds: int = 15,
    command_runner=None,
) -> str:
    """Return the full checked-out Git commit SHA without network access."""
    import re

    root = Path(checkout_path).expanduser().resolve()
    root_options = {"timeout_seconds": timeout_seconds}
    if command_runner is not None:
        root_options["command_runner"] = command_runner

    ensure_git_repository_root(root, **root_options)

    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError("Invalid repository command runner.")

    run_command = (
        subprocess.run
        if command_runner is None
        else command_runner
    )

    try:
        result = run_command(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD^{commit}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceCheckoutError(
            f"Git-Commit konnte nicht ermittelt werden: {exc}"
        ) from exc

    commit = result.stdout.strip()

    if result.returncode != 0 or not re.fullmatch(
        r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit
    ):
        raise SourceCheckoutError(
            "Der aktuelle Git-Commit konnte nicht verifiziert werden."
        )

    return commit


def validate_git_revision_selection(
    revision: str,
    available: dict[str, list[str]],
) -> tuple[str, str]:
    """Resolve a revision to an unambiguous local branch, remote branch or tag."""
    from app.services.source_manager.checkout import validate_git_revision

    if not isinstance(revision, str) or not revision:
        raise SourceCheckoutError("Ungültige Git-Revisionsauswahl.")

    # Anwendungspräfixe sind keine Bestandteile des Git-Referenznamens.
    prefixes = ("branch:", "remote:", "tag:")
    if not revision.startswith(prefixes):
        validate_git_revision(revision)

    branches = available.get("branches", [])
    remote_branches = available.get("remote_branches", [])
    tags = available.get("tags", [])

    # Explicit prefixes allow callers to resolve ambiguous names.
    if revision.startswith("branch:"):
        name = revision.removeprefix("branch:")
        validate_git_revision(name)
        if name not in branches:
            raise SourceCheckoutError("Lokaler Git-Branch wurde nicht gefunden.")
        return ("branch", name)

    if revision.startswith("remote:"):
        name = revision.removeprefix("remote:")
        validate_git_revision(name)
        if name not in remote_branches:
            raise SourceCheckoutError("Remote-Git-Branch wurde nicht gefunden.")
        return ("remote", name)

    if revision.startswith("tag:"):
        name = revision.removeprefix("tag:")
        validate_git_revision(name)
        if name not in tags:
            raise SourceCheckoutError("Git-Tag wurde nicht gefunden.")
        return ("tag", name)

    matches = []

    if revision in branches:
        matches.append(("branch", revision))

    if revision in remote_branches:
        matches.append(("remote", revision))

    if revision in tags:
        matches.append(("tag", revision))

    if not matches:
        raise SourceCheckoutError("Git-Revision wurde nicht gefunden.")

    if len(matches) > 1:
        raise SourceCheckoutError(
            "Git-Revision ist mehrdeutig. "
            "Bitte branch:, remote: oder tag: verwenden."
        )

    return matches[0]


def ensure_clean_git_worktree(
    checkout_path: Path,
    *,
    timeout_seconds: int = 15,
    command_runner=None,
) -> None:
    """Reject revision changes when a Git worktree contains local changes."""
    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError("Invalid repository command runner.")

    runner_options = (
        {} if command_runner is None
        else {"command_runner": command_runner}
    )
    root = Path(checkout_path).expanduser().resolve()

    if not root.is_dir():
        raise SourceCheckoutError("Git-Checkout-Verzeichnis existiert nicht.")

    try:
        result = (
            subprocess.run
            if command_runner is None
            else command_runner
        )(
            [
                "git",
                "-C",
                str(root),
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceCheckoutError(
            f"Git-Arbeitsverzeichnis konnte nicht geprüft werden: {exc}"
        ) from exc

    if result.returncode != 0:
        raise SourceCheckoutError(
            "Git-Arbeitsverzeichnis konnte nicht geprüft werden."
        )

    if result.stdout:
        raise SourceCheckoutError(
            "Git-Arbeitsverzeichnis enthält lokale Änderungen. "
            "Revisionswechsel wurde verweigert."
        )


def ensure_git_repository_root(
    checkout_path: Path,
    *,
    timeout_seconds: int = 15,
    command_runner=None,
) -> None:
    """Require an existing checkout to be the root of its own Git worktree."""
    root = Path(checkout_path).expanduser().resolve()

    if not root.is_dir():
        raise SourceCheckoutError("Git-Checkout-Verzeichnis existiert nicht.")

    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError("Invalid repository command runner.")

    run_command = (
        subprocess.run
        if command_runner is None
        else command_runner
    )

    try:
        result = run_command(
            [
                "git",
                "-C",
                str(root),
                "rev-parse",
                "--show-toplevel",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceCheckoutError(
            f"Git-Repository konnte nicht geprüft werden: {exc}"
        ) from exc

    if result.returncode != 0:
        raise SourceCheckoutError(
            "Das Verzeichnis ist kein gültiger Git-Checkout."
        )

    actual_root = Path(result.stdout.strip()).expanduser().resolve()

    if actual_root != root:
        raise SourceCheckoutError(
            "Das Verzeichnis ist nicht das Stammverzeichnis "
            "des registrierten Git-Checkouts."
        )



def inspect_git_update_readiness(
    source: SourceInfo,
    *,
    source_dir: Path | None = None,
    timeout_seconds: int = 15,
    command_runner=None,
) -> dict[str, str]:
    """Check a managed Git checkout before an explicitly requested update.

    This function never contacts a remote or changes Git state.
    """
    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError("Invalid repository command runner.")

    runner_options = (
        {} if command_runner is None
        else {"command_runner": command_runner}
    )
    if source.source_type != SourceType.GIT:
        raise SourceCheckoutError(
            "Git-Update-Vorprüfung wird nur für Git-Quellen unterstützt."
        )

    if source.checkout_path is None:
        raise SourceCheckoutError(
            "Für diese Quelle existiert noch kein Checkout."
        )

    root = (
        managed_checkout_path(source, source_dir=source_dir)
        if source_dir is not None
        else managed_checkout_path(source)
    )

    registered = Path(source.checkout_path).expanduser().resolve()
    if registered != root or not root.is_dir():
        raise SourceCheckoutError(
            "Der registrierte Checkout-Pfad ist ungültig."
        )

    ensure_git_repository_root(root, timeout_seconds=timeout_seconds, **runner_options)
    ensure_clean_git_worktree(root, timeout_seconds=timeout_seconds, **runner_options)
    commit = get_git_head_commit(root, timeout_seconds=timeout_seconds, **runner_options)

    return {
        "source_id": source.id,
        "checkout_path": str(root),
        "head_commit": commit,
        "status": "ready_for_update_check",
    }




def inspect_git_fetch_safety(
    source: SourceInfo,
    *,
    source_dir: Path | None = None,
    timeout_seconds: int = 15,
    command_runner=None,
) -> dict[str, str]:
    """Validate provenance and origin before a future explicit Git fetch.

    This function does not contact the network or change Git state.
    """
    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError("Invalid repository command runner.")

    runner_options = (
        {} if command_runner is None
        else {"command_runner": command_runner}
    )
    readiness = inspect_git_update_readiness(
        source,
        source_dir=source_dir,
        timeout_seconds=timeout_seconds,
        **runner_options,
    )

    if not source.commit_hash:
        raise SourceCheckoutError(
            "Gespeicherter Git-Commit fehlt; Fetch ist gesperrt."
        )

    if readiness["head_commit"] != source.commit_hash:
        raise SourceCheckoutError(
            "Git-HEAD weicht vom registrierten Commit ab; Fetch ist gesperrt."
        )

    root = Path(readiness["checkout_path"])

    try:
        result = (
            subprocess.run
            if command_runner is None
            else command_runner
        )(
            ["git", "-C", str(root), "remote", "get-url", "origin"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceCheckoutError(
            f"Git-Origin konnte nicht geprüft werden: {exc}"
        ) from exc

    if result.returncode != 0:
        raise SourceCheckoutError(
            "Git-Origin konnte nicht ermittelt werden; Fetch ist gesperrt."
        )

    origin = result.stdout.strip()

    if origin != source.url:
        raise SourceCheckoutError(
            "Git-Origin stimmt nicht mit der registrierten URL überein; "
            "Fetch ist gesperrt."
        )

    return {
        **readiness,
        "origin_url": origin,
        "status": "ready_for_explicit_fetch",
    }


def fetch_git_remote(
    source: SourceInfo,
    *,
    source_dir: Path | None = None,
    timeout_seconds: int = 120,
    command_runner=None,
) -> dict[str, object]:
    """Fetch origin explicitly without switching HEAD or modifying files.

    The caller must hold the managed checkout operation locks.
    """
    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError("Invalid repository command runner.")

    runner_options = (
        {} if command_runner is None
        else {"command_runner": command_runner}
    )
    safety = inspect_git_fetch_safety(
        source,
        source_dir=source_dir,
        **runner_options,
    )
    root = Path(safety["checkout_path"])
    before = safety["head_commit"]

    try:
        result = (
            subprocess.run
            if command_runner is None
            else command_runner
        )(
            [
                "git",
                "-c", "protocol.file.allow=never",
                "-c", "credential.interactive=never",
                "-C", str(root),
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "origin",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            **(
                {
                    "env": {
                        **os.environ,
                        "GIT_TERMINAL_PROMPT": "0",
                        "GIT_CONFIG_NOSYSTEM": "1",
                    }
                }
                if command_runner is None
                else {}
            ),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceCheckoutError(
            f"Git-Fetch fehlgeschlagen: {exc}"
        ) from exc

    if result.returncode != 0:
        raise SourceCheckoutError(
            "Git-Fetch fehlgeschlagen. "
            "Der Checkout wurde nicht absichtlich umgeschaltet."
        )

    after = get_git_head_commit(root, **runner_options)

    if after != before:
        raise SourceCheckoutError(
            "Git-HEAD hat sich während des Fetch verändert. "
            "Weitere Aktualisierung gesperrt."
        )

    ensure_clean_git_worktree(root, **runner_options)

    return {
        "source_id": source.id,
        "head_commit": after,
        "status": "fetched",
        "checkout_unchanged": True,
    }

def preview_git_update(
    source: SourceInfo,
    *,
    source_dir: Path | None = None,
    timeout_seconds: int = 15,
    command_runner=None,
) -> dict[str, object]:
    """Preview locally known Git updates without fetching or changing HEAD."""
    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError("Invalid repository command runner.")

    runner_options = (
        {} if command_runner is None
        else {"command_runner": command_runner}
    )

    readiness = inspect_git_update_readiness(
        source,
        source_dir=source_dir,
        timeout_seconds=timeout_seconds,
        **runner_options,
    )
    root = Path(readiness["checkout_path"])

    def read_git(*args: str, optional: bool = False) -> str | None:
        try:
            result = (
                subprocess.run
                if command_runner is None
                else command_runner
            )(
                ["git", "-C", str(root), *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceCheckoutError(
                f"Git-Update-Vorschau fehlgeschlagen: {exc}"
            ) from exc

        if result.returncode != 0:
            if optional:
                return None
            raise SourceCheckoutError(
                "Git-Update-Vorschau konnte nicht ermittelt werden."
            )

        return result.stdout.strip()

    branch = read_git("symbolic-ref", "--quiet", "--short", "HEAD",
                      optional=True)
    if not branch:
        return {
            **readiness,
            "branch": None,
            "tracking_branch": None,
            "remote_commit": None,
            "ahead": None,
            "behind": None,
            "update_status": "detached_head",
        }

    tracking = read_git(
        "rev-parse", "--abbrev-ref", "--symbolic-full-name",
        "@{upstream}", optional=True,
    )

    if not tracking or not tracking.startswith("origin/"):
        return {
            **readiness,
            "branch": branch,
            "tracking_branch": tracking,
            "remote_commit": None,
            "ahead": None,
            "behind": None,
            "update_status": "no_origin_tracking",
        }

    remote_commit = read_git(
        "rev-parse", "--verify", f"{tracking}^{{commit}}"
    )
    counts = read_git(
        "rev-list", "--left-right", "--count", f"HEAD...{tracking}"
    )

    try:
        ahead, behind = (int(value) for value in counts.split())
    except (ValueError, AttributeError) as exc:
        raise SourceCheckoutError(
            "Git-Commit-Abstand konnte nicht ausgewertet werden."
        ) from exc

    if ahead == 0 and behind == 0:
        update_status = "up_to_date"
    elif ahead == 0:
        update_status = "fast_forward_available"
    else:
        update_status = "update_blocked"

    return {
        **readiness,
        "branch": branch,
        "tracking_branch": tracking,
        "remote_commit": remote_commit,
        "ahead": ahead,
        "behind": behind,
        "update_status": update_status,
    }

def inspect_git_fast_forward_safety(
    source: SourceInfo,
    *,
    source_dir: Path | None = None,
    timeout_seconds: int = 15,
    command_runner=None,
) -> dict[str, object]:
    """Validate a possible explicit fast-forward without changing Git state."""
    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError("Invalid repository command runner.")

    runner_options = (
        {} if command_runner is None
        else {"command_runner": command_runner}
    )

    safety = inspect_git_fetch_safety(
        source,
        source_dir=source_dir,
        timeout_seconds=timeout_seconds,
        **runner_options,
    )
    preview = preview_git_update(
        source,
        source_dir=source_dir,
        timeout_seconds=timeout_seconds,
        **runner_options,
    )

    if preview["head_commit"] != safety["head_commit"]:
        raise SourceCheckoutError(
            "Git-HEAD hat sich während der Prüfung verändert."
        )

    if preview["update_status"] != "fast_forward_available":
        raise SourceCheckoutError(
            "Kein sicherer Fast-Forward verfügbar: "
            + str(preview["update_status"])
        )

    tracking = preview.get("tracking_branch")
    remote_commit = preview.get("remote_commit")

    if (
        not isinstance(tracking, str)
        or not tracking.startswith("origin/")
        or not isinstance(remote_commit, str)
        or not remote_commit
        or preview.get("ahead") != 0
        or not isinstance(preview.get("behind"), int)
        or preview["behind"] <= 0
    ):
        raise SourceCheckoutError(
            "Git-Tracking oder Commit-Abstand ist nicht eindeutig."
        )

    return {
        **preview,
        "origin_url": safety["origin_url"],
        "status": "ready_for_explicit_fast_forward",
    }


def apply_git_fast_forward(
    source: SourceInfo,
    *,
    source_dir: Path | None = None,
    timeout_seconds: int = 120,
    command_runner=None,
) -> dict[str, object]:
    """Apply an explicitly requested, previously validated fast-forward.

    The caller must hold both managed checkout operation locks.
    """
    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError("Invalid repository command runner.")

    runner_options = (
        {} if command_runner is None
        else {"command_runner": command_runner}
    )

    safety = inspect_git_fast_forward_safety(
        source,
        source_dir=source_dir,
        **runner_options,
    )
    root = Path(str(safety["checkout_path"]))
    before = str(safety["head_commit"])
    target = str(safety["remote_commit"])

    if (
        len(target) not in (40, 64)
        or any(character not in "0123456789abcdef" for character in target)
    ):
        raise SourceCheckoutError(
            "Ungültiger Ziel-Commit; Update gesperrt."
        )

    if get_git_head_commit(root, **runner_options) != before:
        raise SourceCheckoutError(
            "Git-HEAD hat sich vor dem Update verändert."
        )

    ensure_clean_git_worktree(root, **runner_options)

    try:
        result = (
            subprocess.run
            if command_runner is None
            else command_runner
        )(
            [
                "git", "-C", str(root),
                "-c", "merge.ff=only",
                "merge", "--ff-only", "--no-edit", target,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            **(
                {"env": {
                    **os.environ,
                    "GIT_TERMINAL_PROMPT": "0",
                }}
                if command_runner is None
                else {}
            ),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceCheckoutError(
            f"Git-Fast-Forward fehlgeschlagen: {exc}"
        ) from exc

    if result.returncode != 0:
        raise SourceCheckoutError(
            "Git-Fast-Forward wurde verweigert: "
            + result.stderr.strip()[:500]
        )

    after = get_git_head_commit(root, **runner_options)
    if after != target:
        raise SourceCheckoutError(
            "Git-HEAD entspricht nach dem Update nicht dem Ziel-Commit."
        )

    ensure_clean_git_worktree(root, **runner_options)

    return {
        "source_id": source.id,
        "previous_commit": before,
        "head_commit": after,
        "status": "fast_forward_applied",
    }


def switch_git_revision(
    source: SourceInfo,
    revision: str,
    *,
    source_dir: Path | None = None,
    timeout_seconds: int = 30,
) -> tuple[str, str]:
    """Switch a managed Git checkout to an existing local branch or tag."""
    root = (
        managed_checkout_path(source, source_dir=source_dir)
        if source_dir is not None
        else managed_checkout_path(source)
    )

    if source.source_type != SourceType.GIT:
        raise SourceCheckoutError("Revisionswechsel wird nur für Git unterstützt.")

    if source.checkout_path is None:
        raise SourceCheckoutError("Für diese Quelle existiert noch kein Checkout.")

    registered = Path(source.checkout_path).expanduser().resolve()
    if registered != root or not root.is_dir():
        raise SourceCheckoutError("Der registrierte Checkout-Pfad ist ungültig.")

    ensure_git_repository_root(root, timeout_seconds=timeout_seconds)
    ensure_clean_git_worktree(root, timeout_seconds=timeout_seconds)

    available = list_git_revisions(
        source,
        source_dir=source_dir,
        timeout_seconds=timeout_seconds,
    )
    kind, name = validate_git_revision_selection(revision, available)

    if kind == "branch":
        command = ["git", "-C", str(root), "switch", name]
    elif kind == "remote":
        if not name.startswith("origin/"):
            raise SourceCheckoutError(
                "Nur Remote-Branches von origin werden unterstützt."
            )

        local_name = name.removeprefix("origin/")
        if not local_name or local_name in available["branches"]:
            raise SourceCheckoutError(
                "Der lokale Tracking-Branch existiert bereits."
            )

        command = [
            "git", "-C", str(root),
            "switch", "--track", name,
        ]
    else:
        command = [
            "git", "-C", str(root),
            "switch", "--detach", f"refs/tags/{name}",
        ]

    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceCheckoutError(
            f"Git-Revisionswechsel fehlgeschlagen: {exc}"
        ) from exc

    if result.returncode != 0:
        raise SourceCheckoutError(
            "Git-Revisionswechsel wurde von Git verweigert: "
            + result.stderr.strip()[:500]
        )

    return kind, name


def inspect_git_registry_recovery(source) -> dict[str, object]:
    """Verify a registry-only recovery against the tracked origin commit."""
    readiness = inspect_git_update_readiness(source)
    root = Path(str(readiness["checkout_path"]))
    current = str(readiness["head_commit"])
    stored = source.commit_hash

    def valid_commit(value: object) -> bool:
        return (
            isinstance(value, str)
            and len(value) in (40, 64)
            and all(character in "0123456789abcdef" for character in value)
        )

    if not valid_commit(stored):
        raise SourceCheckoutError(
            "Kein gültiger gespeicherter Commit für die Wiederherstellung."
        )

    if stored == current:
        raise SourceCheckoutError(
            "Git-HEAD und Registry stimmen bereits überein."
        )

    def git_read(*args: str) -> str:
        try:
            result = subprocess.run(
                ["git", "-C", str(root), *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceCheckoutError(
                f"Git-Wiederherstellungsprüfung fehlgeschlagen: {exc}"
            ) from exc

        if result.returncode != 0:
            raise SourceCheckoutError(
                "Git-Wiederherstellungsprüfung konnte nicht abgeschlossen "
                "werden."
            )
        return result.stdout.strip()

    origin = git_read("remote", "get-url", "origin")
    if origin != source.url:
        raise SourceCheckoutError(
            "Git-Origin stimmt nicht mit der registrierten URL überein."
        )

    branch = git_read("symbolic-ref", "--quiet", "--short", "HEAD")
    tracking = git_read(
        "rev-parse", "--abbrev-ref", "--symbolic-full-name",
        "@{upstream}",
    )
    if not branch or not tracking.startswith("origin/"):
        raise SourceCheckoutError(
            "Wiederherstellung erfordert einen Branch mit Origin-Tracking."
        )

    remote_commit = git_read(
        "rev-parse", "--verify", f"{tracking}^{{commit}}"
    )
    if not valid_commit(remote_commit) or remote_commit != current:
        raise SourceCheckoutError(
            "Git-HEAD entspricht nicht dem Origin-Tracking-Commit."
        )

    object_type = git_read("cat-file", "-t", stored)
    if object_type != "commit":
        raise SourceCheckoutError(
            "Der gespeicherte Commit ist kein Git-Commit."
        )

    try:
        ancestor = subprocess.run(
            ["git", "-C", str(root),
             "merge-base", "--is-ancestor", stored, current],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceCheckoutError(
            f"Git-Abstammungsprüfung fehlgeschlagen: {exc}"
        ) from exc

    if ancestor.returncode != 0:
        raise SourceCheckoutError(
            "Git-HEAD ist kein Fast-Forward des gespeicherten Commits."
        )

    return {
        "source_id": source.id,
        "checkout_path": str(root),
        "previous_commit": stored,
        "head_commit": current,
        "tracking_branch": tracking,
        "remote_commit": remote_commit,
        "status": "ready_for_registry_recovery",
    }
