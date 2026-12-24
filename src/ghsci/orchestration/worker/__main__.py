"""``python -m ghsci.orchestration.worker``.

The entry point is a package ``__main__`` on purpose: ``multiprocessing``'s
``spawn`` start method re-imports the parent's main module in every child
unless its name ends in ``.__main__``. QuackOSM spawns several children per
PBF conversion; each one re-imported this worker's whole import graph.
"""

import sys

from ghsci.orchestration.worker import main

sys.exit(main())
