"""Regression tests for supervisor CLI descriptor handoff."""

import os
import sys
from contextlib import ExitStack

import pytest

from app.core import process_supervisor_entry_v2 as entry
from app.core import process_supervisor_launch as launch
from installer import process_isolation


@pytest.fixture
def descriptors(tmp_path):
    with ExitStack() as stack:
        report = stack.enter_context(
            (tmp_path / "report").open("w+b")
        )

        control_read, control_write = os.pipe()

        stack.callback(os.close, control_read)
        stack.callback(os.close, control_write)

        directories = []

        for index in range(4):
            directory = tmp_path / f"directory-{index}"
            directory.mkdir()

            fd = os.open(
                directory,
                os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC,
            )

            stack.callback(os.close, fd)
            directories.append(fd)

        yield (
            report.fileno(),
            control_read,
            tuple(directories),
        )


@pytest.mark.parametrize("count", range(4))
def test_valid_launch_descriptors(descriptors, count):
    report, control, directories = descriptors
    selected = directories[:count]

    assert launch.validate_launch_child_descriptors(
        selected,
        report_fd=report,
        control_fd=control,
    ) == selected

    assert all(
        not os.get_inheritable(fd)
        for fd in selected
    )


@pytest.mark.parametrize(
    "value",
    [None, [], {}, "3", 3, True, False],
)
def test_invalid_collection(descriptors, value):
    report, control, _ = descriptors

    with pytest.raises(launch.SupervisorLaunchError):
        launch.validate_launch_child_descriptors(
            value,
            report_fd=report,
            control_fd=control,
        )


@pytest.mark.parametrize(
    "value",
    [None, True, False, -1, 0, 1, 2, "3", 3.0],
)
def test_invalid_descriptor(descriptors, value):
    report, control, _ = descriptors

    with pytest.raises(launch.SupervisorLaunchError):
        launch.validate_launch_child_descriptors(
            (value,),
            report_fd=report,
            control_fd=control,
        )


@pytest.mark.parametrize(
    "damage",
    [
        "duplicate",
        "limit",
        "report_overlap",
        "control_overlap",
        "inheritable",
    ],
)
def test_unsafe_descriptor_collection(
    descriptors, damage
):
    report, control, directories = descriptors

    selected = {
        "duplicate": (
            directories[0], directories[0]
        ),
        "limit": directories,
        "report_overlap": (report,),
        "control_overlap": (control,),
        "inheritable": (directories[0],),
    }[damage]

    if damage == "inheritable":
        os.set_inheritable(directories[0], True)

    try:
        with pytest.raises(
            launch.SupervisorLaunchError
        ):
            launch.validate_launch_child_descriptors(
                selected,
                report_fd=report,
                control_fd=control,
            )
    finally:
        if damage == "inheritable":
            os.set_inheritable(
                directories[0], False
            )


@pytest.mark.parametrize("kind", ["file", "pipe"])
def test_non_directory_rejected(
    descriptors, tmp_path, kind
):
    report, control, _ = descriptors

    with ExitStack() as stack:
        if kind == "file":
            stream = stack.enter_context(
                (tmp_path / "ordinary").open("w+b")
            )
            fd = stream.fileno()
        else:
            fd, writer = os.pipe()
            stack.callback(os.close, fd)
            stack.callback(os.close, writer)

        with pytest.raises(
            launch.SupervisorLaunchError,
            match="directory descriptor required",
        ):
            launch.validate_launch_child_descriptors(
                (fd,),
                report_fd=report,
                control_fd=control,
            )


def test_closed_descriptor_rejected(descriptors):
    report, control, directories = descriptors

    fd = os.dup(directories[0])
    os.close(fd)

    with pytest.raises(
        launch.SupervisorLaunchError,
        match="descriptor unavailable",
    ):
        launch.validate_launch_child_descriptors(
            (fd,),
            report_fd=report,
            control_fd=control,
        )


