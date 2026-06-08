"""Las Palmas legacy-v0 parity harness (M10.6.3+).

Per ``docs/architecture/M10_LEGACY_PARITY_PLAN.md``: these tests
run the v2 indicator chain against the real Las Palmas inputs from the legacy
checkout at ``/Users/rschifan/Desktop/projects/global-indicators/`` and compare
against the legacy reference outputs (CSV + GPKG) at
``/Users/rschifan/Desktop/projects/ghsci-example/example_ES_Las_Palmas_2023/``.

Mark all tests in this directory with ``@pytest.mark.parity`` so
they're opt-in (slow; require both checkouts).

Run with::

    make test-parity   # added in M10.6.3 alongside the harness
    pytest -m parity   # equivalent direct invocation
"""
