"""Canonical simulation-only update recovery journal."""

from dataclasses import asdict, dataclass, replace
from types import MappingProxyType
import hashlib
import json
import re

from installer.installation_transaction import (
    _unique_object,
)

from updater.update_recovery_binding import (
    reverify_update_recovery_binding,
)

from updater.release_exchange_plan import (
    verify_release_exchange_plan,
)


JOURNAL_NAME = ".update-recovery.json"
MAX_JOURNAL_BYTES = 16384
SCHEMA_VERSION = 1
IDENTITY_SCHEMA_VERSION = 2

TRANSITIONS = MappingProxyType({
    "prepared": frozenset({
        "startup_blocked", "aborted",
    }),
    "startup_blocked": frozenset({
        "exchange_started", "recovery_required",
    }),
    "exchange_started": frozenset({
        "exchange_verified", "recovery_required",
    }),
    "exchange_verified": frozenset({
        "completed", "recovery_required",
    }),
    "recovery_required": frozenset({
        "rollback_started",
    }),
    "rollback_started": frozenset({
        "rollback_verified", "recovery_required",
    }),
    "rollback_verified": frozenset({
        "rolled_back", "recovery_required",
    }),
    "completed": frozenset(),
    "rolled_back": frozenset(),
    "aborted": frozenset(),
})

TERMINAL_STATES = frozenset({
    "completed", "rolled_back", "aborted",
})

MAX_REVISION = 1024

ID_PATTERN = re.compile(r"[0-9a-f]{32}")
DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")


class UpdateRecoveryJournalError(ValueError):
    """Invalid update recovery journal or transition."""


@dataclass(frozen=True)
class UpdateRecoveryJournal:
    transaction_id: str
    journal_sha256: str
    preparation_sha256: str
    exchange_plan_sha256: str
    state: str = "prepared"
    revision: int = 0
    history: tuple[str, ...] = ("prepared",)
    schema: int = SCHEMA_VERSION
    simulation_only: bool = True
    evidence_only: bool = True
    backup_reverified: bool = False
    runtime_reserved: bool = False
    startup_block_performed: bool = False
    exchange_performed: bool = False
    rollback_performed: bool = False
    recovery_authorized: bool = False
    startup_authorized: bool = False
    update_authorized: bool = False
    production_authorized: bool = False
    directory_identity_sha256: str = ""


def _require(condition, message):
    if not condition:
        raise UpdateRecoveryJournalError(message)


def _canonical(document):
    return (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii") + b"\n"
    )


def _digest(document):
    return hashlib.sha256(
        _canonical(document)
    ).hexdigest()


def validate_journal(journal):
    _require(
        type(journal) is UpdateRecoveryJournal,
        "Update recovery journal required.",
    )

    _require(
        type(journal.schema) is int
        and journal.schema in (
            SCHEMA_VERSION,
            IDENTITY_SCHEMA_VERSION,
        ),
        "Unsupported recovery schema.",
    )

    _require(
        type(journal.transaction_id) is str
        and ID_PATTERN.fullmatch(
            journal.transaction_id
        ) is not None
        and journal.transaction_id != "0" * 32,
        "Invalid recovery transaction identity.",
    )

    if journal.schema == SCHEMA_VERSION:
        _require(
            type(journal.directory_identity_sha256) is str
            and journal.directory_identity_sha256 == "",
            "Legacy journal cannot contain identity binding.",
        )

    else:
        _require(
            type(journal.directory_identity_sha256) is str
            and DIGEST_PATTERN.fullmatch(
                journal.directory_identity_sha256
            ) is not None
            and journal.directory_identity_sha256 != "0" * 64,
            "Persistent directory identity digest required.",
        )

    for digest in (
        journal.journal_sha256,
        journal.preparation_sha256,
        journal.exchange_plan_sha256,
    ):
        _require(
            type(digest) is str
            and DIGEST_PATTERN.fullmatch(digest)
                is not None
            and digest != "0" * 64,
            "Invalid recovery binding digest.",
        )

    _require(
        type(journal.state) is str
        and journal.state in TRANSITIONS,
        "Unknown recovery state.",
    )

    _require(
        type(journal.revision) is int
        and 0 <= journal.revision <= MAX_REVISION,
        "Invalid recovery revision.",
    )

    _require(
        type(journal.history) is tuple
        and len(journal.history)
            == journal.revision + 1
        and journal.history[0] == "prepared"
        and journal.history[-1] == journal.state,
        "Invalid recovery history.",
    )

    for state in journal.history:
        _require(
            type(state) is str
            and state in TRANSITIONS,
            "Unknown historical recovery state.",
        )

    for previous, current in zip(
        journal.history, journal.history[1:]
    ):
        _require(
            (current in TRANSITIONS[previous]) or (journal.schema == IDENTITY_SCHEMA_VERSION and (previous) == 'prepared' and (current) == 'recovery_required'),
            "Invalid historical recovery transition.",
        )

    _require(
        journal.simulation_only is True
        and journal.evidence_only is True,
        "Simulation-only evidence required.",
    )

    for name in (
        "backup_reverified",
        "runtime_reserved",
        "startup_block_performed",
        "exchange_performed",
        "rollback_performed",
        "recovery_authorized",
        "startup_authorized",
        "update_authorized",
        "production_authorized",
    ):
        _require(
            getattr(journal, name) is False,
            "Unsupported recovery authorization.",
        )

    return journal


