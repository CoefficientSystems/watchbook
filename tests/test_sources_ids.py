"""One form for each kind of external ID, whichever way a source writes it."""

import pytest

from watchbook.sources import ids


@pytest.mark.parametrize(
    "written",
    [
        "10.1093/bib/bbad467",
        "10.1093/BIB/BBAD467",
        "https://doi.org/10.1093/bib/bbad467",
        "HTTPS://DOI.ORG/10.1093/bib/bbad467",
        "http://dx.doi.org/10.1093/bib/bbad467",
        "doi:10.1093/bib/bbad467",
        " 10.1093/bib/bbad467 ",
    ],
)
def test_a_doi_is_lower_case_with_no_prefix(written: str) -> None:
    assert ids.doi(written) == "10.1093/bib/bbad467"


@pytest.mark.parametrize(
    ("written", "normal"),
    [
        ("1706.03762", "1706.03762"),
        ("1706.03762v7", "1706.03762"),
        ("http://arxiv.org/abs/1706.03762v7", "1706.03762"),
        ("https://arxiv.org/abs/1706.03762", "1706.03762"),
        ("arXiv:1706.03762v2", "1706.03762"),
        ("http://arxiv.org/abs/q-bio/0412001v1", "q-bio/0412001"),
        ("q-bio/0412001", "q-bio/0412001"),
    ],
)
def test_an_arxiv_id_has_no_version_and_keeps_an_old_style_archive(
    written: str, normal: str
) -> None:
    assert ids.arxiv(written) == normal


@pytest.mark.parametrize(
    "written",
    [
        "CBMiekFVX3lx",
        "https://news.google.com/rss/articles/CBMiekFVX3lx?oc=5",
        "https://news.google.com/rss/articles/CBMiekFVX3lx/",
    ],
)
def test_a_google_news_id_is_the_last_part_of_its_link(written: str) -> None:
    assert ids.googlenews(written) == "CBMiekFVX3lx"
