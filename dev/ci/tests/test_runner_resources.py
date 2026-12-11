"""The runner resource sampler reads process metrics without command lines."""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pytest

from ..runner_resources import (
    MemoryReading,
    ProcessReading,
    largest_processes,
    main,
    memory_reading,
    sample_line,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_MEMINFO: Final = (
    "MemTotal:       16384000 kB\n"
    "MemFree:          102400 kB\n"
    "MemAvailable:    4096000 kB\n"
    "SwapCached:            0 kB\n"
    "SwapTotal:       4194304 kB\n"
    "SwapFree:        3145728 kB\n"
    "HugePages_Total:       0\n"
)


def _process(proc_root: Path, pid: str, status: str | None, *, command_line: str = "") -> None:
    directory = proc_root / pid
    directory.mkdir(parents=True)
    if status is not None:
        (directory / "status").write_text(status, encoding="utf-8", newline="\n")
    if command_line:
        (directory / "cmdline").write_text(command_line, encoding="utf-8", newline="\n")


# --- the sampler --------------------------------------------------------------


def test_memory_is_read_from_meminfo_in_mebibytes() -> None:
    assert memory_reading(_MEMINFO) == MemoryReading(total=16000, available=4000, swap_total=4096, swap_free=3072)


@pytest.mark.parametrize("absent", ["MemTotal", "MemAvailable", "SwapTotal", "SwapFree"])
def test_a_meminfo_without_a_field_is_refused_not_read_as_zero(absent: str) -> None:
    text = "".join(line for line in _MEMINFO.splitlines(keepends=True) if not line.startswith(f"{absent}:"))
    with pytest.raises(ValueError, match=absent):
        memory_reading(text)


def test_the_largest_processes_are_ranked_by_resident_memory(tmp_path: Path) -> None:
    _process(tmp_path, "311", "Name:\tpython\nVmRSS:\t  512000 kB\n")
    _process(tmp_path, "312", "Name:\tpython\nVmRSS:\t 3072000 kB\n")
    _process(tmp_path, "45", "Name:\tnode\nVmRSS:\t    1024 kB\n")
    # A kernel thread has no resident set, an ended process has no status file,
    # and /proc holds entries that are not processes.
    _process(tmp_path, "7", "Name:\tkworker/0:1\n")
    _process(tmp_path, "9", None)
    _process(tmp_path, "self", "Name:\tpython\nVmRSS:\t 9999999 kB\n")

    assert largest_processes(tmp_path, count=2) == (
        ProcessReading(pid=312, name="python", resident=3000),
        ProcessReading(pid=311, name="python", resident=500),
    )
    assert [process.pid for process in largest_processes(tmp_path)] == [312, 311, 45]


def test_a_command_line_never_reaches_the_sample(tmp_path: Path) -> None:
    _process(tmp_path, "311", "Name:\tpython\nVmRSS:\t  512000 kB\n", command_line="python --token planted-secret")

    line = sample_line(
        clock="12:00:00Z",
        memory=memory_reading(_MEMINFO),
        disk_free=9000,
        load="4.10 3.90 3.00",
        processes=largest_processes(tmp_path),
    )

    assert "planted-secret" not in line
    assert line == (
        "runner resources 12:00:00Z | memory 12000 of 16000 MiB used, 4000 available"
        " | swap 1024 of 4096 MiB used | disk 9000 MiB free | load 4.10 3.90 3.00"
        " | largest: python 311 500 MiB"
    )


def test_a_sample_with_no_readable_process_says_so() -> None:
    line = sample_line(clock="12:00:00Z", memory=memory_reading(_MEMINFO), disk_free=1, load="0 0 0", processes=())
    assert line.endswith("| largest: none read")


@pytest.mark.parametrize("interval", ["0", "-5"])
def test_the_sampler_refuses_an_interval_that_is_not_positive(interval: str) -> None:
    with pytest.raises(SystemExit) as refused:
        main(["--every", interval])
    assert refused.value.code == 2