def encode_journal(journal):
    validate_journal(journal)

    payload = asdict(journal)

    if journal.schema == SCHEMA_VERSION:
        payload.pop("directory_identity_sha256")

    raw = _canonical({
        "journal": payload,
        "sha256": _digest(payload),
    })

    _require(
        len(raw) <= MAX_JOURNAL_BYTES,
        "Recovery journal size exceeded.",
    )

    return raw


def decode_journal(raw):
    _require(
        type(raw) is bytes
        and 0 < len(raw) <= MAX_JOURNAL_BYTES,
        "Invalid recovery journal size.",
    )

    try:
        envelope = json.loads(
            raw.decode("ascii"),
            object_pairs_hook=_unique_object,
        )

        _require(
            type(envelope) is dict
            and set(envelope) == {
                "journal", "sha256",
            },
            "Invalid recovery journal envelope.",
        )

        payload = envelope["journal"]

        _require(
            type(payload) is dict
            and type(envelope["sha256"]) is str
            and envelope["sha256"] == _digest(payload),
            "Recovery journal checksum mismatch.",
        )

        values = dict(payload)

        _require(
            type(values.get("history")) is list,
            "Invalid serialized recovery history.",
        )

        values["history"] = tuple(values["history"])

        journal = UpdateRecoveryJournal(**values)

        _require(
            encode_journal(journal) == raw,
            "Noncanonical recovery journal.",
        )

        return journal

    except UpdateRecoveryJournalError:
        raise

    except (
        ValueError, TypeError, UnicodeError,
        RecursionError, KeyError,
    ) as exc:
        raise UpdateRecoveryJournalError(
            "Recovery journal parsing failed."
        ) from exc


def create_recovery_journal(
    control_root,
    binding,
    plan,
    installed_document,
    available_document,
    *,
    simulate=False,
):
    """Create in-memory evidence from verified preparation."""

    _require(
        simulate is True,
        "Explicit recovery simulation required.",
    )

    try:
        current = reverify_update_recovery_binding(
            control_root, binding
        )

        verified_plan = verify_release_exchange_plan(
            plan,
            current.record,
            installed_document,
            available_document,
        )

        _require(
            verified_plan.transaction_id
                == current.transaction_id
            and verified_plan.preparation_sha256
                == current.preparation_sha256,
            "Recovery exchange plan mismatch.",
        )

        journal = UpdateRecoveryJournal(
            transaction_id=current.transaction_id,
            journal_sha256=current.journal_sha256,
            preparation_sha256=(
                current.preparation_sha256
            ),
            exchange_plan_sha256=_digest(
                asdict(verified_plan)
            ),
        )

        reverify_update_recovery_binding(
            control_root, current
        )

        encode_journal(journal)

        return journal

    except UpdateRecoveryJournalError:
        raise

    except (ValueError, TypeError, OSError) as exc:
        raise UpdateRecoveryJournalError(
            "Recovery journal preparation failed."
        ) from exc


def transition_journal(
    journal, target, *, simulate=False
):
    """Simulate a legal transition without filesystem changes."""

    _require(
        simulate is True,
        "Explicit recovery simulation required.",
    )

    encode_journal(journal)

    _require(
        type(target) is str
        and target in TRANSITIONS[journal.state],
        "Invalid recovery state transition.",
    )

    updated = replace(
        journal,
        state=target,
        revision=journal.revision + 1,
        history=journal.history + (target,),
    )

    encode_journal(updated)

    return updated


def require_recovery_execution(journal):
    """Production recovery remains unavailable."""

    raise UpdateRecoveryJournalError(
        "Production recovery execution unavailable."
    )



