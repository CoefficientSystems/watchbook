"""Import Python code that ``watchbook.yaml`` names: the exporters in ``export.exporters``.

The config names code as ``module`` or ``module:attribute``, the syntax of an
entry point in ``pyproject.toml``, and it is loaded the way entry points are,
with ``importlib.metadata.EntryPoint``. The module may be a file in the project
folder (``exporters.py`` beside ``watchbook.yaml``) or any installed module.
The project folder isn't on Python's import path, so ``project_on_path`` puts
it first while project code is imported and while it runs (an exporter may
import its own modules only when it is called), and takes it off again.

The ``rules`` module needs the same import once derived rules are supported:
use this, so that both import project code the same way.
"""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.metadata import EntryPoint
from pathlib import Path


class ModuleHidden(ImportError):
    """The project's own module is hidden by a module of the same name Python loaded first."""


def is_reference(text: str) -> bool:
    """Whether ``text`` is ``module`` or ``module:attribute``, each a dotted Python name.

    Stricter than EntryPoint's own pattern, which also accepts extras
    (``site:export[extra]``), a leading digit and a trailing dot.
    """
    module, colon, attribute = text.partition(":")
    parts = module.split(".") + (attribute.split(".") if colon else [])
    return all(part.isidentifier() for part in parts)


@contextmanager
def project_on_path(root: Path) -> Iterator[None]:
    """``root`` first on ``sys.path`` inside the block, and off it again after."""
    folder = str(root)
    sys.path.insert(0, folder)
    try:
        yield
    finally:
        sys.path.remove(folder)


def import_reference(root: Path, reference: str) -> object:
    """The object ``reference`` names, importing its module with ``root`` on the import path.

    Raises what the import raises: ModuleNotFoundError for a missing module,
    AttributeError for a missing attribute, or anything the module raises while
    it runs. Raises ModuleHidden when the project's own file is hidden by a
    module of the same name that Python loaded first (a standard module such as
    ``site``, say), rather than return that module.
    """
    _check_not_hidden(root, reference.partition(":")[0].partition(".")[0])
    with project_on_path(root):
        return EntryPoint(name=reference, value=reference, group="").load()


def _check_not_hidden(root: Path, top: str) -> None:
    """Refuse a project file that a module of the same name, loaded first, hides.

    Python keeps one module per name for the whole process, so an import of a
    name already loaded returns that module, whatever the project folder holds.
    Checked before importing: a name not loaded yet is found in the project
    folder first, since that goes first on the path.
    """
    has_file = (root / f"{top}.py").is_file() or (root / top / "__init__.py").is_file()
    if not has_file or top not in sys.modules:
        return
    loaded = getattr(sys.modules[top], "__file__", None)
    if loaded is None or not Path(loaded).resolve().is_relative_to(root.resolve()):
        where = loaded or "Python itself"
        message = (
            f"the project's {top!r} is hidden by the module of the same name already "
            f"loaded from {where}; rename the project's file"
        )
        raise ModuleHidden(message)
