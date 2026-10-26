"""Run launching — the application service layer between HTTP and workflow.

These modules used to live under ``ghsci.api``, which inverted the layering:
``workflow/`` (the durable engine) imported the delivery layer to reuse "one
launch path, not two", so the domain could not be reasoned about — or tested —
without the HTTP package. The reuse rationale was sound; the address was not.
``ghsci.launch`` is that neutral address: no FastAPI imports, consumed by
``api`` (route wiring) and ``workflow`` (phase thunks + relaunch). The
``RunLauncher`` registry is the ADR-0007 edition seam ``queue.backend``
selects from; today only ``local`` registers (``ghsci_server`` adds its queue
launcher when that lands).

Contents:

- :mod:`ghsci.launch.run_launcher` — ``LaunchContext``, path resolution, the
  ``RunLauncher`` port + registry (ADR 0007 P0 seam 3), the local
  subprocess-worker launcher, and the pre-dispatch failure path.
- :mod:`ghsci.launch.data_preparation` — resolve a project's config snapshot
  into the loader-chain inputs an apply run needs.
- :mod:`ghsci.launch.gtfs_link_keys` — the keys of a project's pasted timetable
  links, sealed apart from its configuration when the draft is saved and put
  back only to fetch (the settings page's checks, a run).
- :mod:`ghsci.launch.fingerprints` — ``AnalysisFingerprints``, the freshness
  fingerprint pair shared by ``api.analysis_state`` (producer) and
  ``workflow.freshness`` (consumer); its former home in ``api`` was the last
  forced edge from ``workflow`` into the HTTP package.

Layering rule (enforced by import-linter, ``pyproject.toml``): ``ghsci.api``
may import ``ghsci.launch``; ``ghsci.launch`` must never import ``ghsci.api``.
"""

from ghsci.launch.fingerprints import AnalysisFingerprints

__all__ = ["AnalysisFingerprints"]
