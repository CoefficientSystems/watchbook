"""One form for each kind of external ID, so the same item from two sources matches.

Each function takes an ID as a source writes it and gives the form the table in
docs/sources.md names for its key. An adapter giving one of these keys passes
its value through the function, rather than writing its own.
"""

import re

_DOI_PREFIXES = ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/")
# An ID after abs/ or arXiv:, old style (hep-th/9901001) or new (1706.03762), and its version.
_ARXIV = re.compile(
    r"^(?:https?://(?:export\.)?arxiv\.org/abs/|arxiv:)?(?P<id>.+?)(?:v\d+)?$", re.IGNORECASE
)


def doi(value: str) -> str:
    """A DOI in lower case, without ``https://doi.org/`` or ``doi:``: ``10.1093/bib/bbad467``.

    DOIs are case-insensitive, so in lower case two sources' DOIs agree.
    """
    found = value.strip()
    for prefix in _DOI_PREFIXES:
        if found.lower().startswith(prefix):
            found = found[len(prefix) :]
            break
    found = found.removeprefix("doi:").removeprefix("DOI:")
    return found.lower()


def arxiv(value: str) -> str:
    """An arXiv ID without its version, from the ID or its abstract page: ``1706.03762``.

    An old-style ID keeps its archive (``q-bio/0412001``).
    """
    match = _ARXIV.match(value.strip())
    assert match is not None  # the pattern matches any text
    return match["id"]


def googlenews(value: str) -> str:
    """A Google News story's ID: the last part of its Google link, without a query."""
    return value.strip().split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
