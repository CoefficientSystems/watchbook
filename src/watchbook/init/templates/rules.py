"""Derived-field rules for this register.

A field marked ``derived: true`` in the schema is computed on read by the rule
registered for ``<table>.<field>``, and never stored (see Watchbook's
docs/formats.md). Rules are plain Python: no model calls.
"""
