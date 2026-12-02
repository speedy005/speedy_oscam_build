from pathlib import Path

import pytest

from app.api.schemas.source import SourceInfo, SourceType
from app.services.source_manager import operations
from app.services.source_manager.checkout import SourceCheckoutError
from app.services.source_manager.registry import SourceRegistryError


@pytest.mark.parametrize("source_type", [SourceType.GIT, SourceType.SVN])
def test_checkout_registered_source_success(tmp_path, monkeypatch, source_type):
    source = SourceInfo(
        id="oscam-test",
        name="oscam-test",
        source_type=source_type,
        url="https://example.org/oscam",
    )
    destination = tmp_path / "oscam-test"
    destination.mkdir()

    calls = []

    monkeypatch.setattr(operations, "get_source", lambda source_id: source)

    def fake_checkout(selected):
        calls.append(("checkout", selected.id))
        return destination

    monkeypatch.setattr(
        operations,
        "checkout_git" if source_type == SourceType.GIT else "checkout_svn",
        fake_checkout,
    )

    def fake_record(source_id, path):
        calls.append(("record", source_id, path))
        return source.model_copy(
            update={"checkout_path": str(path), "status": "ready"}
        )

    monkeypatch.setattr(operations, "record_source_checkout", fake_record)

    result = operations.checkout_registered_source(source.id)

    assert result.status == "ready"
    assert result.checkout_path == str(destination)
    assert calls == [
        ("checkout", source.id),
        ("record", source.id, destination),
    ]


def test_checkout_registered_source_rejects_existing(monkeypatch):
    source = SourceInfo(
        id="oscam-existing",
        name="oscam-existing",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path="/managed/oscam-existing",
        status="ready",
    )

    monkeypatch.setattr(operations, "get_source", lambda source_id: source)

    def unexpected_checkout(source):
        raise AssertionError("Checkout must not start")

    monkeypatch.setattr(operations, "checkout_git", unexpected_checkout)

    with pytest.raises(SourceCheckoutError, match="bereits"):
        operations.checkout_registered_source(source.id)


def test_checkout_registered_source_preserves_files_on_registry_error(
    tmp_path, monkeypatch
):
    source = SourceInfo(
        id="oscam-registry-failure",
        name="oscam-registry-failure",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
    )
    destination = tmp_path / source.id
    destination.mkdir()
    (destination / "important.txt").write_text("keep me")

    monkeypatch.setattr(operations, "get_source", lambda source_id: source)
    monkeypatch.setattr(
        operations, "checkout_git", lambda selected: destination
    )

    def failed_record(source_id, path):
        raise SourceRegistryError("simulated write failure")

    monkeypatch.setattr(operations, "record_source_checkout", failed_record)

    with pytest.raises(SourceRegistryError, match="Registry konnte nicht"):
        operations.checkout_registered_source(source.id)

    assert (destination / "important.txt").read_text() == "keep me"


