"""Persistent restore recovery journal.

Journal operations must run under exclusive runtime ownership.
No production restoration is authorized by this module.
"""

from dataclasses import dataclass, replace
import hashlib
import json
import os
import re
import secrets
import stat

from app.core.restore_guard import RESTORE_JOURNAL
from installer.download_storage import _open_private_directory


MAX_JOURNAL_BYTES = 16384

TRANSITIONS = {
    "prepared": {"applying", "rolling_back", "aborted"},
    "applying": {"verifying", "rolling_back"},
    "verifying": {"committed", "rolling_back"},
    "rolling_back": {"rolled_back"},
    "committed": set(),
    "rolled_back": set(),
    "aborted": set(),
}


class RestoreJournalError(ValueError):
    """Invalid or unavailable restore journal."""


@dataclass(frozen=True)
class RestoreJournal:
    transaction_id: str
    current_sha256: str
    restored_sha256: str
    state: str = "prepared"
    revision: int = 0
    binding_sha256: str | None = None
    abort_evidence_sha256: str | None = None


def _require(condition, message):
    if not condition:
        raise RestoreJournalError(message)


def _canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def _validate(journal):
    _require(
        isinstance(journal, RestoreJournal),
        "Invalid restore journal.",
    )

    _require(
        isinstance(journal.transaction_id, str)
        and re.fullmatch(
            r"[0-9a-f]{32}", journal.transaction_id
        ) is not None,
        "Invalid restore transaction identifier.",
    )

    for digest in (
        journal.current_sha256,
        journal.restored_sha256,
    ):
        _require(
            isinstance(digest, str)
            and re.fullmatch(
                r"[0-9a-f]{64}", digest
            ) is not None,
            "Invalid restore digest.",
        )

    if journal.binding_sha256 is not None:
        _require(
            isinstance(journal.binding_sha256, str)
            and re.fullmatch(
                r"[0-9a-f]{64}",
                journal.binding_sha256,
            ) is not None
            and journal.state not in {"prepared", "aborted"},
            "Invalid journal binding digest.",
        )

    if journal.abort_evidence_sha256 is not None:
        _require(
            journal.state == "aborted"
            and isinstance(
                journal.abort_evidence_sha256, str
            )
            and re.fullmatch(
                r"[0-9a-f]{64}",
                journal.abort_evidence_sha256,
            ) is not None,
            "Invalid abort evidence digest.",
        )

    revisions = {
        "prepared": {0},
        "aborted": {1},
        "applying": {1},
        "verifying": {2},
        "committed": {3},
        "rolling_back": {1, 2, 3},
        "rolled_back": {2, 3, 4},
    }

    _require(
        isinstance(journal.state, str)
        and journal.state in revisions
        and type(journal.revision) is int
        and journal.revision in revisions[journal.state],
        "Invalid restore journal state.",
    )


def encode_restore_journal(journal):
    _validate(journal)

    document = {
        "schema": 1,
        "transaction_id": journal.transaction_id,
        "current_sha256": journal.current_sha256,
        "restored_sha256": journal.restored_sha256,
        "state": journal.state,
        "revision": journal.revision,
    }

    if journal.binding_sha256 is not None:
        document["schema"] = 2
        document["binding_sha256"] = (
            journal.binding_sha256
        )

    if journal.abort_evidence_sha256 is not None:
        document["schema"] = 3
        document["abort_evidence_sha256"] = (
            journal.abort_evidence_sha256
        )

    return _canonical({
        "document": document,
        "sha256": hashlib.sha256(
            _canonical(document)
        ).hexdigest(),
    }) + b"\n"


