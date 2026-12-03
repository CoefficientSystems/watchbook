"""Import Python code that ``watchbook.yaml`` names: the exporters in ``export.exporters``.

The config names code as ``module`` or ``module:attribute``, the syntax of an
entry point in ``pyproject.toml``. The module may be a file in the project
folder (``exporters.py`` beside ``watchbook.yaml``) or any installed module. The
project folder isn't on Python's import path, so it goes first on ``sys.path``
for the import only and comes off again.

The ``rules`` module needs the same import once derived rules are supported:
use this, so that both import project code the same way.
"""

import importlib
import sys
from pathlib import Path


class ProjectCodeError(Exception):
    """The code a reference names can't be imported or found."""


def is_reference(text: str) -> bool:
    """Whether ``text`` is ``module`` or ``module:attribute``, each a dotted Python name."""
    module, colon, attribute = text.partition(":")
    parts = module.split(".") + (attribute.split(".") if colon else [])
    return all(part.isidentifier() for part in parts)


def import_reference(root: Path, reference: str) -> object:
    """The object ``reference`` names, importing its module with ``root`` on the import path.

    Raises ProjectCodeError naming the reference when the module can't be
    imported (it is missing, or raises while it runs), when it lacks the
    attribute, or when the project's own file is hidden by a module of the same
    name that Python loaded first (a standard module such as ``site``, say).
    """
    module_name, _, attribute = reference.partition(":")
    folder = str(root)
    sys.path.insert(0, folder)
    try:
        module = importlib.import_module(module_name)
    except Exception as error:  # importing runs the module's code, which may raise anything
        message = f"can't import {module_name!r}: {type(error).__name__}: {error}"
        raise ProjectCodeError(message) from error
    finally:
        sys.path.remove(folder)
    _check_not_hidden(root, module_name.partition(".")[0])
    found: object = module
    for part in attribute.split(".") if attribute else []:
        try:
            found = getattr(found, part)
        except AttributeError:
            raise ProjectCodeError(f"{module_name!r} has no {attribute!r}") from None
    return found


def _check_not_hidden(root: Path, top: str) -> None:
    """Refuse a project file that a module of the same name, loaded first, hides.

    Python keeps one module per name for the whole process, so an import of a
    name already loaded returns that module, whatever the project folder holds.
    """
    if not ((root / f"{top}.py").is_file() or (root / top / "__init__.py").is_file()):
        return
    loaded = getattr(sys.modules.get(top), "__file__", None)
    if loaded is None or not Path(loaded).resolve().is_relative_to(root.resolve()):
        where = loaded or "Python itself"
        message = (
            f"the project's {top!r} is hidden by the module of the same name already "
            f"loaded from {where}; rename the project's file"
        )
        raise ProjectCodeError(message)
