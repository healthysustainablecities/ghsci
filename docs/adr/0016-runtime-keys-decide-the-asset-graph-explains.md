# 16. The runtime keys decide what runs; the asset graph only explains it

- **Status:** Accepted — 2026-10-28. Landed with the plan "recompute only what a settings change affects":
  - consumers bind to their own run's upstream sets, and removing a source retires its outputs (#802);
  - each loader keyed on its own code and on what its upstreams stored (#800);
  - phase fingerprints over each phase's own nodes' settings identities (#831);
  - cheaper reuse: lazy `applied`, scoped row-path sweeps (#837);
  - artifact reuse across generations (#806);
  - this read model and the preview (`assets/`).
- **Deciders:** Rossano (owner)
- **Related:**
  - `src/ghsci/assets/graph.py`, `src/ghsci/assets/impact.py`
  - `src/ghsci/api/analysis_state.py` (`AnalysisComponentState.affected`)
  - `src/ghsci/loaders/_ingestion.py` (`params_for_key`), `src/ghsci/indicators/config.py` (`effective_params_json`), `src/ghsci/orchestration/resolver/apply_resolution.py` (`loader_settings_identities`)
  - ADR 0003 (the server-owned workflow, its phase fingerprints and publication)

## Context

Adding one GTFS feed to Mexico City recomputed the street network, the grid, the sample points and all 70 indicators: about 40 minutes for a change that needs about 6. The cause was not the settings change but the identities: one code hash over every loader, and phase fingerprints over hand-picked config sections that each embedded the phases before them.

Two designs could make a run do only what a change affects.

1. **Planner-driven execution.** A graph of assets decides, before the run, which nodes to execute; the rest are carried forward. REIMAGINA (r041) works this way. It has no runtime reuse, so its graph has to decide.
2. **An action cache.** Every node already has a reuse key (the loaders' idempotency key, the indicators' reuse key and fingerprint). A node whose key hits does no work. Make the keys accurate (each node's own code, its own settings, what its inputs stored), and the run does only the affected work without anyone deciding it in advance. This is how Bazel, Buck2 and Nix key actions, with early cutoff as in Shake.

## Decision

1. **The runtime reuse keys are the only authority over what does work.** A node's key is its own code, its own settings slice (`params_for_key`, `effective_params_json`) and the identities of what its inputs stored. A hit does no work. An upstream that re-derives identical data keeps its identity, so its consumers hit (early cutoff).
2. **The asset graph is a read model.** `assets/graph.py` derives the nodes and edges from the code: the project's own loader plan, the indicators the planner would schedule on that plan (the planner's rule, with the plan standing for the project database, which the read model does not open) and the report's indicators. `assets/impact.py` compares the draft with what each phase's current output was built from, through the same settings identities, and tags each node `will_update` or `will_check`. The Analysis page shows that list before Run. It never decides what runs: a mistake in it can make the preview wrong, never a result. Where it cannot know (no build to compare with, other deployed code), it says `will_check`, never "unchanged". An import contract keeps everything below the delivery layer from importing it.
3. **Phases, the task DAG, publication and the workflow API are unchanged.** A phase still runs whole; its nodes decide by their keys.

## Why not planner-driven execution

A second authority would need, in the orchestrator, stored plans, subset DAGs, carry-forward publishing and exemptions from pruning, to save about a second per unaffected node that the keys already reuse. It would also be a second answer to "is this node current?", and two answers disagreeing is the class of bug ADR 0003 removed. From REIMAGINA this design keeps what does not need execution authority: the graph is derived from code registries, an output with no recorded provenance counts as stale, causes are chained, and edges are part of a node's identity.

## Consequences

- A change runs only the affected nodes, decided where the work is.
- The preview is advisory and conservative. After a deploy, a node is `will_check` only if its own code moved, and what reads it with it: each loader records its code identity in `ingestion_run.details_json`, each indicator in its result set's `lineage_json["code"]`. A build that recorded none (older runs, the report) is compared by the deployed commit, so all its nodes read `will_check` after any deploy.
- A no-op data preparation still publishes a new generation (the `reused_output_id` step was dropped: rare after the steps above, and its downstream already reuses everything).
