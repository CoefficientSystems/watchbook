"""Exporters: the plug-ins that write a register out (ADR 14, docs/exporters.md).

An exporter is any object with an ``export(project, store, out)`` method, or a
module with a top-level ``export`` function, that writes the register to
``out`` (a file or a folder, as it chooses) and returns what it wrote as an
``Exported``. ``watchbook export`` runs one, named by ``--exporter`` or
``export.default``, from one of three places:

- built in: ``xlsx``, the workbook people share (the module io/xlsx_export.py);
- ``export.exporters`` in ``watchbook.yaml``: a name and ``module[:attribute]``;
- an installed package's ``watchbook.exporters`` entry point.

A name defined in more than one place is an error rather than one place winning,
and only the name asked for is looked up, so a clash or a broken plug-in nobody
uses never stops an export. An exporter gets the store through ReadOnlyStore, so
it can't write the register (ADR 5), and runs with the project folder on the
import path, so it can import its own modules.

Plug-in authors import from here: Exporter, StoreReader, Exported, ExportFailed and
ExportInvalid.
"""

import inspect
import traceback
from collections.abc import Callable
from importlib.metadata import entry_points
from pathlib import Path
from typing import Protocol, cast

from watchbook.io import xlsx_export
from watchbook.io.xlsx_export import Exported, ExportFailed, ExportInvalid
from watchbook.schema import Project
from watchbook.schema.codes import ErrorCode
from watchbook.schema.loader import CONFIG_FILE
from watchbook.schema.models import BUILT_IN_EXPORTER, did_you_mean
from watchbook.schema.project_code import import_reference, project_on_path
from watchbook.store import Store, StoreError, StoreReader
from watchbook.store.reader import ReadOnlyStore

__all__ = [
    "ENTRY_POINT_GROUP",
    "ExportFailed",
    "ExportInvalid",
    "Exported",
    "Exporter",
    "StoreReader",
    "find_exporter",
    "run_exporter",
]

ENTRY_POINT_GROUP = "watchbook.exporters"
# The codes an exporter may report itself (ADR 14): a target it can't write, and
# values its output can't hold. Any other code it raises is export.failed.
EXPORTER_CODES: frozenset[ErrorCode] = frozenset({"export.io", "export.cell"})


class Exporter(Protocol):
    """Writes the register to ``out`` and says what it wrote.

    ``out`` is absolute and may not exist yet; the exporter decides whether it is
    a file or a folder and refuses one it can't write (raise ExportFailed with
    ``export.io``). Write in one step where you can: if the export fails, what is
    at ``out`` is what the exporter left there, since the engine never touches it.
    A value the output can't hold is an ExportInvalid listing each one, with
    ``export.cell``. Any other exception, or any other code, is reported as
    ``export.failed``. The arguments are passed by position, so their names are
    the exporter's own.
    """

    def export(self, project: Project, store: StoreReader, out: Path, /) -> Exported: ...


def find_exporter(project: Project, name: str) -> Exporter:
    """The exporter called ``name``, loaded and checked.

    Raises ExportFailed with ``export.unknown`` when nothing defines the name,
    ``export.duplicate`` when more than one place does, and ``export.plugin``
    when its code can't be loaded or isn't an exporter.
    """
    places: list[tuple[str, Callable[[], object]]] = []
    if name == BUILT_IN_EXPORTER:
        places.append(("built in", lambda: xlsx_export))
    if (reference := project.config.export.exporters.get(name)) is not None:
        where = f"export.exporters in {CONFIG_FILE} ({reference})"
        places.append((where, lambda: import_reference(project.root, reference)))
    for entry_point in entry_points(group=ENTRY_POINT_GROUP, name=name):
        package = entry_point.dist.name if entry_point.dist else "an installed package"
        places.append((f"the package {package} ({entry_point.value})", entry_point.load))
    if not places:
        raise ExportFailed("export.unknown", _unknown(project, name))
    if len(places) > 1:
        listed = "; ".join(where for where, _ in places)
        message = (
            f"exporter {name!r} is defined in more than one place: {listed}; rename "
            f"one in {CONFIG_FILE} or remove one of the packages"
        )
        raise ExportFailed("export.duplicate", message)
    where, get = places[0]
    try:
        found = get()
    except Exception as error:  # importing runs the plug-in's module, which may raise anything
        message = f"exporter {name!r}, {where}: {type(error).__name__}: {error}"
        raise ExportFailed("export.plugin", message) from error
    if inspect.isclass(found):
        message = f"exporter {name!r}, {where}, is a class; name an instance of it"
        raise ExportFailed("export.plugin", message)
    if not callable(getattr(found, "export", None)):
        message = f"exporter {name!r}, {where}, has no export method, so it isn't an exporter"
        raise ExportFailed("export.plugin", message)
    return cast(Exporter, found)  # checked above: it has a callable export


