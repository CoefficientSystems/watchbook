"""Several OS processes sharing one store file, as the web UI, CLI and MCP server will.

The other tests use threads in one process. These start real processes, since
SQLite's locks work between processes, and that is how a register is shared.
Each child runs a short script with this interpreter, so the test doesn't
depend on how pytest imports test modules.
"""

import subprocess
import sys
import time
from pathlib import Path

import pytest

from watchbook.store import StoreBusy
from watchbook.store.sql import SqlStore

# Takes the write lock, says so, and holds it until told to finish.
HOLDER = """
import sys
from watchbook.store.sql import SqlStore

store = SqlStore(sys.argv[1])
with store.transaction():
    store.create_record("things", "HOLD", {}, actor="holder")
    print("ready", flush=True)
    sys.stdin.readline()
store.close()
"""

# Applies changes to shared records the way apply_change will: read and write in
# one transaction, retried as a whole if the store is busy.
WORKER = """
import sys
from watchbook.store import retry_busy
from watchbook.store.sql import SqlStore

url, name, changes, records = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
store = SqlStore(url)


def bump(rid):
    with store.transaction():
        record = store.get(rid)
        store.update_record(
            rid, {"n": record.data["n"] + 1}, expected_version=record.version, actor=name
        )


for i in range(changes):
    retry_busy(lambda: bump(f"H{i % records}"), attempts=10)
store.close()
"""


def start(script: str, *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", script, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def finish(process: subprocess.Popen[str]) -> None:
    _, errors = process.communicate(timeout=60)
    assert process.returncode == 0, errors


@pytest.fixture
def url(tmp_path: Path) -> str:
    url = f"sqlite:///{tmp_path / 'w.db'}"
    SqlStore(url, create=True).close()
    return url


def test_another_process_holding_the_write_lock(url: str) -> None:
    holder = start(HOLDER, url)
    try:
        assert holder.stdout is not None
        line = holder.stdout.readline()  # "" if the holder died before taking the lock
        assert line.strip() == "ready", holder.stderr.read() if holder.stderr else ""

        started = time.perf_counter()
        store = SqlStore(url, busy_timeout=0.2)
        assert store.get("HOLD") is None  # not committed yet
        opened_and_read = time.perf_counter() - started
        with pytest.raises(StoreBusy, match="couldn't get the write lock"):
            store.create_record("things", "MINE", {}, actor="test")
        store.close()
    finally:
        if holder.stdin is not None and holder.poll() is None:
            holder.stdin.write("\n")
            holder.stdin.flush()
        finish(holder)

    assert opened_and_read < 1
    store = SqlStore(url)
    assert store.get("HOLD") is not None
    assert store.get("MINE") is None
    store.close()


def test_processes_changing_the_same_records_keep_history_whole(url: str) -> None:
    workers, changes, records = 3, 40, 4
    store = SqlStore(url)
    with store.transaction():
        for k in range(records):
            store.create_record("hot", f"H{k}", {"n": 0}, actor="setup")
    store.close()

    running = [start(WORKER, url, f"worker{w}", str(changes), str(records)) for w in range(workers)]
    for process in running:
        finish(process)

    store = SqlStore(url)
    total = 0
    for k in range(records):
        record = store.get(f"H{k}")
        assert record is not None
        sets = store.list_events(rid=f"H{k}", op="set")
        assert record.data["n"] == record.version - 1 == len(sets)
        assert [event.after for event in sets] == list(range(1, len(sets) + 1))
        total += record.data["n"]
    assert total == workers * changes
    store.close()
