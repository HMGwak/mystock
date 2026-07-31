"""Top-level pytest configuration.

No shared fixtures live here: unit tests build their own tmp state inline,
and the compute-engine fixture shared across integration tests lives in
``tests/integration/conftest.py`` (scoped to where it's used).
"""
