"""Durable exchange of a verified program and its staged replacement."""

from contextlib import ExitStack, contextmanager, suppress
from enum import Enum
import fcntl
import json
import os
from pathlib import Path
import stat
from uuid import uuid4

from installer.native_directory_exchange import rename_exchange as _rename_exchange
from installer.download_storage import _open_private_directory
from updater.update_transaction import _update_runtime_reservation


JOURNAL = ".speedy-program-exchange.json"


class ExchangeResult(str, Enum):
    UPDATED = "updated"
    ROLLED_BACK = "rolled_back"


class ProgramExchangeError(RuntimeError):
    """The program exchange could not proceed safely."""


def _identity(info):
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ProgramExchangeError("Private program directory required.")
    return [info.st_dev, info.st_ino]


def _observe(fd, names):
    return [_identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) for name in names]


def _observe_evidence(fd, names):
    observed = []
    for name in names:
        try:
            observed.extend(_observe(fd, [name]))
        except FileNotFoundError:
            observed.append(None)
    return observed


def _exchange_evidence(fd, names, expected):
    if _observe_evidence(fd, names) != expected:
        raise ProgramExchangeError("Installation evidence changed before exchange.")
    if None not in expected:
        _swap(fd, names, expected)
        return
    missing = expected.index(None)
    origin, destination = names[1 - missing], names[missing]
    from installer.native_directory_exchange import rename_noreplace

    rename_noreplace(fd, os.fsencode(origin), fd, os.fsencode(destination))
    os.fsync(fd)
    if _observe_evidence(fd, names) != expected[::-1]:
        raise ProgramExchangeError("Installation evidence exchange identity mismatch.")


