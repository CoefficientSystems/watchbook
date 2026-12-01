"""Comparing and tidying field values, as the store keeps them.

Shared by proposing, deciding, staleness and the CLI, so none of them has to
import another's module for a helper.
"""

import json
from collections.abc import Mapping

from watchbook.core.validate import has_value
from watchbook.store.interface import JSON

__all__ = ["has_value", "same_value", "without_empty"]


def same_value(a: JSON, b: JSON) -> bool:
    """Equal as JSON, with every kind of empty value counting as none."""
    if not has_value(a) and not has_value(b):
        return True
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def without_empty(data: Mapping[str, JSON]) -> dict[str, JSON]:
    """``data`` without the fields that hold no value, the shape the store keeps."""
    return {name: value for name, value in data.items() if has_value(value)}
