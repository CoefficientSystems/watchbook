"""apply_change is the only path that writes a record, and agents can't reach accept (ADR 5)."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).parents[2] / "src" / "watchbook"

# Each store method that writes records, and the only modules allowed to call it.
WRITES = {
    "create_record": {"core/apply.py"},
    "update_record": {"core/apply.py"},
    "retire_record": {"core/apply.py"},
    "unretire_record": {"core/apply.py"},
    # The seed import (ADR 5); the dry run seeds a throwaway in-memory store.
    "seed_records": {"cli/importer.py"},
    "replace_seed": {"cli/importer.py"},
    # Restore loads a snapshot into an empty store, history and all (ADR 8).
    # io/exporters.py, schema/project_code.py and sources/adapters.py call
    # importlib.metadata's EntryPoint.load, not the store's: this check matches
    # names, and none loads a state into a store (exporters only ever get a
    # ReadOnlyStore).
    "load": {
        "io/snapshot.py",
        "io/exporters.py",
        "schema/project_code.py",
        "sources/adapters.py",
    },
}

# Modules an agent reaches: they must never import the people-only decide module.
AGENT_FACING = [
    "watchbook.core",
    "watchbook.core.proposals",
    "watchbook.core.history",
    "watchbook.core.inbox",
    "watchbook.core.policy",
    "watchbook.core.undo",
    "watchbook.evidence",
]


def calls(path: Path) -> set[str]:
    """Every name used as ``something.name`` in a file, so a method passed around counts too.

    A name reached through an imported module (``json.load``, ``yaml.load``)
    isn't a store method, so it doesn't count.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules = {
        (alias.asname or alias.name).split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    return {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and not (isinstance(node.value, ast.Name) and node.value.id in modules)
    }


def test_only_apply_change_writes_records() -> None:
    offenders = []
    for path in sorted(SRC.rglob("*.py")):
        module = path.relative_to(SRC).as_posix()
        if module.startswith("store/"):
            continue  # the store itself
        for method in calls(path) & set(WRITES):
            if module not in WRITES[method]:
                offenders.append(f"{module} calls {method}")

    assert offenders == []


def test_the_allowed_writers_exist() -> None:
    """Keeps WRITES honest: a renamed module would otherwise make the check pass vacuously."""
    for method, modules in WRITES.items():
        for module in modules:
            assert method in calls(SRC / module), f"{module} no longer calls {method}"


def test_a_module_function_with_a_store_methods_name_isnt_a_write(tmp_path: Path) -> None:
    module = tmp_path / "scratch.py"
    module.write_text("import json\njson.load(f)\nstore.load(state)\n", encoding="utf-8")
    only_json = tmp_path / "only_json.py"
    only_json.write_text("import json\njson.load(f)\n", encoding="utf-8")

    assert "load" in calls(module)
    assert "load" not in calls(only_json)


@pytest.mark.parametrize("module", AGENT_FACING)
def test_agent_facing_modules_never_load_decide(module: str) -> None:
    script = (
        f"import sys, importlib; importlib.import_module({module!r}); "
        "print('watchbook.core.decide' in sys.modules)"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    ).stdout.strip()

    assert loaded == "False"