def _load(fd):
    try:
        source = os.open(JOURNAL, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return None
    with os.fdopen(source, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or not 0 < info.st_size <= 4096
        ):
            raise ProgramExchangeError("Unsafe exchange journal.")
        return json.loads(stream.read(4097))


def _publish(fd, document):
    temporary = f".speedy-exchange-{uuid4().hex}.tmp"
    out = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
    try:
        with os.fdopen(out, "w", encoding="ascii") as stream:
            json.dump(document, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.rename(temporary, JOURNAL, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=fd)
    os.fsync(fd)


def _swap(fd, names, expected):
    if _observe(fd, names) != expected:
        raise ProgramExchangeError("Program directory identity changed.")
    first, second = map(os.fsencode, names)
    _rename_exchange(fd, first, fd, second)
    os.fsync(fd)
    if _observe(fd, names) != expected[::-1]:
        raise ProgramExchangeError("Exchange identity mismatch.")


def _durable_tree(root):
    """Flush staging data before publishing a journal that names it."""
    for directory, _, files in os.walk(root, topdown=False, followlinks=False):
        for name in files:
            path = Path(directory) / name
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                continue
            if not stat.S_ISREG(mode):
                raise ProgramExchangeError("Unexpected staged file type.")
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def _lock_exchange_parent(program, incoming, runtime):
    if not all(isinstance(path, Path) and path.is_absolute() for path in (program, incoming, runtime)):
        raise ProgramExchangeError("Absolute update paths required.")
    parent = program.parent
    if (
        ".." in program.parts or ".." in incoming.parts
        or incoming.parent != parent or program == incoming
        or runtime.resolve(strict=True) != runtime
        or runtime.is_relative_to(parent) or parent.is_relative_to(runtime)
    ):
        raise ProgramExchangeError("Separate runtime and sibling program directories required.")
    fd = _open_private_directory(parent)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _document(fd, names, runtime, evidence=()):
    parent = _identity(os.fstat(fd))
    original = _observe(fd, names)
    if original[0] == original[1] or any(value[0] != parent[0] for value in original):
        raise ProgramExchangeError("Exchange requires distinct directories on the same filesystem.")
    result = {
        "schema": 1, "parent": parent, "names": names, "original": original,
        "runtime": _identity(runtime.stat()),
    }
    if evidence:
        result["evidence"] = [
            {"paths": [str(path) for path in pair], "parent": _identity(os.fstat(directory)),
             "original": _observe_evidence(directory, [path.name for path in pair])}
            for pair, directory in evidence
        ]
    return result


@contextmanager
def _open_evidence(pairs):
    with ExitStack() as stack:
        opened = []
        seen = set()
        for pair in pairs:
            first, second = pair
            if (
                not all(isinstance(path, Path) and path.is_absolute() and ".." not in path.parts
                        for path in pair)
                or first.parent != second.parent or first == second
                or any(path in seen for path in pair)
            ):
                raise ProgramExchangeError("Invalid installation evidence directories.")
            seen.update(pair)
            fd = _open_private_directory(first.parent)
            stack.callback(os.close, fd)
            opened.append((pair, fd))
        yield tuple(opened)


def _require_evidence_paths(evidence):
    for pair, directory in evidence:
        if _identity(pair[0].parent.lstat()) != _identity(os.fstat(directory)):
            raise ProgramExchangeError("Installation evidence parent changed.")


def _expected_after(journal):
    expected = {**journal, "original": journal["original"][::-1]}
    if "evidence" in journal:
        expected["evidence"] = [
            {**entry, "original": entry["original"][::-1]} for entry in journal["evidence"]
        ]
    return expected


def _require_parent_path(fd, program):
    if _identity(program.parent.lstat()) != _identity(os.fstat(fd)):
        raise ProgramExchangeError("Exchange parent changed.")


def _recover(fd, names, runtime, verify_original, program, evidence=()):
    journal = _load(fd)
    if journal is None:
        return None
    _require_parent_path(fd, program)
    _require_evidence_paths(evidence)
    observed = _document(fd, names, runtime, evidence)
    reversed_state = _expected_after(observed)
    if (
        {key: value for key, value in journal.items() if key not in {"original", "evidence"}}
        != {key: value for key, value in observed.items() if key not in {"original", "evidence"}}
        or journal["original"] not in (observed["original"], reversed_state["original"])
        or len(journal.get("evidence", ())) != len(evidence)
        or any(entry not in (current, reversed_entry) for entry, current, reversed_entry in zip(
            journal.get("evidence", ()), observed.get("evidence", ()), reversed_state.get("evidence", ())
        ))
    ):
        raise ProgramExchangeError("Unknown exchange state. Recovery journal retained.")
    for (pair, directory), original, current in reversed(tuple(zip(
        evidence, journal.get("evidence", ()), observed.get("evidence", ())
    ))):
        if original != current:
            _exchange_evidence(directory, [path.name for path in pair], current["original"])
    if journal["original"] != observed["original"]:
        _swap(fd, names, observed["original"])
    if verify_original(program) is not True:
        raise ProgramExchangeError("Rollback verification failed. Recovery journal retained.")
    if _document(fd, names, runtime, evidence) != journal or _load(fd) != journal:
        raise ProgramExchangeError("Rollback evidence changed.")
    os.unlink(JOURNAL, dir_fd=fd)
    os.fsync(fd)
    return ExchangeResult.ROLLED_BACK


def recover_program_update(program, incoming, runtime, *, verify_original, reservation=None):
    """Restore the old tree after a process died during validation."""
    with (
        _lock_exchange_parent(program, incoming, runtime) as fd,
        _update_runtime_reservation(runtime, reservation),
    ):
        return _recover(fd, [program.name, incoming.name], runtime, verify_original, program)


def exchange_program_update(
    program, incoming, runtime, *, verify_original, verify_target, start_target,
    stop_target, reservation=None, on_rollback=None, verify_started=None,
    prepare_exchange=None, authorize_handoff=None, evidence_pairs=(),
):
    """Exchange and verify the target while retaining the transaction lock.

    A managed readiness trial takes and releases its own runtime lock.
    Its stop function must return only after the probe has been reaped.
    """
    if authorize_handoff is not None and (reservation is not None or verify_started is None):
        raise ProgramExchangeError("A managed trial requires owned runtime and final verification.")

    names = [program.name, incoming.name]
    verify_commit = verify_target if verify_started is None else verify_started

    def rollback(fd, error):
        result = _recover(fd, names, runtime, verify_original, program, evidence)
        if on_rollback is not None:
            on_rollback(error)
        return result

    def start():
        if start_target(program) is not True:
            raise ProgramExchangeError("Updated program did not become ready.")

    def verify_commit_state(fd, owner, journal):
        _require_parent_path(fd, program)
        if verify_commit(program) is not True:
            raise ProgramExchangeError("Updated program changed during startup.")
        _require_evidence_paths(evidence)
        expected = _expected_after(journal)
        if _document(fd, names, runtime, evidence) != expected or _load(fd) != journal:
            raise ProgramExchangeError("Exchange evidence changed.")
        owner.verify(runtime)

    def commit(fd):
        os.unlink(JOURNAL, dir_fd=fd)
        os.fsync(fd)
        return ExchangeResult.UPDATED

    with _lock_exchange_parent(program, incoming, runtime) as fd, ExitStack() as controls:
        with _update_runtime_reservation(runtime, reservation) as owner:
            _require_parent_path(fd, program)
            if _load(fd) is not None:
                evidence = controls.enter_context(_open_evidence(evidence_pairs))
                return _recover(fd, names, runtime, verify_original, program, evidence)
            if prepare_exchange is not None:
                prepare_exchange(owner)
            evidence = controls.enter_context(_open_evidence(evidence_pairs))
            journal = _document(fd, names, runtime, evidence)
            if verify_original(program) is not True or verify_target(incoming) is not True:
                raise ProgramExchangeError("Program verification failed before exchange.")
            _durable_tree(incoming)
            for (pair, _), entry in zip(evidence, journal.get("evidence", ())):
                if (
                    entry["original"][1] is None
                    or entry["original"][0] == entry["original"][1]
                    or any(item is not None and item[0] != entry["parent"][0]
                           for item in entry["original"])
                ):
                    raise ProgramExchangeError("Invalid installation evidence exchange identities.")
                _durable_tree(pair[1])
            _require_parent_path(fd, program)
            _require_evidence_paths(evidence)
            if _document(fd, names, runtime, evidence) != journal:
                raise ProgramExchangeError("Update directory changed during preparation.")
            owner.verify(runtime)
            _publish(fd, journal)
            attempted = False
            try:
                _swap(fd, names, journal["original"])
                for (pair, directory), entry in zip(evidence, journal.get("evidence", ())):
                    _exchange_evidence(directory, [path.name for path in pair], entry["original"])
                if verify_original(incoming) is not True:
                    raise ProgramExchangeError("Exchanged program integrity check failed.")
                if authorize_handoff is None:
                    if verify_target(program) is not True:
                        raise ProgramExchangeError("Updated program integrity check failed.")
                    attempted = True
                    start()
                    verify_commit_state(fd, owner, journal)
                else:
                    if authorize_handoff(program) is not True:
                        raise ProgramExchangeError("Verified target authorization required before handoff.")
                    owner.verify(runtime)
            except Exception as error:
                if attempted:
                    stop_target()
                return rollback(fd, error)
            if authorize_handoff is None:
                return commit(fd)

        # Retain the exchange lock and on-disk journal during the unlocked trial.
        # If stopping or reacquiring fails, recovery evidence stays intact.
        error = None
        try:
            _require_parent_path(fd, program)
            start()
        except Exception as failure:
            error = failure
        finally:
            stop_target()
        with _update_runtime_reservation(runtime, None) as owner:
            if error is not None:
                return rollback(fd, error)
            try:
                verify_commit_state(fd, owner, journal)
            except Exception as failure:
                return rollback(fd, failure)
            return commit(fd)
