"""JSON Schemas of the config and schema formats, for editor autocomplete.

The files ship in the package next to this module. A test fails when they drift
from the models; regenerate them with:

    uv run python -m watchbook.schema.jsonschema

To use one in an editor with the YAML language server, start a schema file with:

    # yaml-language-server: $schema=<path or URL to watchbook-schema-1.json>
"""

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from watchbook.schema.models import ProjectConfig, SchemaFile

HERE = Path(__file__).parent
MODELS: dict[str, type[BaseModel]] = {
    "watchbook-config-1.json": ProjectConfig,
    "watchbook-schema-1.json": SchemaFile,
}


def json_schema(model: type[BaseModel]) -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **model.model_json_schema(by_alias=True),
    }


def render(model: type[BaseModel]) -> str:
    return json.dumps(json_schema(model), indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    # The files belong in the source tree; writing them into an installed
    # package would change it behind the package manager's back.
    if not (HERE.parents[2] / "pyproject.toml").is_file():
        raise SystemExit(f"run this from a source checkout of watchbook, not from {HERE}")
    for name, model in MODELS.items():
        (HERE / name).write_text(render(model), encoding="utf-8")
        print("wrote", HERE / name)


if __name__ == "__main__":
    main()
