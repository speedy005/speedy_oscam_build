"""Read-only simulation of persistent rollback movements."""

from dataclasses import dataclass

from installer.restore_move_ledger import (
    RestoreMoveLedger,
    _validate_sequence,
)

from installer.restore_move_recovery import (
    _identity,
    _validate_roots,
    _validate_move,
)

from installer.restore_mount_guard import (
    require_unmounted_exchange,
)


class RestoreSemanticPreflightError(RuntimeError):
    """Rollback simulation detected inconsistent evidence."""


@dataclass(frozen=True)
class SemanticPreflightResult:
    records: tuple
    root_identities: tuple
    path_identities: tuple
    simulated_moves: int
    pending_phase: str | None
    read_only: bool = True
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreSemanticPreflightError(message)


def verify_restore_semantic_preflight(
    ledger,
    target,
    incoming,
    rollback,
):
    """Simulate rollback without modifying persistent evidence."""

    _require(
        isinstance(ledger, RestoreMoveLedger),
        "Restore move ledger required.",
    )

    roots = (target, incoming, rollback)

    _validate_roots(roots)

    root_identities = tuple(
        _identity(root) for root in roots
    )

    for root in roots:
        _require(
            ledger.root != root
            and ledger.root not in root.parents
            and root not in ledger.root.parents,
            "Ledger overlaps exchange directories.",
        )

    records = tuple(ledger.records())

    pending, completed = _validate_sequence(records)

    paths = set()

    # Validate historical records as well as active moves.
    for record in records:
        source, destination, expected = _validate_move(
            (
                record["source"],
                record["destination"],
                tuple(record["identity"]),
            ),
            roots,
        )

        paths.update((source, destination))

    # Include unexpected rollback entries in the simulation.
    rollback_entries = tuple(sorted(rollback.iterdir()))

    paths.update(rollback_entries)

    initial = {}

    for path in sorted(paths):
        require_unmounted_exchange(
            path.parent, path.name
        )

        initial[path] = _identity(path)

    virtual = dict(initial)
    active = list(completed)
    simulated_moves = 0

    def reverse(move):
        nonlocal simulated_moves

        source, destination, expected = _validate_move(
            move, roots
        )

        _require(
            virtual[destination] == expected,
            "Simulated rollback identity mismatch.",
        )

        _require(
            virtual[source] is None,
            "Simulated rollback destination occupied.",
        )

        virtual[source] = expected
        virtual[destination] = None

        simulated_moves += 1

    pending_phase = None

    if pending is not None:
        pending_phase, move = pending

        source, destination, expected = _validate_move(
            move, roots
        )

        at_source = (
            virtual[source] == expected
            and virtual[destination] is None
        )

        at_destination = (
            virtual[destination] == expected
            and virtual[source] is None
        )

        _require(
            at_source or at_destination,
            "Ambiguous pending move identity.",
        )

        if pending_phase == "forward":
            if at_destination:
                active.append(move)

        elif pending_phase == "reverse":
            _require(
                bool(active) and active[-1] == move,
                "Invalid pending reverse sequence.",
            )

            if at_destination:
                reverse(move)

            active.pop()

        else:
            raise RestoreSemanticPreflightError(
                "Unsupported pending move phase."
            )

    # Reverse the complete remaining movement stack.
    for move in reversed(active):
        reverse(move)

    _require(
        all(
            identity is None
            for path, identity in virtual.items()
            if path.parent == rollback
        ),
        "Unexpected rollback entries would remain.",
    )

    # Revalidate the original filesystem evidence.
    _validate_roots(roots)

    _require(
        tuple(
            _identity(root) for root in roots
        ) == root_identities,
        "Exchange root identity changed.",
    )

    _require(
        tuple(sorted(rollback.iterdir()))
        == rollback_entries,
        "Rollback directory changed during simulation.",
    )

    for path, identity in initial.items():
        require_unmounted_exchange(
            path.parent, path.name
        )

        _require(
            _identity(path) == identity,
            "Exchange path changed during simulation.",
        )

    _require(
        tuple(ledger.records()) == records,
        "Move ledger changed during simulation.",
    )

    return SemanticPreflightResult(
        records=records,
        root_identities=root_identities,
        path_identities=tuple(sorted(initial.items())),
        simulated_moves=simulated_moves,
        pending_phase=pending_phase,
    )
