"""Offline tests for sequential patch application."""

import json
import subprocess

import pytest

from app.services.patch_manager.application import (
    PatchProcessResult,
    apply_patch_sequence,
)

from app.services.patch_manager.service import (
    PatchManagerError,
    discover_patches,
)


@pytest.fixture(autouse=True)
def prevent_real_processes(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real process execution forbidden.")

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )


@pytest.fixture
def environment(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    (workspace / "oscam.c").write_bytes(
        b"original\n"
    )

    patch_dir = tmp_path / "patches"
    patch_dir.mkdir()

    for name, old, new in [
        ("01.patch", "original", "first"),
        ("02.patch", "first", "second"),
        ("03.patch", "second", "third"),
    ]:
        data = (
            "--- a/oscam.c\n"
            "+++ b/oscam.c\n"
            "@@ -1 +1 @@\n"
            f"-{old}\n"
            f"+{new}\n"
        )

        (patch_dir / name).write_text(
            data, encoding="utf-8"
        )

    patches = discover_patches(patch_dir)

    return workspace, patches


def successful_runner(plan, dry_run, timeout):
    if not dry_run:
        content = {
            "01.patch": b"first\n",
            "02.patch": b"second\n",
            "03.patch": b"third\n",
        }

        (plan.workspace / "oscam.c").write_bytes(
            content[plan.name]
        )

    return PatchProcessResult(
        returncode=0,
        stdout=b"Simulated success",
    )


def test_successful_sequence(environment):
    workspace, patches = environment

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=successful_runner,
    )

    assert report.successful
    assert report.applied == 3
    assert report.failed == 0
    assert report.skipped == 0
    assert not report.published
    assert not report.rolled_back

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"original\n"


def test_execution_order(environment):
    workspace, patches = environment
    calls = []

    def runner(plan, dry_run, timeout):
        calls.append(
            (plan.name, dry_run)
        )

        return successful_runner(
            plan, dry_run, timeout
        )

    apply_patch_sequence(
        workspace, patches, runner=runner
    )

    assert calls == [
        ("01.patch", True),
        ("01.patch", False),
        ("02.patch", True),
        ("02.patch", False),
        ("03.patch", True),
        ("03.patch", False),
    ]


def test_same_plan_for_check_and_apply(environment):
    workspace, patches = environment
    plans = []

    def runner(plan, dry_run, timeout):
        plans.append(plan)

        return successful_runner(
            plan, dry_run, timeout
        )

    apply_patch_sequence(
        workspace, patches, runner=runner
    )

    assert plans[0] is plans[1]
    assert plans[2] is plans[3]
    assert plans[4] is plans[5]


def test_next_patch_sees_previous_changes(
    environment
):
    workspace, patches = environment

    expected = {
        "01.patch": b"original\n",
        "02.patch": b"first\n",
        "03.patch": b"second\n",
    }

    def runner(plan, dry_run, timeout):
        if dry_run:
            assert (
                plan.workspace / "oscam.c"
            ).read_bytes() == expected[plan.name]

        return successful_runner(
            plan, dry_run, timeout
        )

    report = apply_patch_sequence(
        workspace, patches, runner=runner
    )

    assert report.successful


def test_dry_run_failure(environment):
    workspace, patches = environment
    calls = []

    def runner(plan, dry_run, timeout):
        calls.append((plan.name, dry_run))

        return PatchProcessResult(
            returncode=1,
            stderr=b"Rejected hunk",
        )

    report = apply_patch_sequence(
        workspace, patches, runner=runner
    )

    assert not report.successful
    assert report.rolled_back
    assert report.failed == 1
    assert report.skipped == 2
    assert report.applied == 0

    assert report.entries[0].phase == "check"
    assert report.entries[0].stderr == "Rejected hunk"
    assert calls == [("01.patch", True)]


def test_second_patch_failure_rolls_back(
    environment
):
    workspace, patches = environment

    def runner(plan, dry_run, timeout):
        if plan.name == "02.patch" and not dry_run:
            (plan.workspace / "oscam.c").write_bytes(
                b"partially patched\n"
            )

            return PatchProcessResult(
                returncode=1
            )

        return successful_runner(
            plan, dry_run, timeout
        )

    report = apply_patch_sequence(
        workspace, patches, runner=runner
    )

    assert report.applied == 1
    assert report.failed == 1
    assert report.skipped == 1
    assert report.rolled_back
    assert not report.published

    assert report.entries[1].phase == "apply"

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"original\n"


