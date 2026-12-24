"""Spatial core — geometry + network-artifact helpers shared across subsystems.

Owned by neither loaders nor indicators: both consume it (NetworkLoader /
SamplePointLoader on the ingest side; the accessibility producers + covariates
on the compute side), so it lives in a neutral package. This placement is
load-bearing for cache correctness: ``ghsci.indicators._input_fingerprint``
hashes this package into every indicator's code-identity term, so editing any
module here busts the indicator result cache exactly like an in-package edit —
no per-module allowlist to keep in sync.

This package never imports ``ghsci.indicators`` (import-linter, ``pyproject.toml``).
Its imports from ``ghsci.loaders`` are the light key modules (``_heat_keys``,
``_custom_area_file``), the region the reporting scope reads, and the profile
resolver, deferred into a function. Entry points that need the
indicators' or loaders' shapes wrap these helpers on their own side, e.g.
``loaders/builtins/_network_result.py``.
"""