def decode_restore_journal(raw):
    _require(
        isinstance(raw, bytes)
        and 0 < len(raw) <= MAX_JOURNAL_BYTES,
        "Invalid restore journal size.",
    )

    try:
        envelope = json.loads(raw.decode("ascii"))
        document = dict(envelope["document"])

        _require(
            type(document.pop("schema")) is int,
            "Invalid restore journal schema.",
        )

        journal = RestoreJournal(**document)

        _require(
            encode_restore_journal(journal) == raw,
            "Restore journal integrity mismatch.",
        )

        return journal

    except RestoreJournalError:
        raise

    except (
        ValueError,
        TypeError,
        KeyError,
        UnicodeError,
        RecursionError,
    ) as exc:
        raise RestoreJournalError(
            "Invalid restore journal encoding."
        ) from exc


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _read(directory):
    try:
        descriptor = os.open(
            RESTORE_JOURNAL,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

    except FileNotFoundError:
        return None

    try:
        before = os.fstat(descriptor)

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == os.geteuid()
            and before.st_nlink == 1
            and stat.S_IMODE(before.st_mode) == 0o600
            and 0 < before.st_size <= MAX_JOURNAL_BYTES,
            "Unsafe restore journal.",
        )

        chunks = []
        total = 0

        while True:
            chunk = os.read(descriptor, 4096)

            if not chunk:
                break

            total += len(chunk)

            _require(
                total <= MAX_JOURNAL_BYTES,
                "Restore journal size exceeded.",
            )

            chunks.append(chunk)

        after = os.fstat(descriptor)

        current = os.stat(
            RESTORE_JOURNAL,
            dir_fd=directory,
            follow_symlinks=False,
        )

        _require(
            total == before.st_size
            and _identity(before) == _identity(after)
            and _identity(before) == _identity(current),
            "Restore journal changed.",
        )

        return decode_restore_journal(b"".join(chunks))

    finally:
        os.close(descriptor)


def inspect_restore_journal(runtime_root):
    directory = _open_private_directory(runtime_root)

    try:
        return _read(directory)

    finally:
        os.close(directory)


def _persist(directory, journal, expected):
    raw = encode_restore_journal(journal)

    _require(
        _read(directory) == expected,
        "Restore journal state changed.",
    )

    temporary = (
        ".restore-journal-"
        + secrets.token_hex(16)
        + ".tmp"
    )

    descriptor = os.open(
        temporary,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )

    try:
        with os.fdopen(descriptor, "wb") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())

        _require(
            _read(directory) == expected,
            "Restore journal changed before publication.",
        )

        if expected is None:
            os.link(
                temporary,
                RESTORE_JOURNAL,
                src_dir_fd=directory,
                dst_dir_fd=directory,
                follow_symlinks=False,
            )

            os.unlink(
                temporary,
                dir_fd=directory,
            )

        else:
            os.replace(
                temporary,
                RESTORE_JOURNAL,
                src_dir_fd=directory,
                dst_dir_fd=directory,
            )

        os.fsync(directory)

        _require(
            _read(directory) == journal,
            "Restore journal readback failed.",
        )

    finally:
        try:
            os.unlink(
                temporary,
                dir_fd=directory,
            )
        except FileNotFoundError:
            pass


def create_restore_journal(
    runtime_root,
    current_sha256,
    restored_sha256,
):
    journal = RestoreJournal(
        transaction_id=secrets.token_hex(16),
        current_sha256=current_sha256,
        restored_sha256=restored_sha256,
    )

    directory = _open_private_directory(runtime_root)

    try:
        _persist(directory, journal, None)
        return journal

    finally:
        os.close(directory)


def advance_restore_journal(
    runtime_root,
    expected,
    target,
    *,
    binding_sha256=None,
    abort_evidence_sha256=None,
):
    _validate(expected)

    if abort_evidence_sha256 is not None:
        _require(
            expected.state == "prepared"
            and target == "aborted"
            and expected.abort_evidence_sha256 is None,
            "Invalid abort evidence transition.",
        )

    if binding_sha256 is not None:
        _require(
            expected.state == "prepared"
            and target == "applying"
            and expected.binding_sha256 is None,
            "Journal binding cannot be replaced.",
        )

    _require(
        isinstance(target, str)
        and target in TRANSITIONS[expected.state],
        "Invalid restore journal transition.",
    )

    updated = replace(
        expected,
        state=target,
        revision=expected.revision + 1,
        abort_evidence_sha256=(
            expected.abort_evidence_sha256
            if abort_evidence_sha256 is None
            else abort_evidence_sha256
        ),
        binding_sha256=(
            expected.binding_sha256
            if binding_sha256 is None
            else binding_sha256
        ),
    )

    directory = _open_private_directory(runtime_root)

    try:
        _persist(directory, updated, expected)
        return updated

    finally:
        os.close(directory)


# Journal removal deliberately remains unavailable.
# It will be integrated with verified commit and rollback.
