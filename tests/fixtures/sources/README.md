# Recorded source answers

Each file here is one source's answer to one search a source adapter test replays, recorded by [`record.py`](record.py) through the adapter itself, so the fixtures answer the adapters' own requests. Tests never touch the network: they serve these files with `watchbook.sources.recording.replaying`. Every source was searched without credentials, so no key or token is in any file.

Don't edit a file by hand. To refresh one, delete it (and its `-2`, `-3` pages) and run:

```sh
uv run python tests/fixtures/sources/record.py
```

## Whose content this is

The answers are copies of what each source published, kept so tests can run offline. Each stays under its owner's terms:

| Folder | Source | Terms |
|--------|--------|-------|
| `arxiv/` | arXiv's API | arXiv makes the descriptive metadata of its papers, abstracts included, available under the [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) public domain declaration ([Terms of Use for arXiv APIs](https://info.arxiv.org/help/api/tou.html)). Thank you to arXiv for use of its open access interoperability. |
| `openalex/` | OpenAlex's API | OpenAlex publishes its data under [CC0](https://help.openalex.org/data/licenses/). Its abstracts are its authors' text, which reaches OpenAlex from publishers, mostly through Crossref, so the authors' and publishers' rights in that text may still apply. |
| `github/` | GitHub's search API | Repository details under [GitHub's Terms of Service](https://docs.github.com/en/site-policy/github-terms/github-terms-of-service); each description is its repository owner's. |
| `huggingface/` | The Hugging Face Hub's API | Repository details under [Hugging Face's terms](https://huggingface.co/terms-of-service); each description and tag is its repository owner's. |
| `kaggle/` | Kaggle's API | Dataset details under [Kaggle's terms](https://www.kaggle.com/terms); each title and subtitle is its dataset owner's. |
| `googlenews/` | Google News's RSS search | Published by Google under [Google's Terms of Service](https://policies.google.com/terms); each headline is its publisher's. |
| `rss/bbc-technology.xml` | The BBC's technology news feed | The BBC's, under [the BBC's terms of use](https://www.bbc.co.uk/usingthebbc/terms). |
| `rss/flask-releases.xml` | GitHub's feed of Flask's releases | Published by GitHub; the release notes are the Flask project's, under its [BSD-3-Clause licence](https://github.com/pallets/flask/blob/main/LICENSE.txt). |
