"""The examples in docs/store.md run against the real store, so the guide can't drift."""

import re
import shutil
from pathlib import Path
from typing import cast

from watchbook.store import Event, Store

ROOT = Path(__file__).parents[2]
GUIDE = ROOT / "docs" / "store.md"
EXAMPLE = ROOT / "examples" / "frameworks"


def test_every_example_in_the_store_guide_runs(tmp_path: Path) -> None:
    blocks = re.findall(r"```python\n(.*?)```", GUIDE.read_text(), re.S)
    assert len(blocks) >= 8
    for name in ("project", "empty"):
        shutil.copytree(EXAMPLE, tmp_path / name, ignore=shutil.ignore_patterns("data"))
    namespace: dict[str, object] = {
        "project_folder": tmp_path / "project",
        "empty_project_folder": tmp_path / "empty",
    }

    for number, block in enumerate(blocks, start=1):
        exec(compile(block, f"docs/store.md, example {number}", "exec"), namespace)

    store = cast(Store, namespace["store"])
    assert cast(Event, namespace["seed"]).after == {"records": {"licences": 1, "frameworks": 1}}
    django = store.get("F001")
    assert django is not None
    assert django.data["status"] == "archived"
    assert namespace["failed"] == {}
    assert namespace["last"] == ("F001", "status", 2)
    store.close()
