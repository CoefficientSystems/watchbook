"""Record the source pages behind the example register as test fixtures.

Fetches every URL in ../evidence.yaml and quote_cases.yaml, then saves the raw
bodies under pages/, writes manifest.json and removes pages no longer listed.
Nothing is written unless every fetch succeeds: a URL may return an error
status or a non-text body only if a quote case expects ``fetch_failed`` for it.
Run it only to add or refresh fixtures:

    uv run python examples/frameworks/fixtures/record.py             # re-fetch everything
    uv run python examples/frameworks/fixtures/record.py --new-only  # fetch only new URLs

Tests never fetch; they read what this script saved.
"""

import datetime
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

import httpx
import yaml

HERE = Path(__file__).parent
PAGES = HERE / "pages"
MANIFEST = HERE / "manifest.json"
USER_AGENT = "watchbook-fixture-recorder (+https://github.com/CoefficientSystems/watchbook)"
EXTENSIONS = {
    "text/html": ".html",
    "application/json": ".json",
    "text/plain": ".txt",
    "image/png": ".png",
}
TEXT_TYPES = {"text/html", "application/json", "text/plain"}


def load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text())


def urls() -> tuple[list[str], set[str]]:
    """All recorded URLs, and the ones allowed to fail."""
    evidence = load_yaml(HERE.parent / "evidence.yaml")
    cases = load_yaml(HERE / "quote_cases.yaml")
    allowed = {case["url"] for case in cases if case["expect"] == "fetch_failed"}
    return sorted({item["url"] for item in evidence + cases}), allowed


def file_name(url: str, content_type: str) -> str:
    stem = re.sub(r"^https?://", "", url).rstrip("/")
    stem = re.sub(r"[^A-Za-z0-9.-]+", "_", stem)
    extension = EXTENSIONS.get(content_type, ".bin")
    return stem if stem.endswith(extension) else stem + extension


def fetch(client: httpx.Client, url: str, may_fail: bool, today: str) -> tuple[dict, bytes]:
    response = client.get(url)
    content_type = response.headers.get("content-type", "").split(";")[0].strip()
    usable = response.status_code == 200 and content_type in TEXT_TYPES
    if not usable and not may_fail:
        raise SystemExit(f"{url}: {response.status_code} {content_type}; nothing written")
    entry = {
        "url": url,
        "final_url": str(response.url),
        "file": f"pages/{file_name(url, content_type)}",
        "status": response.status_code,
        "content_type": content_type,
        "sha256": hashlib.sha256(response.content).hexdigest(),
        "fetched_on": today,
    }
    print(response.status_code, url)
    return entry, response.content


def main(new_only: bool = False) -> None:
    today = datetime.datetime.now(datetime.UTC).date().isoformat()
    existing: dict[str, dict] = {}
    if new_only and MANIFEST.exists():
        existing = {entry["url"]: entry for entry in json.loads(MANIFEST.read_text())}
    wanted, allowed = urls()

    manifest: list[dict] = []
    bodies: dict[str, bytes] = {}
    with httpx.Client(
        headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=30
    ) as client:
        for url in wanted:
            if url in existing:
                manifest.append(existing[url])
                continue
            entry, body = fetch(client, url, url in allowed, today)
            manifest.append(entry)
            bodies[entry["file"]] = body

    files = [entry["file"] for entry in manifest]
    clashes = sorted({name for name in files if files.count(name) > 1})
    if clashes:
        raise SystemExit(f"several URLs map to the same file: {clashes}; nothing written")

    PAGES.mkdir(exist_ok=True)
    for name, body in bodies.items():
        (HERE / name).write_bytes(body)
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n")
    recorded = {Path(name).name for name in files}
    for page in PAGES.iterdir():
        if page.name not in recorded:
            page.unlink()
            print("removed stale", page.name)


if __name__ == "__main__":
    main(new_only="--new-only" in sys.argv[1:])
