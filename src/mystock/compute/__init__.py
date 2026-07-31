"""Compute layer: account mapping, formula catalog, and the compute engine.

account_mapping.py resolves DART account rows to canonical metrics;
terms.py/definitions.py hold the term-resolution engine and shared formula
shapes that the per-indicator modules under l2a/formula/ (and, later,
l2b/) instantiate; catalog.py assembles the static indicator list;
reader.py/engine.py select snapshot-scoped L1 facts and publish
l2_compute_run + l2_indicator_value rows.
"""