@pytest.mark.parametrize("count", range(4))
def test_exact_launcher_command(descriptors, count):
    report, control, directories = descriptors

    selected = directories[:count]

    command = (
        "/simulated/backend",
        "--example",
        "argument with spaces",
        "--child-fd",
        "999",
    )

    baseline = launch.supervisor_command(
        command,
        report_fd=report,
        control_fd=control,
        timeout_seconds=30,
    )

    actual = launch.supervisor_command(
        command,
        report_fd=report,
        control_fd=control,
        timeout_seconds=30,
        pass_fds=selected,
    )

    separator = baseline.index("--")

    expected_arguments = []

    for fd in selected:
        expected_arguments.extend(
            ["--child-fd", str(fd)]
        )

    assert actual == (
        baseline[:separator]
        + expected_arguments
        + baseline[separator:]
    )

    assert actual[:5] == [
        sys.executable, "-I", "-S", "-B", "-c"
    ]

    assert actual[
        actual.index("--") + 1:
    ] == list(command)


@pytest.mark.parametrize("count", range(4))
def test_launcher_cli_roundtrip(
    descriptors, monkeypatch, count
):
    report, control, directories = descriptors

    selected = directories[:count]

    command = [
        "/simulated/backend",
        "--child-fd",
        "999",
        "argument with spaces",
    ]

    argv = launch.supervisor_command(
        command,
        report_fd=report,
        control_fd=control,
        timeout_seconds=30,
        grace_seconds=2,
        cleanup_seconds=5,
        pass_fds=selected,
    )

    captured = []

    def fake_supervisor(command, **kwargs):
        captured.append((command, kwargs))
        return 17

    monkeypatch.setattr(
        entry,
        "run_controlled_supervisor",
        fake_supervisor,
    )

    monkeypatch.setattr(
        sys,
        "argv",
        ["supervisor"] + argv[7:],
    )

    assert entry.main() == 17
    assert len(captured) == 1

    received, options = captured[0]

    assert received == command

    expected = {
        "report_fd": report,
        "control_fd": control,
        "timeout_seconds": 30.0,
        "grace_seconds": 2.0,
        "cleanup_seconds": 5.0,
    }

    if selected:
        expected["pass_fds"] = selected

    assert options == expected


@pytest.mark.parametrize(
    "arguments",
    [
        ["--child-fd", "invalid", "--", "probe"],
        ["--child-fd"],
        [
            "--child-fd", "3",
            "--child-fd", "4",
            "--child-fd", "5",
            "--child-fd", "6",
            "--", "probe",
        ],
        ["--"],
        [],
    ],
)
def test_cli_rejects_invalid_arguments(
    monkeypatch, arguments
):
    calls = []

    monkeypatch.setattr(
        entry,
        "run_controlled_supervisor",
        lambda *args, **kwargs: calls.append(
            (args, kwargs)
        ),
    )

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "supervisor",
            "--report-fd", "10",
            "--control-fd", "11",
        ] + arguments,
    )

    with pytest.raises(SystemExit) as error:
        entry.main()

    assert error.value.code == 2
    assert calls == []


@pytest.mark.parametrize("count", range(4))
def test_launch_descriptor_combination(
    descriptors, count
):
    report, control, directories = descriptors

    gate, writer = os.pipe()

    try:
        selected = directories[:count]

        result = launch.supervisor_descriptors(
            report_fd=report,
            control_fd=control,
            gate_fd=gate,
            inherited_fds=selected,
        )

        assert result == (
            report,
            control,
            gate,
            *selected,
        )
    finally:
        os.close(gate)
        os.close(writer)


def test_gate_descriptor_overlap(descriptors):
    report, control, directories = descriptors

    with pytest.raises(
        launch.SupervisorLaunchError,
        match="overlap",
    ):
        launch.supervisor_descriptors(
            report_fd=report,
            control_fd=control,
            gate_fd=directories[0],
            inherited_fds=(directories[0],),
        )


def test_production_gate_remains_active():
    with pytest.raises(
        process_isolation.ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        process_isolation.require_production_isolation()
