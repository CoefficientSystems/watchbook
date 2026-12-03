"""Exporters: the plug-ins that write a register out (ADR 14, docs/exporters.md).

An exporter is any object with an ``export(project, store, out)`` method, or a
module with a top-level ``export`` function, that writes the register to
``out`` (a file or a folder, as it chooses) and returns what it wrote as an
``Exported``. ``watchbook export`` runs one, named by ``--exporter`` or
``export.default``, from one of three places:

- built in: ``xlsx``, the workbook people share (io/xlsx_export.py);
- ``export.exporters`` in ``watchbook.yaml``: a name and ``module[:attribute]``;
- an installed package's ``watchbook.exporters`` entry point.

A name defined in more than one place is an error rather than one place winning,
and only the name asked for is looked up, so a clash or a broken plug-in nobody
uses never stops an export. An exporter gets the store through ReadOnlyStore, so
it can't write the register (ADR 5).

Plug-in authors import from here: Exporter, StoreReader, Exported, ExportFailed and
ExportInvalid.
"""

import inspect
import traceback
from collections.abc import Callable
from importlib.metadata import entry_points
from pathlib import Path
from typing import Protocol, cast

from watchbook.io.xlsx_export import Exported, ExportFailed, ExportInvalid, write_workbook
from watchbook.schema import Project
from watchbook.schema.codes import CODES
from watchbook.schema.loader import CONFIG_FILE
from watchbook.schema.models import BUILT_IN_EXPORTER, did_you_mean
from watchbook.schema.project_code import ProjectCodeError, import_reference
from watchbook.store import Store, StoreError
from watchbook.store.reader import ReadOnlyStore, StoreReader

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


class Exporter(Protocol):
    """Writes the register to ``out`` and says what it wrote.

    ``out`` is absolute and may not exist yet; the exporter decides whether it is
    a file or a folder and refuses one it can't write (raise ExportFailed with
    ``export.io``). Write in one step where you can: if the export fails, what is
    at ``out`` is what the exporter left there, since the engine never touches it.
    A value the output can't hold is an ExportInvalid listing each one. Any other
    exception is reported as ``export.failed``.
    """

    def export(self, project: Project, store: StoreReader, out: Path) -> Exported: ...


class _Xlsx:
    """The built-in exporter: the XLSX workbook described in docs/formats.md."""

    def export(self, project: Project, store: StoreReader, out: Path) -> Exported:
        return write_workbook(project, store, out)


BUILT_IN: dict[str, Exporter] = {BUILT_IN_EXPORTER: _Xlsx()}


def find_exporter(project: Project, name: str) -> Exporter:
    """The exporter called ``name``, loaded and checked.

    Raises ExportFailed with ``export.unknown`` when nothing defines the name,
    ``export.duplicate`` when more than one place does, and ``export.plugin``
    when its code can't be loaded or isn't an exporter.
    """
    places: list[tuple[str, Callable[[], object]]] = []
    if name in BUILT_IN:
        places.append(("built in", lambda: BUILT_IN[name]))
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
    except ProjectCodeError as error:
        raise ExportFailed("export.plugin", f"exporter {name!r}, {where}: {error}") from error
    except Exception as error:  # loading an entry point runs its module, which may raise anything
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

    ExportInvalid, store errors and an ExportFailed with a documented code pass
    through as they are; anything else the exporter raises, or a result that
    isn't an Exported, is ExportFailed with ``export.failed``.
    """
    try:
        exported = exporter.export(project, ReadOnlyStore(store), out)
    except (ExportInvalid, StoreError):
        raise
    except ExportFailed as error:
        if error.code in CODES:
            raise
        raise ExportFailed("export.failed", _failed(name, error)) from error
    except Exception as error:  # a plug-in may raise anything; report it with a code
        raise ExportFailed("export.failed", _failed(name, error)) from error
    if not isinstance(exported, Exported):
        message = f"exporter {name!r} returned {type(exported).__name__}, not an Exported"
        raise ExportFailed("export.failed", message)
    return exported


def _failed(name: str, error: Exception) -> str:
    """``exporter 'site' failed: ValueError: ... (at site.py:12)``: where the plug-in broke."""
    frames = traceback.extract_tb(error.__traceback__)
    at = f" (at {frames[-1].filename}:{frames[-1].lineno})" if frames else ""
    return f"exporter {name!r} failed: {type(error).__name__}: {error}{at}"


def _unknown(project: Project, name: str) -> str:
    known = sorted(
        {
            *BUILT_IN,
            *project.config.export.exporters,
            *(entry_point.name for entry_point in entry_points(group=ENTRY_POINT_GROUP)),
        }
    )
    return (
        f"no exporter {name!r}{did_you_mean(name, known)}; exporters are: {', '.join(known)}. "
        f"Name one with --exporter or export.default, or add yours to export.exporters in "
        f"{CONFIG_FILE}"
    )