def test_timeout_rolls_back(environment):
    workspace, patches = environment

    def runner(plan, dry_run, timeout):
        raise subprocess.TimeoutExpired(
            "simulated-patch", timeout
        )

    report = apply_patch_sequence(
        workspace, patches, runner=runner
    )

    assert report.failed == 1
    assert report.rolled_back
    assert report.skipped == 2


def test_process_error_rolls_back(environment):
    workspace, patches = environment

    def runner(plan, dry_run, timeout):
        raise OSError("Simulated process failure")

    report = apply_patch_sequence(
        workspace, patches, runner=runner
    )

    assert report.failed == 1
    assert report.rolled_back


def test_unsafe_staged_result(environment):
    workspace, patches = environment

    def runner(plan, dry_run, timeout):
        if not dry_run:
            (plan.workspace / "unsafe.c").symlink_to(
                workspace / "oscam.c"
            )

        return PatchProcessResult(
            returncode=0
        )

    report = apply_patch_sequence(
        workspace, patches, runner=runner
    )

    assert report.failed == 1
    assert report.rolled_back
    assert report.entries[0].phase == "validate"

    assert not (workspace / "unsafe.c").exists()


def test_unsafe_dry_run_result(environment):
    workspace, patches = environment

    def runner(plan, dry_run, timeout):
        assert dry_run

        (plan.workspace / ".git").mkdir()

        return PatchProcessResult(
            returncode=0
        )

    report = apply_patch_sequence(
        workspace, patches, runner=runner
    )

    assert report.failed == 1
    assert report.rolled_back
    assert report.entries[0].phase == "check"


def test_staging_cleanup(environment):
    workspace, patches = environment
    staged_paths = []

    def runner(plan, dry_run, timeout):
        staged_paths.append(
            plan.workspace
        )

        return successful_runner(
            plan, dry_run, timeout
        )

    apply_patch_sequence(
        workspace, patches, runner=runner
    )

    assert all(
        not path.exists()
        for path in staged_paths
    )


def test_empty_selection(environment):
    workspace, patches = environment

    def forbidden(*args):
        pytest.fail("Runner must not start.")

    report = apply_patch_sequence(
        workspace, [], runner=forbidden
    )

    assert report.successful
    assert report.applied == 0
    assert not report.rolled_back


def test_duplicate_selection(environment):
    workspace, patches = environment

    with pytest.raises(
        PatchManagerError, match="Duplicate"
    ):
        apply_patch_sequence(
            workspace,
            [patches[0], patches[0]],
            runner=successful_runner,
        )


@pytest.mark.parametrize("timeout", [
    0, -1, 601, True,
    float("inf"), float("nan"),
])
def test_invalid_timeout(environment, timeout):
    workspace, patches = environment

    with pytest.raises(PatchManagerError):
        apply_patch_sequence(
            workspace,
            patches,
            runner=successful_runner,
            timeout_seconds=timeout,
        )


def test_timeout_forwarded(environment):
    workspace, patches = environment

    def runner(plan, dry_run, timeout):
        assert timeout == 45

        return successful_runner(
            plan, dry_run, timeout
        )

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=runner,
        timeout_seconds=45,
    )

    assert report.successful


def test_output_limit(environment):
    workspace, patches = environment

    def runner(plan, dry_run, timeout):
        return PatchProcessResult(
            returncode=0,
            stdout=b"x" * 20000,
        )

    report = apply_patch_sequence(
        workspace,
        patches[:1],
        runner=runner,
    )

    assert len(
        report.entries[0].stdout
    ) == 16384


def test_json_report(environment):
    workspace, patches = environment

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=successful_runner,
    )

    data = report.to_dict()

    assert json.loads(json.dumps(data)) == data
    assert data["applied"] == 3
    assert data["published"] is False

    assert data["entries"][0]["plan"][
        "strip_level"
    ] == 1
