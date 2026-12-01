"""Retrying a write transaction that couldn't get the write lock."""

import pytest

from watchbook.store import StoreBusy, retry_busy


class Flaky:
    """Work that is busy a given number of times, then returns."""

    def __init__(self, busy_times: int) -> None:
        self.busy_times = busy_times
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        if self.calls <= self.busy_times:
            raise StoreBusy("busy")
        return "done"


def test_work_that_succeeds_runs_once() -> None:
    work, sleeps = Flaky(0), []

    assert retry_busy(work, sleep=sleeps.append) == "done"
    assert (work.calls, sleeps) == (1, [])


def test_busy_work_is_retried_with_growing_delays() -> None:
    work, sleeps = Flaky(2), []

    assert retry_busy(work, delay=0.1, sleep=sleeps.append, jitter=lambda: 0.5) == "done"
    assert work.calls == 3
    assert sleeps == pytest.approx([0.1, 0.2])


def test_jitter_scales_each_delay_between_half_and_one_and_a_half() -> None:
    low, high = [], []

    retry_busy(Flaky(1), delay=0.1, sleep=low.append, jitter=lambda: 0.0)
    retry_busy(Flaky(1), delay=0.1, sleep=high.append, jitter=lambda: 1.0)

    assert (low, high) == (pytest.approx([0.05]), pytest.approx([0.15]))


def test_the_last_busy_error_is_raised_when_every_attempt_is_busy() -> None:
    work, sleeps = Flaky(5), []

    with pytest.raises(StoreBusy):
        retry_busy(work, attempts=3, sleep=sleeps.append)
    assert (work.calls, len(sleeps)) == (3, 2)


def test_other_errors_are_not_retried() -> None:
    calls = []

    def work() -> None:
        calls.append(1)
        raise ValueError("not a busy store")

    with pytest.raises(ValueError, match="not a busy store"):
        retry_busy(work, sleep=lambda _: None)
    assert calls == [1]


def test_attempts_must_be_at_least_one() -> None:
    with pytest.raises(ValueError, match="attempts"):
        retry_busy(Flaky(0), attempts=0)
