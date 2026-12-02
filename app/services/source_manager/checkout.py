"""Managed OSCam source checkouts.

Git and SVN sources are stored in application-managed directories.
Local sources are never modified by this service.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.api.schemas.source import SourceInfo, SourceType
from app.core.config import SOURCE_DIR


_SOURCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}\Z")


class SourceCheckoutError(Exception):
    """A managed source checkout cannot be prepared safely."""


def managed_checkout_path(
    source: SourceInfo,
    *,
    source_dir: Path | None = None,
) -> Path:
    """Determine the managed checkout path without filesystem changes."""
    if source.source_type == SourceType.LOCAL:
        raise SourceCheckoutError(
            "Local sources do not use managed checkouts."
        )

    if not _SOURCE_ID.fullmatch(source.id):
        raise SourceCheckoutError("Invalid source identifier.")

    if source.id in {".", ".."}:
        raise SourceCheckoutError("Invalid source identifier.")

    if source_dir is None:
        source_dir = SOURCE_DIR

    root = Path(source_dir).expanduser().resolve()
    destination = (root / source.id).resolve()

    if not destination.is_relative_to(root) or destination == root:
        raise SourceCheckoutError(
            "Checkout destination is outside the managed source directory."
        )

    return destination



def checkout_git(
    source: SourceInfo,
    *,
    source_dir: Path | None = None,
    timeout_seconds: int = 300,
    command_runner=None,
    clone_depth: int = 0,
) -> Path:
    """Clone into a private staging directory before publishing the checkout."""

    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError('Invalid checkout command runner.')
    import os
    import shutil
    import subprocess
    import tempfile

    if source.source_type != SourceType.GIT:
        raise SourceCheckoutError("Source is not a Git repository.")

    if not source.url:
        raise SourceCheckoutError("Git repository URL is missing.")

    repository_url = validate_git_url(source.url)

    if (
        not isinstance(timeout_seconds, int)
        or isinstance(timeout_seconds, bool)
        or timeout_seconds <= 0
    ):
        raise SourceCheckoutError("Invalid checkout timeout.")

    if source_dir is None:
        source_dir = SOURCE_DIR

    destination = managed_checkout_path(source, source_dir=source_dir)

    if destination.exists() or destination.is_symlink():
        raise SourceCheckoutError(
            f"Checkout destination already exists: {destination}"
        )

    revision = validate_git_revision(source.revision) if command_runner is None else validate_git_revision(source.revision, command_runner=command_runner)

    from .nitro_clone_depth import clone_depth_arguments

    try:
        depth_options = clone_depth_arguments(
            clone_depth,
            revision_kind=(
                "default" if revision is None else "commit"
            ),
        )
    except ValueError as exc:
        raise SourceCheckoutError(str(exc)) from exc

    if not shutil.which("git"):
        raise SourceCheckoutError("Git is not installed.")

    destination.parent.mkdir(parents=True, exist_ok=True)

    staging = Path(tempfile.mkdtemp(
        prefix=f".{source.id}-checkout-",
        dir=destination.parent,
    ))

    try:
        def run_git(command: list[str]) -> None:
            try:
                result = _run_checkout_command(command_runner, 
                    command,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise SourceCheckoutError(
                    f"Git checkout could not be completed: {exc}"
                ) from exc

            if result.returncode != 0:
                raise SourceCheckoutError(
                    result.stderr.strip() or "Git command failed."
                )

        run_git([
            "git",
            "-c", "protocol.file.allow=never",
            "clone",
            *depth_options,
            "--",
            repository_url,
            str(staging),
        ])

        if revision is not None:
            kind, ref = (
                resolve_git_revision(staging, revision)
                if command_runner is None else
                resolve_git_revision(
                    staging, revision,
                    command_runner=command_runner,
                )
            )

            if kind == "branch":
                branch_name = revision
                local_branch = f"refs/heads/{branch_name}"
                local_exists = _run_checkout_command(command_runner, 
                    [
                        "git", "-C", str(staging),
                        "show-ref", "--verify", "--quiet", local_branch,
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if local_exists.returncode == 0:
                    run_git([
                        "git", "-C", str(staging),
                        "switch", branch_name,
                    ])
                elif local_exists.returncode == 1:
                    run_git([
                        "git", "-C", str(staging),
                        "switch", "--track", ref,
                    ])
                else:
                    raise SourceCheckoutError(
                        "Git local branch lookup failed."
                    )
            elif kind in ("tag", "commit"):
                run_git([
                    "git", "-C", str(staging),
                    "switch", "--detach", ref,
                ])
            else:
                raise SourceCheckoutError(
                    f"Unsupported Git revision type: {kind}"
                )

        # Resolve explicit revisions using the existing full-history
        # policy before creating a depth-limited branch or tag checkout.
        if (
            clone_depth > 0
            and revision is not None
            and kind in ("branch", "tag")
        ):
            def read_head(directory: Path) -> str:
                try:
                    result = _run_checkout_command(command_runner, 
                        [
                            "git", "-C", str(directory),
                            "rev-parse", "--verify", "HEAD",
                        ],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=timeout_seconds,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise SourceCheckoutError(
                        "Git revision verification failed."
                    ) from exc

                value = result.stdout.strip()

                if (
                    result.returncode != 0
                    or len(value) not in (40, 64)
                    or any(c not in "0123456789abcdef" for c in value)
                ):
                    raise SourceCheckoutError(
                        "Invalid Git HEAD during depth verification."
                    )

                return value

            expected_head = read_head(staging)

            shallow_staging = Path(tempfile.mkdtemp(
                prefix=f".{source.id}-depth-",
                dir=destination.parent,
            ))

            try:
                run_git([
                    "git",
                    "-c", "protocol.file.allow=never",
                    "clone",
                    *clone_depth_arguments(
                        clone_depth,
                        revision_kind=kind,
                    ),
                    "--branch", revision,
                    "--",
                    repository_url,
                    str(shallow_staging),
                ])

                if read_head(shallow_staging) != expected_head:
                    raise SourceCheckoutError(
                        "Git revision changed during depth-limited checkout."
                    )

                if kind == "tag":
                    run_git([
                        "git", "-C", str(shallow_staging),
                        "switch", "--detach", expected_head,
                    ])

                elif kind == "branch":
                    run_git([
                        "git", "-C", str(shallow_staging),
                        "symbolic-ref", "--quiet", "HEAD",
                    ])

                    branch_result = _run_checkout_command(command_runner, 
                        [
                            "git", "-C", str(shallow_staging),
                            "symbolic-ref", "--quiet", "HEAD",
                        ],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=timeout_seconds,
                        check=False,
                    )

                    if (
                        branch_result.returncode != 0
                        or branch_result.stdout.strip()
                        != f"refs/heads/{revision}"
                    ):
                        raise SourceCheckoutError(
                            "Depth-limited checkout selected a wrong branch."
                        )

                shutil.rmtree(staging)
                staging = shallow_staging

            finally:
                if (
                    shallow_staging != staging
                    and shallow_staging.exists()
                ):
                    shutil.rmtree(shallow_staging)

        # Do not replace an existing checkout.
        if destination.exists() or destination.is_symlink():
            raise SourceCheckoutError(
                f"Checkout destination already exists: {destination}"
            )

        # Publish atomically without replacing an existing destination.
        publish_checkout_exclusive(staging, destination)

        return destination

    finally:
        if staging.exists():
            shutil.rmtree(staging)

def validate_git_revision(revision: str | None, *, command_runner=None) -> str | None:
    """Validate a requested Git branch, tag, or commit before checkout."""

    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError('Invalid checkout command runner.')
    import subprocess

    if revision is None:
        return None

    if not isinstance(revision, str) or not revision or len(revision) > 200:
        raise SourceCheckoutError("Invalid Git revision.")

    if revision.startswith("-") or revision.startswith("/") or revision.endswith("/"):
        raise SourceCheckoutError("Invalid Git revision.")

    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in revision):
        raise SourceCheckoutError("Invalid Git revision.")

    if revision.startswith("refs/"):
        raise SourceCheckoutError("Use a branch or tag name without refs/ prefix.")

    # Accept only complete hexadecimal Git object IDs.
    # Existence and object type are verified separately after cloning.
    import re
    if re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", revision):
        return revision.lower()

    try:
        result = _run_checkout_command(command_runner, 
            ["git", "check-ref-format", "--branch", revision],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceCheckoutError(
            f"Git revision validation failed: {exc}"
        ) from exc

    if result.returncode != 0:
        raise SourceCheckoutError("Invalid Git branch or tag name.")

    return revision


def resolve_git_revision(checkout_path: Path, revision: str, *, command_runner=None) -> tuple[str, str]:
    """Resolve a revision unambiguously to a Git branch or tag."""

    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError('Invalid checkout command runner.')
    import subprocess

    revision = (
        validate_git_revision(revision)
        if command_runner is None else
        validate_git_revision(
            revision, command_runner=command_runner
        )
    )
    path = Path(checkout_path).resolve()

    if not path.is_dir():
        raise SourceCheckoutError("Git checkout directory does not exist.")

    import re
    if re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision):
        try:
            result = _run_checkout_command(command_runner, 
                [
                    "git", "-C", str(path),
                    "cat-file", "-t", revision,
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceCheckoutError(
                f"Git commit lookup failed: {exc}"
            ) from exc

        if result.returncode != 0 or result.stdout.strip() != "commit":
            raise SourceCheckoutError(
                f"Git commit not found or not a commit: {revision}"
            )

        return "commit", revision

    def exists(ref: str) -> bool:
        try:
            result = _run_checkout_command(command_runner, 
                ["git", "show-ref", "--verify", "--quiet", ref],
                cwd=path,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceCheckoutError(
                f"Git reference lookup failed: {exc}"
            ) from exc

        if result.returncode not in (0, 1):
            raise SourceCheckoutError("Git reference lookup failed.")

        return result.returncode == 0

    branch_ref = f"refs/remotes/origin/{revision}"
    tag_ref = f"refs/tags/{revision}"

    branch_exists = exists(branch_ref)
    tag_exists = exists(tag_ref)

    if branch_exists and tag_exists:
        raise SourceCheckoutError(
            f"Ambiguous Git revision '{revision}': branch and tag both exist."
        )

    if branch_exists:
        return "branch", branch_ref

    if tag_exists:
        return "tag", tag_ref

    raise SourceCheckoutError(
        f"Git branch or tag not found: {revision}"
    )


def publish_checkout_exclusive(staging: Path, destination: Path) -> None:
    """Publish a staged checkout without replacing an existing destination."""
    import ctypes
    import os
    import sys

    staging = Path(staging)
    destination = Path(destination)

    if sys.platform != "linux":
        raise SourceCheckoutError(
            "Atomic checkout publication is not supported on this platform."
        )

    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)

    if renameat2 is None:
        raise SourceCheckoutError(
            "Atomic no-replace rename is unavailable on this system."
        )

    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int

    at_fdcwd = -100
    rename_noreplace = 1

    result = renameat2(
        at_fdcwd,
        os.fsencode(staging),
        at_fdcwd,
        os.fsencode(destination),
        rename_noreplace,
    )

    if result != 0:
        error = ctypes.get_errno()
        raise SourceCheckoutError(
            f"Could not publish Git checkout: {os.strerror(error)}"
        )


def validate_git_url(url: str) -> str:
    """Validate a remote Git URL before invoking Git."""
    from urllib.parse import urlsplit

    if not isinstance(url, str) or not url or len(url) > 2048:
        raise SourceCheckoutError("Invalid Git repository URL.")

    if any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise SourceCheckoutError("Invalid Git repository URL.")

    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise SourceCheckoutError("Invalid Git repository URL.") from exc

    if parsed.scheme not in {"https", "http", "ssh", "git"}:
        raise SourceCheckoutError("Unsupported Git repository URL scheme.")

    if (
        not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or not parsed.path
    ):
        raise SourceCheckoutError("Invalid Git repository URL.")

    return url


def validate_svn_url(url: str) -> str:
    """Validate a remote SVN repository URL before invoking SVN."""
    from urllib.parse import urlsplit

    if not isinstance(url, str) or not url or len(url) > 2048:
        raise SourceCheckoutError("Invalid SVN repository URL.")

    if any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise SourceCheckoutError("Invalid SVN repository URL.")

    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise SourceCheckoutError("Invalid SVN repository URL.") from exc

    if parsed.scheme not in {"https", "http", "svn"}:
        raise SourceCheckoutError("Unsupported SVN repository URL scheme.")

    if (
        not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or not parsed.path
    ):
        raise SourceCheckoutError("Invalid SVN repository URL.")

    return url


def checkout_svn(
    source: SourceInfo,
    *,
    source_dir: Path | None = None,
    timeout_seconds: int = 300,
    command_runner=None,
) -> Path:
    """Create a managed SVN checkout without replacing existing sources."""

    if command_runner is not None and not callable(command_runner):
        raise SourceCheckoutError('Invalid checkout command runner.')
    import shutil
    import subprocess
    import tempfile

    if source.source_type != SourceType.SVN:
        raise SourceCheckoutError("Source is not an SVN repository.")

    repository_url = validate_svn_url(source.url)
    if source_dir is None:
        source_dir = SOURCE_DIR

    destination = managed_checkout_path(source, source_dir=source_dir)

    if destination.exists() or destination.is_symlink():
        raise SourceCheckoutError(
            f"Checkout destination already exists: {destination}"
        )

    if (
        not isinstance(timeout_seconds, int)
        or isinstance(timeout_seconds, bool)
        or timeout_seconds <= 0
    ):
        raise SourceCheckoutError("Invalid checkout timeout.")

    revision = source.revision

    if revision is not None:
        if (
            not isinstance(revision, str)
            or not revision.isascii()
            or not revision.isdecimal()
            or len(revision) > 12
        ):
            raise SourceCheckoutError(
                "SVN revision must be a numeric revision."
            )

    if not shutil.which("svn"):
        raise SourceCheckoutError("SVN is not installed.")

    destination.parent.mkdir(parents=True, exist_ok=True)

    staging = Path(
        tempfile.mkdtemp(
            prefix=f".{source.id}-svn-checkout-",
            dir=destination.parent,
        )
    )

    try:
        command = [
            "svn",
            "--non-interactive",
            "--no-auth-cache",
            "checkout",
        ]

        if revision is not None:
            command.extend(["--revision", revision])

        command.extend([
            repository_url,
            str(staging),
        ])

        try:
            result = _run_checkout_command(command_runner, 
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceCheckoutError(
                f"SVN checkout could not be completed: {exc}"
            ) from exc

        if result.returncode != 0:
            raise SourceCheckoutError(
                result.stderr.strip() or "SVN checkout failed."
            )

        publish_checkout_exclusive(staging, destination)
        return destination

    finally:
        if staging.exists():
            shutil.rmtree(staging)


def _run_checkout_command(command_runner, command, **kwargs):
    """Preserve the subprocess contract for checkout commands."""
    import subprocess

    if command_runner is None:
        return subprocess.run(command, **kwargs)

    if not callable(command_runner):
        raise SourceCheckoutError(
            "Invalid checkout command runner."
        )

    return command_runner(command, **kwargs)