def create_conservative_recovery_journal(initial):
    """Record an unknown original transaction phase.

    No exchange or rollback operation is implied.
    """

    validate_journal(initial)

    _require(
        initial.schema == IDENTITY_SCHEMA_VERSION
        and initial.state == "prepared"
        and initial.revision == 0
        and initial.history == ("prepared",),
        "Initial schema 2 recovery journal required.",
    )

    result = replace(
        initial,
        state="recovery_required",
        revision=1,
        history=(
            "prepared",
            "recovery_required",
        ),
    )

    validate_journal(result)

    encode_journal(result)

    return result


def has_reconstructed_recovery_history(journal):
    """Identify conservative reconstruction history."""

    validate_journal(journal)

    return (
        journal.schema == IDENTITY_SCHEMA_VERSION
        and journal.history[:2] == (
            "prepared",
            "recovery_required",
        )
    )

def _encode_terminal_startup_receipt(
    journal,
    inventory_sha256,
):
    """Encode terminal rollback evidence.

    This receipt is evidence only and does not authorize startup.
    """

    import hashlib
    import json
    import re

    if type(journal) is not UpdateRecoveryJournal:
        raise ValueError(
            "Recovery journal required."
        )

    journal_document = encode_journal(journal)

    if (
        journal.schema != 2
        or journal.state != "rolled_back"
        or journal.history[-2:] != (
            "rollback_verified",
            "rolled_back",
        )
    ):
        raise ValueError(
            "Persistent terminal rollback required."
        )

    def require_digest(value):

        if (
            type(value) is not str
            or re.fullmatch(
                r"[0-9a-f]{64}",
                value,
            ) is None
            or value == "0" * 64
        ):
            raise ValueError(
                "Invalid terminal receipt digest."
            )

        return value

    payload = {
        "schema": 1,
        "transaction_id": journal.transaction_id,
        "state": journal.state,
        "revision": journal.revision,
        "terminal_journal_sha256": (
            hashlib.sha256(
                journal_document
            ).hexdigest()
        ),
        "preparation_sha256": require_digest(
            journal.preparation_sha256
        ),
        "directory_identity_sha256": require_digest(
            journal.directory_identity_sha256
        ),
        "inventory_sha256": require_digest(
            inventory_sha256
        ),
    }

    return (
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        + bytes([10])
    )


def _verify_terminal_startup_receipt(
    document,
    journal,
    inventory_sha256,
):
    """Verify exact canonical terminal receipt binding."""

    import hmac

    if type(document) is not bytes:
        raise ValueError(
            "Canonical receipt bytes required."
        )

    expected = _encode_terminal_startup_receipt(
        journal,
        inventory_sha256,
    )

    if not hmac.compare_digest(
        document,
        expected,
    ):
        raise ValueError(
            "Terminal startup receipt mismatch."
        )

    return expected


def _encode_terminal_authorization_record(
    journal,
    inventory_sha256,
    receipt_document,
):
    """Encode a canonical terminal authorization candidate.

    This record alone does not authorize production startup.
    """

    import hashlib
    import json

    from dataclasses import replace

    if type(journal) is not UpdateRecoveryJournal:
        raise ValueError("Recovery journal required.")

    verified_receipt = _verify_terminal_startup_receipt(
        receipt_document,
        journal,
        inventory_sha256,
    )

    terminal_document = encode_journal(journal)

    initial = replace(
        journal,
        state="prepared",
        revision=0,
        history=("prepared",),
    )

    anchor_document = encode_journal(initial)

    payload = {
        "schema": 1,
        "purpose": "terminal_rollback_authorization",
        "transaction_id": journal.transaction_id,
        "terminal_state": journal.state,
        "terminal_revision": journal.revision,
        "terminal_journal_sha256": hashlib.sha256(
            terminal_document
        ).hexdigest(),
        "transaction_anchor_sha256": hashlib.sha256(
            anchor_document
        ).hexdigest(),
        "startup_receipt_sha256": hashlib.sha256(
            verified_receipt
        ).hexdigest(),
        "preparation_sha256": journal.preparation_sha256,
        "directory_identity_sha256": (
            journal.directory_identity_sha256
        ),
        "inventory_sha256": inventory_sha256,
        "production_startup_authorized": False,
    }

    return (
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        + bytes([10])
    )


def _verify_terminal_authorization_record(
    document,
    journal,
    inventory_sha256,
    receipt_document,
):
    """Verify exact canonical authorization candidate binding."""

    import hmac

    if type(document) is not bytes:
        raise ValueError(
            "Canonical authorization bytes required."
        )

    expected = _encode_terminal_authorization_record(
        journal,
        inventory_sha256,
        receipt_document,
    )

    if not hmac.compare_digest(document, expected):
        raise ValueError(
            "Terminal authorization record mismatch."
        )

    return expected
