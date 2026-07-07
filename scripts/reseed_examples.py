"""Force a reconcile of the built-in example fixtures, without a server restart.

The same reconcile that runs at startup when
``DeploymentConfig.executor.seed_builtin_examples`` is on (see
``ghsci.api.builtin_examples.reconcile_builtin_examples``): seed the Las Palmas
example if absent, heal its draft to the frozen ``las_palmas_example_config()``,
and wipe any data built from a superseded config. Recompute is lazy — open the
example in the web UI and Explore auto-applies.

Run it after editing the example's code definition to push the change into a
local DB immediately:

    make reseed-examples          # or: python -m scripts.reseed_examples

DuckDB is single-writer per file, so stop any running API against the same
``data_dir`` first (on the deploy box the CI-gated restart runs the startup path
instead).
"""

from __future__ import annotations

from ghsci.api.builtin_examples import reconcile_builtin_examples
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.manager import StorageManager


def main() -> None:
    deployment = DeploymentConfig()
    backend = StorageManager(deployment=deployment).open_global_backend()
    try:
        reconcile_builtin_examples(backend)
    finally:
        close = getattr(backend, "close", None)
        if callable(close):
            close()
    print("Built-in example fixtures reconciled.")


if __name__ == "__main__":
    main()
