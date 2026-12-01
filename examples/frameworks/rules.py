"""Derived-field rules for the example register.

A rule is registered for ``<table>.<field>`` and computes that derived field on
read (see docs/formats.md). Until the engine provides ``watchbook.rule``, a
stand-in decorator records each rule in ``RULES`` so the example's build script
and tests can call it. When the engine gains ``watchbook.rule``, a guard test
fails until the stand-in, build_xlsx.py and the tests move to the engine's lookup.
"""

from collections.abc import Callable, Mapping
from typing import Any

import watchbook

Rule = Callable[..., Any]
RULES: dict[str, Rule] = {}


def _register(target: str) -> Callable[[Rule], Rule]:
    def decorate(fn: Rule) -> Rule:
        RULES[target] = fn
        return fn

    return decorate


rule: Callable[[str], Callable[[Rule], Rule]] = getattr(watchbook, "rule", _register)


@rule("frameworks.licence_class")
def licence_class(record: Mapping[str, Any], store: Any) -> str | None:
    licence = store.get(record["licence"]) if record.get("licence") else None
    if licence is None:
        return None
    return "permissive" if licence["permissive"] else "copyleft or other"
