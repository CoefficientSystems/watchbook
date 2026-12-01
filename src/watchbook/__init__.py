"""Watchbook: living research registers kept current by agents and checked by people."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("watchbook")
except PackageNotFoundError:  # imported from a source tree that was never installed
    __version__ = "0+unknown"

__all__ = ["__version__"]