def run_exporter(
    name: str, exporter: Exporter, project: Project, store: Store, out: Path
) -> Exported:
    """Run ``exporter`` with a read-only view of ``store``, and check what it returns.

    The project folder stays on the import path while it runs. Store errors, and
    ExportFailed and ExportInvalid with the codes an exporter may report, pass
    through as they are; anything else the exporter raises, or a result that
    isn't an Exported, is ExportFailed with ``export.failed``.
    """
    try:
        with project_on_path(project.root):
            exported = exporter.export(project, ReadOnlyStore(store), out)
    except StoreError:
        raise
    except ExportFailed as error:
        if error.code in EXPORTER_CODES:
            raise
        raise ExportFailed("export.failed", _other_code(name, error.code, str(error))) from error
    except ExportInvalid as error:
        if all(violation.code in EXPORTER_CODES for violation in error.violations):
            raise
        codes = ", ".join(sorted({v.code for v in error.violations} - EXPORTER_CODES))
        raise ExportFailed("export.failed", _other_code(name, codes, str(error))) from error
    except Exception as error:  # a plug-in may raise anything; report it with a code
        raise ExportFailed("export.failed", _failed(name, exporter, error)) from error
    if not isinstance(exported, Exported):
        message = f"exporter {name!r} returned {type(exported).__name__}, not an Exported"
        raise ExportFailed("export.failed", message)
    return exported


def _other_code(name: str, code: str, message: str) -> str:
    allowed = " and ".join(sorted(EXPORTER_CODES, reverse=True))
    return (
        f"exporter {name!r} reported {code} ({message}), but an exporter may report only {allowed}"
    )


def _failed(name: str, exporter: Exporter, error: Exception) -> str:
    """``exporter 'site' failed: ValueError: ... (at site.py:12)``: where the plug-in broke.

    The line is the last one in the exporter's own file, not in a library it
    called, which is where its author can do something about it. Failing that
    (the error came from another of its modules), the line that called export.
    """
    frames = traceback.extract_tb(error.__traceback__)[1:]  # [0] is run_exporter's
    try:
        own_file = inspect.getsourcefile(exporter.export)
    except TypeError:  # a built-in function has no source file
        own_file = None
    own = [frame for frame in frames if own_file and Path(frame.filename) == Path(own_file)]
    frame = own[-1] if own else (frames[0] if frames else None)
    at = f" (at {frame.filename}:{frame.lineno})" if frame else ""
    return f"exporter {name!r} failed: {type(error).__name__}: {error}{at}"


def _unknown(project: Project, name: str) -> str:
    known = sorted(
        {
            BUILT_IN_EXPORTER,
            *project.config.export.exporters,
            *(entry_point.name for entry_point in entry_points(group=ENTRY_POINT_GROUP)),
        }
    )
    return (
        f"no exporter {name!r}{did_you_mean(name, known)}; exporters are: {', '.join(known)}. "
        f"Name one with --exporter or export.default, or add yours to export.exporters in "
        f"{CONFIG_FILE}"
    )