def test_checkout_rejects_concurrent_request_and_releases_lock(
    tmp_path, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    source = SourceInfo(
        id="oscam-concurrent",
        name="oscam-concurrent",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
    )

    destination = tmp_path / source.id
    destination.mkdir()

    checkout_started = Event()
    allow_checkout_to_finish = Event()
    calls = []

    monkeypatch.setattr(operations, "get_source", lambda source_id: source)

    def simulated_checkout(selected):
        calls.append(selected.id)
        checkout_started.set()
        if not allow_checkout_to_finish.wait(timeout=5):
            raise AssertionError("Checkout test timed out")
        return destination

    monkeypatch.setattr(operations, "checkout_git", simulated_checkout)

    monkeypatch.setattr(
        operations,
        "record_source_checkout",
        lambda source_id, path: source.model_copy(
            update={"checkout_path": str(path), "status": "ready"}
        ),
    )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(
            operations.checkout_registered_source, source.id
        )

        try:
            assert checkout_started.wait(timeout=5)

            with pytest.raises(
                SourceCheckoutError,
                match="Checkout läuft bereits",
            ):
                operations.checkout_registered_source(source.id)
        finally:
            allow_checkout_to_finish.set()

        result = first.result(timeout=5)

    assert result.status == "ready"
    assert calls == [source.id]

    # Nach Abschluss darf eine neue Operation die Sperre wieder erwerben.
    second = operations.checkout_registered_source(source.id)

    assert second.status == "ready"
    assert calls == [source.id, source.id]


def test_checkout_cannot_repeat_after_registry_becomes_ready(
    tmp_path, monkeypatch
):
    source = SourceInfo(
        id="oscam-once",
        name="oscam-once",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
    )

    destination = tmp_path / source.id
    destination.mkdir()

    registry_state = {"source": source}
    checkout_calls = []

    monkeypatch.setattr(
        operations,
        "get_source",
        lambda source_id: registry_state["source"],
    )

    def simulated_checkout(selected):
        checkout_calls.append(selected.id)
        return destination

    monkeypatch.setattr(operations, "checkout_git", simulated_checkout)

    def simulated_record(source_id, path):
        updated = registry_state["source"].model_copy(
            update={
                "checkout_path": str(path),
                "status": "ready",
            }
        )
        registry_state["source"] = updated
        return updated

    monkeypatch.setattr(
        operations,
        "record_source_checkout",
        simulated_record,
    )

    first = operations.checkout_registered_source(source.id)

    assert first.status == "ready"
    assert first.checkout_path == str(destination)

    with pytest.raises(SourceCheckoutError, match="bereits"):
        operations.checkout_registered_source(source.id)

    assert checkout_calls == [source.id]


def test_checkout_service_rejects_lock_held_by_another_process(
    tmp_path, monkeypatch
):
    import subprocess
    import sys

    from app.services.source_manager.locking import managed_checkout_lock

    source = SourceInfo(
        id="oscam-process-lock",
        name="oscam-process-lock",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
    )

    checkout_calls = []

    monkeypatch.setattr(
        operations,
        "get_source",
        lambda source_id: source,
    )

    def simulated_checkout(selected):
        checkout_calls.append(selected.id)
        return tmp_path / selected.id

    monkeypatch.setattr(
        operations,
        "checkout_git",
        simulated_checkout,
    )

    child_code = """
import sys
from pathlib import Path
from app.services.source_manager.locking import managed_checkout_lock

with managed_checkout_lock(source_dir=Path(sys.argv[1])):
    print("LOCKED", flush=True)
    sys.stdin.readline()
"""

    # Der echte Service verwendet SOURCE_DIR. Für den Test
    # leiten wir seine Dateisperre auf ein temporäres Verzeichnis um.
    original_lock = managed_checkout_lock

    def isolated_lock():
        return original_lock(source_dir=tmp_path / "managed")

    monkeypatch.setattr(
        operations,
        "managed_checkout_lock",
        isolated_lock,
    )

    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            child_code,
            str(tmp_path / "managed"),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    try:
        assert process.stdout.readline().strip() == "LOCKED"

        with pytest.raises(
            SourceCheckoutError,
            match="Checkout läuft bereits",
        ):
            operations.checkout_registered_source(source.id)

        assert checkout_calls == []
    finally:
        process.communicate(input="\n", timeout=10)

    assert process.returncode == 0


def test_revision_switch_rejects_concurrent_checkout(
    tmp_path, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    source = SourceInfo(
        id="oscam-switch-locked",
        name="oscam-switch-locked",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
    )

    started = Event()
    release = Event()
    switch_calls = []

    monkeypatch.setattr(
        operations,
        "get_source",
        lambda source_id: source,
    )

    def blocked_checkout(selected):
        started.set()
        if not release.wait(timeout=5):
            raise AssertionError("Checkout test timed out")
        return tmp_path / selected.id

    monkeypatch.setattr(
        operations,
        "checkout_git",
        blocked_checkout,
    )

    monkeypatch.setattr(
        operations,
        "record_source_checkout",
        lambda source_id, path: source.model_copy(
            update={"checkout_path": str(path), "status": "ready"}
        ),
    )

    def simulated_switch(selected, revision):
        switch_calls.append(revision)
        return ("branch", "development")

    monkeypatch.setattr(
        operations,
        "switch_git_revision",
        simulated_switch,
    )

    monkeypatch.setattr(
        operations,
        "record_source_revision",
        lambda source_id, revision: source,
    )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(
            operations.checkout_registered_source,
            source.id,
        )

        try:
            assert started.wait(timeout=5)

            with pytest.raises(
                SourceCheckoutError,
                match="Checkout läuft bereits",
            ):
                operations.switch_registered_source_revision(
                    source.id,
                    "branch:development",
                )

            assert switch_calls == []
        finally:
            release.set()

        first.result(timeout=5)

    result = operations.switch_registered_source_revision(
        source.id,
        "branch:development",
    )

    assert result == ("branch", "development")
    assert switch_calls == ["branch:development"]


def test_revision_switch_rejects_external_process_lock(
    tmp_path, monkeypatch
):
    from app.services.source_manager.locking import managed_checkout_lock
    from app.services.source_manager import locking

    managed_dir = tmp_path / "managed"
    monkeypatch.setattr(
        locking, "SOURCE_DIR", managed_dir
    )

    source = SourceInfo(
        id="oscam-external-lock",
        name="oscam-external-lock",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
    )

    switch_calls = []

    monkeypatch.setattr(
        operations,
        "get_source",
        lambda source_id: source,
    )

    def simulated_switch(selected, revision):
        switch_calls.append(revision)
        return ("branch", "development")

    monkeypatch.setattr(
        operations,
        "switch_git_revision",
        simulated_switch,
    )

    monkeypatch.setattr(
        operations,
        "record_source_revision",
        lambda source_id, revision: source,
    )

    # Gleiche Dateisperre, aber außerhalb der Operations-Sperre.
    # Dies simuliert einen anderen Prozess, der den Lock hält.
    with managed_checkout_lock():
        with pytest.raises(
            SourceCheckoutError,
            match="Checkout läuft bereits",
        ):
            operations.switch_registered_source_revision(
                source.id,
                "branch:development",
            )

        assert switch_calls == []

    # Nach Freigabe muss der Revisionswechsel möglich sein.
    result = operations.switch_registered_source_revision(
        source.id,
        "branch:development",
    )

    assert result == ("branch", "development")
    assert switch_calls == ["branch:development"]


def test_revision_switch_reports_registry_failure_after_git_switch(
    monkeypatch,
):
    source = SourceInfo(
        id="oscam-registry-failure",
        name="oscam-registry-failure",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
    )

    calls = []

    monkeypatch.setattr(
        operations,
        "get_source",
        lambda source_id: source,
    )

    def simulated_switch(selected, revision):
        calls.append(("git", revision))
        return ("branch", "development")

    def failing_registry(source_id, revision):
        calls.append(("registry", revision))
        raise operations.SourceRegistryError("Schreibfehler im Test")

    monkeypatch.setattr(
        operations,
        "switch_git_revision",
        simulated_switch,
    )
    monkeypatch.setattr(
        operations,
        "record_source_revision",
        failing_registry,
    )

    with pytest.raises(
        operations.SourceRegistryError,
        match="Git-Zustand und Registry können abweichen",
    ):
        operations.switch_registered_source_revision(
            source.id,
            "branch:development",
        )

    assert calls == [
        ("git", "branch:development"),
        ("registry", "branch:development"),
    ]


def test_revision_switch_persists_selected_revision(
    tmp_path, monkeypatch
):
    from app.api.schemas.source import SourceCreate
    from app.services.source_manager import registry
    from app.services.source_manager import checkout as checkout_module
    from app.services.source_manager import locking

    registry_file = tmp_path / "sources.json"
    managed_dir = tmp_path / "managed"

    monkeypatch.setattr(registry, "REGISTRY_FILE", registry_file)
    monkeypatch.setattr(checkout_module, "SOURCE_DIR", managed_dir)
    monkeypatch.setattr(locking, "SOURCE_DIR", managed_dir)

    source = registry.register_source(
        SourceCreate(
            name="oscam_persist_test",
            source_type=SourceType.GIT,
            url="https://example.invalid/oscam.git",
        )
    )

    checkout_path = checkout_module.managed_checkout_path(source, source_dir=managed_dir)
    checkout_path.mkdir(parents=True)

    monkeypatch.setattr(
        "app.services.source_manager.revisions.get_git_head_commit",
        lambda path: "a" * 40,
    )

    registry.record_source_checkout(source.id, checkout_path)

    calls = []

    def simulated_switch(selected, revision):
        calls.append((selected.id, revision))
        return ("branch", "development")

    monkeypatch.setattr(
        operations,
        "switch_git_revision",
        simulated_switch,
    )

    monkeypatch.setattr(
        "app.services.source_manager.revisions.get_git_head_commit",
        lambda path: "b" * 40,
    )

    result = operations.switch_registered_source_revision(
        source.id,
        "branch:development",
    )

    assert result == ("branch", "development")
    assert calls == [(source.id, "branch:development")]

    persisted = registry.get_source(source.id)

    assert persisted.revision == "branch:development"
    assert registry.get_source(source.id).commit_hash == "b" * 40
    assert persisted.checkout_path == str(checkout_path)
    assert persisted.status == "ready"
    assert registry_file.is_file()
