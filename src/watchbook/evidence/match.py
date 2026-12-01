"""Normalising text and finding a quote in it (ADR 6).

Both the page text and the quote are normalised the same way: Unicode
compatibility forms folded (NFKC), curly quotation marks made straight, every
kind of dash made a hyphen, and runs of whitespace collapsed to one space. The
quote is then looked for exactly. If that fails, a tolerant match ignores case
and punctuation: the same words, in the same order, with nothing between them.
A paraphrase still fails, because its words differ.
"""

import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date

MIN_QUOTE_LENGTH = 16
"""A quote shorter than this after normalising could match by chance, so it is refused."""

_SINGLE = "\u2018\u2019\u201a\u201b\u2032\u02bc"
_DOUBLE = "\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb"
_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"
_FOLD = str.maketrans(
    {**dict.fromkeys(_SINGLE, "'"), **dict.fromkeys(_DOUBLE, '"'), **dict.fromkeys(_DASHES, "-")}
)
_INVISIBLE = re.compile("[\u00ad\u200b\u200c\u200d\u2060\ufeff]")
_SPACES = re.compile(r"[^\S\n]+")
_BLANK_LINES = re.compile(r"\n\s*\n\s*")
_WHITESPACE = re.compile(r"\s+")


def fold(text: str) -> str:
    """Fold compatibility forms, quotation marks and dashes, and drop invisible characters."""
    return _INVISIBLE.sub("", unicodedata.normalize("NFKC", text)).translate(_FOLD)


def tidy(text: str) -> str:
    """Page text as it is stored: folded, one space between words, a blank line between blocks.

    Keeping the blocks makes the stored text readable for a reviewer; matching
    ignores them.
    """
    lines = [_SPACES.sub(" ", line).strip() for line in fold(text).split("\n")]
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def normalise(text: str) -> str:
    """Text as it is matched: folded, with every run of whitespace one space."""
    return _WHITESPACE.sub(" ", fold(text)).strip()


@dataclass(frozen=True)
class Match:
    """Where a quote was found: the passage of the normalised page text it matched."""

    passage: str
    exact: bool


def find_quote(quote: str, text: str) -> Match | None:
    """The passage of ``text`` that ``quote`` matches, or None. Both are normalised here.

    A quote that starts or ends with a letter or digit must start or end on a
    word boundary of the page, so ``quick brown`` doesn't verify in ``thequick``.
    """
    wanted = normalise(quote)
    page = normalise(text)
    if not wanted:
        return None
    at = _find_words(wanted, page)
    if at is not None:
        return Match(page[at[0] : at[1]], exact=True)
    loose_wanted, _ = _loose(wanted)
    loose_page, starts = _loose(page)
    loose_wanted = loose_wanted.strip()
    if not loose_wanted:
        return None
    at = _find_words(loose_wanted, loose_page)
    if at is None:
        return None
    start, end = at
    return Match(page[starts[start] : starts[end - 1] + 1].strip(), exact=False)


def _loose(text: str) -> tuple[str, list[int]]:
    """``text`` casefolded, with every run of other characters one space.

    Also returns, for each character of the result, the index in ``text`` it
    came from, so a match can be mapped back to the original passage.
    """
    out: list[str] = []
    origin: list[int] = []
    for index, character in enumerate(text):
        if character.isalnum():
            for folded in character.casefold():
                out.append(folded)
                origin.append(index)
        elif out and out[-1] != " ":
            out.append(" ")
            origin.append(index)
    return "".join(out), origin


def _find_words(wanted: str, page: str) -> tuple[int, int] | None:
    """The first span of ``wanted`` in ``page``, not starting or ending inside a word."""
    return next(_spans(wanted, page), None)


def _is_word_character(character: str) -> bool:
    return character.isalnum()


# Whether a value appears in a matched passage (bulk-accept eligibility, ADR 10)


def value_in_passage(forms: Iterable[str], passage: str) -> bool:
    """Whether any of ``forms`` appears in ``passage`` as a whole token.

    Compared as quotes are: exactly after normalising, then ignoring case and
    punctuation. Either way the value mustn't be only part of a longer token
    joined by a hyphen or a dot, so ``MIT`` isn't vouched for by ``MIT-0`` nor
    ``1`` by ``1.5``.
    """
    page = normalise(passage)
    loose_page, starts = _loose(page)
    for form in forms:
        wanted = normalise(form)
        if wanted and any(_whole_token(page, start, end) for start, end in _spans(wanted, page)):
            return True
        loose_wanted = _loose(wanted)[0].strip()
        if loose_wanted and any(
            _whole_token(page, starts[start], starts[end - 1] + 1)
            for start, end in _spans(loose_wanted, loose_page)
        ):
            return True
    return False


def _spans(wanted: str, page: str) -> Iterator[tuple[int, int]]:
    """Every span of ``wanted`` in ``page``, not starting or ending inside a word."""
    before = r"(?<![^\W_])" if _is_word_character(wanted[0]) else ""
    after = r"(?![^\W_])" if _is_word_character(wanted[-1]) else ""
    for found in re.finditer(before + re.escape(wanted) + after, page):
        yield found.span()


_JOINERS = "-."


def _whole_token(page: str, start: int, end: int) -> bool:
    """Whether ``page[start:end]`` isn't joined to more of a token by a hyphen or a dot."""
    joined_before = (
        start >= 2 and page[start - 1] in _JOINERS and _is_word_character(page[start - 2])
    )
    joined_after = (
        end + 1 < len(page) and page[end] in _JOINERS and _is_word_character(page[end + 1])
    )
    return not (joined_before or joined_after)


_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _ordinal(day: int) -> str:
    if day in (11, 12, 13):
        return f"{day}th"
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def date_forms(iso: str) -> list[str]:
    """The ways a page commonly writes the date ``iso`` (YYYY-MM-DD), in English."""
    try:
        day = date.fromisoformat(iso)
    except ValueError:
        return [iso]
    names = [_MONTHS[day.month - 1], _MONTHS[day.month - 1][:3]]
    if day.month == 9:
        names.append("Sept")
    forms = [iso]
    for month in names:
        for number in (str(day.day), _ordinal(day.day)):
            forms += [f"{number} {month} {day.year}", f"{month} {number}, {day.year}"]
    return forms


def date_in_passage(iso: str, passage: str) -> bool:
    """Whether the date ``iso`` is in ``passage``, written out or as ISO (a time may follow)."""
    if value_in_passage(date_forms(iso), passage):
        return True
    # An ISO date and time, such as 2018-12-08T08:14:13, holds the date.
    pattern = rf"(?<![^\W_]){re.escape(iso)}T\d"
    return re.search(pattern, normalise(passage)) is not None
