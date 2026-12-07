# Raster layers as loaders: dividing what is read from imagery from what is derived

Date: 2026-12-04. Status: design, eleventh version, for the owner's approval. Nothing
is built. Seven reviews against the code are integrated; the last two found no blocker.

Words used with one meaning here: a **layer** is a stored raster (a map layer is called
"map layer"); a **source row** is a row of the project's source catalog; the **Details
panel** is the interface's list of a run's steps, and a run's **details** are what a
loader records about one run.

## Why

For OpenStreetMap, population and GTFS the app shows apart what is obtained and what is
derived from it. Green space and urban heat do not: one step each ("Extract greenery",
"Measure urban heat") searches scenes, reads them, builds a raster and computes the
index. The rasters they build (the year's NDVI, the hot season's surface temperature)
are hidden: not listed, not on the map, not usable by another index.

The owner's requirements:

1. Obtaining a source and extracting a concept from it are different things and must be
   divided coherently, as for the rest of the app.
2. A layer such as NDVI is saved, cropped to the study area, shown on the map, and
   reused by any index that needs it.
3. Today green and heat each read their own NDVI by their own recipe. That must be
   correct now, and the design must adapt when the recipes are made uniform.
4. Modular, no duplicated logic, no duplicated work.

The project's standing rule also applies: what is computed today is implemented as it
is, and improvements are proposed in a focused method review
([`METHOD_REVIEW_SATELLITE_LAYERS.md`](../../architecture/METHOD_REVIEW_SATELLITE_LAYERS.md)).
This design changes no rule by which a value is computed. One cost is stated under
"Costs": each layer is built once more after the split.

## Facts the design rests on

Checked in the code on 2026-12-03 and 2026-12-04.

- **Two precedents exist.** `NetworkLoader` builds a large artifact, emits one small
  "sentinel" feature that carries its paths and description, and keeps the facts of the
  build in a `meta.json` inside the artifact, so the sentinel is the same whether the
  artifact was built or found (`loaders/builtins/network.py`). `GreennessLoader`
  already keeps its composite in the per-project durable store and declares it a
  required artifact, which protects it from the run's clean-up and rebuilds it when
  missing (`greenness.py`, `runner.py`). A layer loader is the two together.
- **Upstream results already reach a loader's key.** `resolve_runtime_params(params,
  upstreams)` is how the region's bounds reach green's parameters today, and a loader is
  keyed on what its upstreams stored (ADR 0016).
- **The resolver decides which loaders a project has** (`apply_resolution.py`), from its
  settings, before the run.
- **The scene search is already a loader hook** (`resolve_source_with_context`), run on
  every apply and part of the reuse key.
- **The map already names a raster transport** (`api/layer_registry.py`
  `TransportHint`, `RenderAs`), not yet used.
- **Reuse is tracked per feature type.** A loader's output identity moves when a
  feature of a type it produces is inserted or retired; rewriting an identical feature
  moves nothing (`storage/duckdb/feature.py`). The asset graph and the indicator planner
  assume one producer per type.
- **A blocked optional loader fails the run today.** A loader's own failure counts only
  if it is required (`orchestrator.py`, `loader_failed or spec.required`), but a loader
  skipped because its upstream failed counts always. Every upstream of an optional loader
  is itself required today, so the run fails either way and the case never arose.
- **Saved layers are small.** Measured in six city runs: 0.2 to 5 MB each, under 10 MB
  for a city.

## The design in one sentence

Each raster that an index reads becomes a loader of its own, built on the network
loader's pattern; the index loaders name it as an upstream and only extract.

### 1. Layer loaders

A layer loader is an ordinary loader (`provider="derived"`, one `derive` step,
`required=False`). The code that searches scenes and builds a composite moves into it
from `GreennessLoader` and `UrbanHeatLoader`: same readers, same order, same key
material (for the legacy green raster that includes the method and the region's exact
shape, as today).

Each layer loader has a feature type of its own and always emits exactly one sentinel
feature of it. Its geometry is the acquisition region the loader was given, as the
network sentinel's is the region.

```
path             the GeoTIFF in the loader's per-project durable store
bands            names, in file order: ["ndvi", "ndvi_count"]
grid             CRS, corner, pixel size, shape
layer_key        the key it was built under
period           first day, day after the last: from this run
method           `ndvi_year` only: the green method it was built by
season           hot-season layers only, from this run: how the season is chosen (the
                 setting), the monthly means and the start month
size_bytes, scene ids, scenes_found, scenes_with_clear_pixels,
scenes_without_cloud_mask
```

Every value is written in the form JSON gives back (lists, not tuples), and the
geometry through the helper the network sentinel uses, because an identical sentinel is
recognised by comparing with what is stored; a tuple, or another encoding of the same
polygon, would make every run replace it and recompute the index.

Each layer loader names `region` as its only upstream. Loaders with the same upstreams
run in alphabetical order, so a layer may be built before OpenStreetMap is processed;
the groups in the Details panel are how steps are shown, not the order they run in.

With no scene found there is no grid, no key and no file (today's loaders return before
computing them): `path`, `grid` and `layer_key` are null, the sentinel carries the
reason, and the geometry, the period, the method and the season are as above.

- **One type per loader**, not one shared type, because reuse is tracked per type: with
  a shared type a new Landsat scene would re-key green. It also gives the map registry,
  the asset graph and the planner the one producer per type they assume.
- **The facts of the build live in a `meta.json` inside the artifact**, a member of it
  as the network's is, and the sentinel is written from it. A run that finds the layer
  then writes the same feature as the run that built it, and nothing downstream is
  re-keyed. This is new for the two facts that exist only while building (scenes with
  clear pixels, scenes without a cloud mask): today a run that finds the composite
  leaves them out of its details.
- **The period is the exception: it comes from the run, not from `meta.json`.** The
  file's key holds the scenes and the grid, not the window that found them (as today),
  so two windows that return the same scenes share one file. The file is right for
  both; the period is not. The window is what the loader's source hook returns, which
  reaches `derive` and is part of the loader's own reuse identity, as it is for
  `UrbanHeatLoader` today (green's year is a parameter, also in the identity). So a
  moved window with unchanged scenes runs the layer loader again, finds the file,
  rewrites the sentinel, and the index recomputes and stores the right season.
- **A rebuilt file always recomputes its index.** With the cache catalog bound, as every
  real run has it, every build lands in a new folder (`cache/artifacts.py`), so the path
  on the sentinel changes, the sentinel is replaced and the index runs again; where its
  values come out the same, the writes are no-ops. That keeps raster and observations
  in agreement across two loaders once the index loader has run, as one loader does
  today, with no hash on the sentinel. (Without a catalog, as in most unit tests, a
  build lands in the same folder; the test of this rule binds one.) It matters for the legacy recipe, which
  lists Google's bucket for cloud masks at build time (`legacy_ee._classi_href`): a
  rebuilt legacy file can differ in pixels.
- **Always one feature.** With no scene the sentinel says so and carries no path, and
  each index loader does what it does today with no scene: green retires its
  observations; heat writes what it still can (the season, density, climate zones, age,
  deprivation) and retires the rest.
- The file is declared a required artifact.
- The scene ids are in `meta.json` and on the sentinel, so what reports them today
  (the details read by `reports/about.py`, the reapply test) still can. Whether the
  composite was built or found stays in the run's details and not on the sentinel.

The layer loaders in this work:

| Role | What it holds | Reads |
|---|---|---|
| `ndvi_year` | the year's NDVI, by the project's green method | Sentinel-2 (the legacy method also reads its cloud masks from Google's public copy) |
| `s2_hot_season` | hot-season NDVI and built-up index | Sentinel-2 |
| `landsat_hot_season` | hot-season surface temperature and albedo | Landsat |

All three are in every plan. A layer loader removed later (when two indices come to
share one) is retired by the pattern provisioning already has for a removed slot.

**One NDVI loader, not one per method.** `ndvi_year` carries both green recipes and
chooses by the `method` setting, exactly as `GreennessLoader` does today. Two loaders,
of which the plan has one, would need an upstream rule the product does not have ("one
of these"): a required upstream is pulled into every plan (`loaders/dag.py`), and a
failed optional upstream lets its dependant run without it.

**The hot season is a function, not a loader.** Today `UrbanHeatLoader` reads CHELSA's
monthly means in its parameter hook and turns them into a window in its source hook,
from today's date, just before the scene search. Each hot-season layer loader does the
same, through one shared function (`imagery/chelsa.py`), so the rule exists once and
each layer's key moves when a season ends.

- **`UrbanHeatLoader` resolves no season of its own.** It reads the period from the two
  sentinels and fails with a plain message if they differ. They can differ only when a
  run crosses midnight UTC on the day after a season ends, between the two layer
  loaders; the next run agrees. Three independent clocks with nothing comparing them
  would store a season one of the layers was not built for.
- **CHELSA is kept.** The twelve monthly means go in the shared download store, keyed by
  the region's exact unbuffered geometry (what is read today, and not the acquisition
  region) and CHELSA's version, so they are read once per region where today they are
  read on every run (with the cache turned off: twice per run, once per layer loader).
  A mean that is not a finite number stops the layer loader with a plain message: on
  the sentinel it would never compare equal to itself, so heat would recompute on every
  run. Today such a mean silently gives a season starting in January; whether CHELSA
  has such gaps over a whole city is not known. A version of CHELSA does not change, so the hook reads only
  when the store has no entry, whatever the run's update mode (the hook is told one
  yes-or-no, not the mode); clearing downloads in Settings, or the store's own pruning,
  makes it read again. The store's folder reaches the hook as the population's and the
  timetables' do: the three `fetch_cache_*` parameters, already left out of the key,
  declared on both loaders and filled by the resolver from a keyword that its four
  callers each pass (the route, the worker, the settings-only path, the run launcher);
  the keyword is new, beside the population's and the timetables'.

Not in this work: the climate zone map, the age structure and the deprivation index.
None is a stored raster today (the first is clipped to a lattice that `UrbanHeatLoader`
computes; the other two are read into memory), so making them layers is new behaviour,
not a move. They stay inside `UrbanHeatLoader` and can follow the same pattern later.

Shared code lives in one module, `ghsci/imagery/layers.py`: build a layer through the
artifact cache with its `meta.json`, write its sentinel, and read a layer back from an
upstream result (`Layer.path`, `Layer.band(name)`, `Layer.count(name)`, `Layer.key`,
`Layer.meta`). A layer loader is then a short class: its search, its reader, its grid.

**One change to the orchestrator.** A loader that is skipped because a required upstream
failed fails the run only if it is itself required, as a loader's own failure already
does. (Only that branch: the one for a failed download step stays as it is; no layer
has a download step.) Each index loader names its layers as required upstreams, so an imagery outage
gives: the layer failed, the index loader skipped, the run "partial", the earlier values
kept. Today it gives the index loader failed, the run "partial", the values kept. The
index loader never runs without its layer, so "no layer" cannot be mistaken for "no
scene" and retire its observations. The review checked that this changes no existing
chain: only green and heat are optional loaders, and both are leaves.

### 2. Index loaders extract

`GreennessLoader` names `ndvi_year` as a required upstream. `UrbanHeatLoader` names the
two hot-season layers. Each reads its layers through
`layers.py` and does zonal statistics and its own arithmetic. They no longer search
scenes, call a scene reader or build a composite. (The zonal rules that live beside the
readers, such as legacy's `centre_means`, stay where they are and stay theirs to call.)

What an index reports about its inputs (the lineage `composite` key on green's
observations, the scene ids and counts in its details) it copies from the layer's
sentinel, so those records keep their content, except what is a fact of the layer's own
run and moves to its details: whether the composite was built or found, the recipe
version, the catalogue address searched (nothing but tests reads these three). Heat's
recipe version stays one constant shared by the two hot-season layers and
`UrbanHeatLoader`, whose climate-zone clip is keyed on it. `UrbanHeatLoader` keeps its own source
hook for what is still its own: whether the deployment holds GRDI, which is in its key
today and stays there.

**Each setting is read where it is used**; what an index needs to know about its layer
it reads from the sentinel, and where two loaders need the same setting the resolver
passes the same value to both. That decides the parameters, which decide the reuse keys
and the settings fingerprint:

| Loader | Keeps |
|---|---|
| `ndvi_year` | method, year, metric CRS, pixel size, acquisition region, catalogue address and collection, cloud limit |
| `GreennessLoader` | NDVI threshold, the region. Method comes from the sentinel, and the year too: the first year of its period, as an integer, as it is written in lineage today. |
| `s2_hot_season`, `landsat_hot_season` | year, how the season is chosen and its start month, acquisition region, the region (CHELSA is read over it), the CHELSA store; Sentinel-2's also the catalogue address, collection and cloud limit |
| `UrbanHeatLoader` | year (for the age structure: the season on the sentinels can be an earlier year's), scale, metric CRS, the region and the acquisition region (for its lattice, age and deprivation). The season comes from the sentinels. |

A change of green method or of heat's season is then a change of the layer loader's
settings: the "what will update" preview names the layer as updating and the index as
to be checked, where today it names the index as updating.

The acquisition bounds, which today each index's hook derives from the region for the
scene search, are derived by the layer loaders' hooks instead.

### 3. The run and the interface

The plan is the loader chain, as today, with the layer loaders in it. No new kind of
task, no new scheduling: order comes from `upstream_loaders`, and everything in the
chain stays serial, so two imagery builds never overlap.

```
Sources
  OpenStreetMap                               Cached
  Population                                  84 MB
Layers
  NDVI, year (Sentinel-2)                     1 min 25 s
  Vegetation and built-up, hot season (Sentinel-2)   40 s
  Surface temperature, hot season (Landsat)   35 s
Processing
  Measure vegetation greenness                3 s
  Measure urban heat                          9 s
```

- "Sources" keeps its meaning: a file downloaded before a loader runs. Imagery is read
  by window, never downloaded as files, so its rows are the layers.
- A layer row shows what a processing row shows today: running, then a duration. (Today
  only download rows can read "Cached".)
- The frontend names steps from three tables keyed by loader role (`STEPS`,
  `LOADER_ORDER`, `LOADER_NOUNS` in `workflow/vocabulary.ts`). This work adds the three
  roles to them, and one more list for the "Layers" group. Serving names, order and
  group from the backend, which would remove all four, is worth doing and is proposed as
  separate work; it is not hidden inside this one.
- What a layer holds (period, scenes, size) is on the Data page, not in the Details
  panel.

### 4. Credits and the Data page

- **Credits do not change in this work.** `greenness` and `urban_heat` stay the credited
  source rows with the text they have, which names the imagery; the three layer loaders
  get source rows that are not credited. A source row must carry a title, an
  attribution and a licence: theirs name the dataset read (Sentinel-2, Landsat). One
  place lists every row's attribution, the record kept for each tile archive, so those
  two names are added there; nothing reads that list. What the app credits stays
  true, and no project's credits depend on whether it has been run again.
  Crediting each dataset once, from one written citation, is worth doing and is
  proposed as separate work. The reviews showed what it takes: source rows are never
  rewritten and are written at the start of a run, so a changed citation is a second
  row, and the credits and the report read rows by slot.
- **Data page.** *Replaced on 2026-12-07 by the owner's ruling: the page lists the
  datasets the scenes come from, not the composites
  (`2026-12-07-data-page-remote-reads-design.md`). As first written:* A "Layers" block, read from the project's current sentinel features of
  the layer types: name, period, scenes used, size, and the indices that name it as
  upstream. It is an addition to the assets route; the file recorder is not changed,
  and the size comes from the sentinel, not from the file system.

### 5. The map

Each layer type gets its own entry in the map's layer registry (the registry is keyed by
type, and already names a raster transport), with its band and colour ramp. The tile
route serves that band of the layer's file. The library that cuts raster tiles is chosen
with evidence in that stage. Nothing before this stage depends on it.

## How it adapts when recipes are made uniform

Sharing is naming the same upstream.

- **Same recipe, same period.** Green and heat both name one layer loader. One build,
  one file, one row. The change is the upstream each index names and the
  band it reads, plus removing the loader no longer used.
- **Same recipe, different periods** (green's year, heat's season). They still need two
  layers, so two loaders of the same recipe. They share the image downloads through the
  block store (a uniform recipe would use it; legacy's green recipe does not), not the
  pixels. Sharing the pixels needs a layer kept per month and a
  pixel grid that does not depend on the scenes found, which changes values: the method
  review, point 5. If that is decided, it is a change inside the layer loader and
  `layers.py`; the index loaders already read through `Layer`.

So the first case is a change of declaration. The second is a method decision first.
The design does not claim more than that.

## Approaches considered

- **Patch per loader**: a download hook for green and heat. The rasters stay hidden.
- **A download step for raw scenes** (first version). The readers choose what to fetch
  from pixels already read, so a download-only step runs the read twice; the legacy
  recipe's raw pixels do not fit the store.
- **Layers kept per month in a shared store** (second version). Year and season cannot
  share while the grid follows the scenes; a shared kept store does not exist.
- **Dataset, search and layer steps beside the loaders** (third version). Steps are
  fixed before a run starts, but a layer's area and period are known only during it;
  such a step has no context, no key, no owner, no failure path.
- **Layers as loaders (chosen).** Rejected early as "pixels are not features". The
  network loader shows the answer: the artifact is the product, a small feature points
  to it. Its write-ups got details wrong that the reviews corrected: one feature
  type for all layers, built-or-found on the sentinel, three inputs that are not rasters
  today, a loader per green method, a loader for the season, a change of credits, a
  hash on the sentinel, keeping the files built before the split.

## Not goals

- Changing any index, threshold, recipe, key material or scene selection.
- A layer per month; sharing pixels between a year and a season.
- Choosing an imagery provider in the interface.
- Download steps for imagery.
- Climate zones, age structure and deprivation as layers.
- Moving titles and step order from the frontend tables to the backend. It is worth
  doing and independent; it is proposed as separate work.
- Changing credits or citations (section 4).

## What would make this a failure

- An index loader that still searches scenes or builds a composite.
- Composite-building logic in two places.
- A green or heat value that changes on the pinned scenes of stage 0, or on a real city
  where scenes and cloud masks are the same before and after.
- A layer that clean-up removes while a current run refers to it.

## Costs, stated

- **Each layer is built once more.** A loader's durable folder is per role
  (`runner.py`), and the cache refuses a file outside the folder it was recorded in, so
  the new loaders cannot find the composites that `greenness` and `urban_heat` built.
  After stages 1 and 2 every project shows its data preparation as out of date (the
  set of loaders is in the settings fingerprint) until it is run again, the built-in
  example included; that run builds the layer. For the legacy green recipe that is a
  year of imagery read again, minutes per city. Heat reads through the shared block
  store, so it is fast where the blocks are still held.
- **A legacy green value can move in that rebuild**, with no fault in the code, if
  Google has since published another copy of a scene's cloud mask: the same is true
  today of "Refresh sources" and of any new project. Where the file comes out the same,
  the observations are identical, the writes are no-ops and nothing downstream
  recomputes. Avoiding the rebuild means moving each project's files and cache records
  to the new role at deploy; it was weighed and left out as more machinery than the
  risk is worth. It is the owner's to overturn.
- A loader's code identity covers the shared loader and storage code, so any stage that
  edits those re-keys every loader of every project, as any such change does today.
- **Deploy with no run in flight.** Stages 1 and 2 change the plan of the
  data-preparation phase. A phase that already has its tasks when the deploy happens is
  refused when it is planned again, ends as failed with a general "worker exited"
  message (the reason, "replanned task DAG differs", is in the server log only), and
  the user starts the run again; one not yet planned is unaffected. ADR 0003 asks for a
  version bump on such a change. It is deliberately not made: the registry holds one
  version per phase and the service checks every unfinished workflow against it at
  start-up, so a bump with a run in flight would keep the service from starting. Every
  earlier change of plan shipped the same way. Stage 1 records the deviation in
  ADR 0003; making plan changes safe across a deploy is work of its own.
- Tests that pin the roster change with it: the loader specification parity list, the
  asset graph test, the resolver chain test, the frontend vocabulary test. So do the
  custom-areas test that lists the loaders reading the network (the layer loaders join
  it, or they search live), the tests that run green or heat through the runner with
  their own list of sources (each needs the layer's), the two perf probes that import
  loader internals, and the step names in the three message files.
- The plan grows by three loaders. Each adds a row to the Details panel, an ingestion
  run, a feature type (with its id parameter and its entry in the resolver's list of
  settings-only ids), a source slot, a loader specification file and an entry in the
  frontend tables.
- The tests of green and heat that call `derive` directly (contract, unit, live) are
  rewritten for the split. `reports/about.py` reads the two index loaders' details,
  which keep the keys it reads. Heat's loader specification loses the parameters that move
  to the layers.
- The model is applied to the satellite composites. OpenStreetMap and population
  keep their steps as they are; requirement 1 is met for what was asked, not by
  reclassifying the whole chain.

## Checked and holding

The reviews traced these in the code and found them sound.

- Reuse does not re-key every run: a reused loader skips `derive`, rewriting an
  identical sentinel is a no-op, and a type's output identity moves only on an insert
  or a retire.
- A layer's file is protected across loaders: reuse touches it through the catalog, a
  missing file forces a rebuild before the index loader runs, and clean-up is skipped
  when any loader failed.
- The orchestrator change alters no existing chain, and it is enough: the workflow layer
  already treats a skipped optional task as a warning, and a task's `required` flag
  comes from the loader's specification.
- A required upstream is pulled into the plan; green and heat are in every plan.
- The composite adds scenes in order, so its sums repeat; its bands are means then
  counts, as heat's readers expect.
- Every observation of green and of heat that comes from imagery can be computed from
  the layer files alone,
  and everything heat writes about the season has a source on the sentinels.
- No sentinel leaks: every reader of features found is keyed by type, the layers
  manifest lists registered types only, tiles of an unregistered type are refused.
- A repair runs `derive` and rewrites the sentinel.
- Clean-up of a project's files goes by last use, not by which loader made them; a
  default run does not force a refresh.
- A sentinel without a file needs no repair and passes reuse.
- The three new types need no migration; provisioning creates types.
- The "what will update" preview shows the new loaders as changed code, not changed
  settings.
- There is no Postgres adapter in the product today.
- The scenario overlay merges only the user's changes; no reader takes features of
  every type.
- The composites left in the old `greenness` and `urban_heat` folders are not orphaned:
  the first complete run retires them, and the shared cache's garbage collection
  removes the files after its grace period (24 hours).
- A rebuild of heat or of reviewed green from the same scenes gives the same file:
  scene lists are sorted, passes and tiles keep request order, sums add in order.
- "Refresh sources" reads each layer's scenes once.
- After an outage the earlier green and heat values still schedule their indicators, as
  today.

## Delivery, in stages

Each is one pull request, leaves the app working, and carries its tests and the loader
specs of the loaders it touches or adds.

0. **Pin the values.** Before any code moves: tests that run today's loaders on
   synthetic scenes and record every observation they write: green under each of its
   two methods, and heat. They are the reference the next two stages must reproduce.
1. **Green.** `layers.py`, `ndvi_year` with its type, source row and specification;
   `GreennessLoader` reduced to extraction; the orchestrator change; the "Layers"
   group; the note in ADR 0003. Heat is untouched: the two share only `ghsci/imagery`.
2. **Heat.** The two hot-season layers; the season function shared and CHELSA kept;
   `UrbanHeatLoader` reduced to extraction of them.
3. **Data page.** The layers block. The assets route lists files only today, so this is
   a second kind of row and gets a short design of its own.
4. **Map.** *Built on 2026-12-07 without tiles: a city's file is small enough to send
   whole (`2026-12-07-map-raster-layers-design.md`). As first written:* Raster tiles of a layer. The registry names a raster transport but nothing
   implements one, and two of the three files hold two value bands against one
   presentation per type; this stage gets a short design of its own.
5. **Documents.** A new ADR for this model; ADR 0019 and `CACHING.md` brought in line
   (`05_DATA_PIPELINE.md` lists the loaders, so it changes with stages 1 and 2); the method review kept current. (`CLAUDE.md` is not
   in the repository, so its stale note on optional upstreams is the owner's to
   change.)

## Gates

- **Values.** The observations pinned in stage 0 are reproduced exactly by the split
  loaders in stages 1 and 2. That is the exact gate. On real data the existing live
  tests are weaker: green's compares two cities with legacy within a tolerance, heat's
  checks ranges. So green and heat each get one before-and-after run of a city from
  scratch space, with the scene ids compared first, so that a moved list is not read as
  a moved value. For legacy green the cloud-mask addresses are compared too, by a
  scratch script around `legacy_ee._classi_href`: no run records them.
- **No second builder.** A test runs each index loader with the scene search, the scene
  readers and the composite builder replaced by functions that fail.
- **Existing projects.** A project prepared before the stage, run after it, builds each
  layer once; with scenes and cloud masks unchanged, no green or heat observation is
  rewritten. Its credits are the same before and after.
- **Reuse.** A second run with nothing changed writes no feature and builds no layer;
  a new scene for one layer re-keys only what reads that layer; removing a layer's file
  rebuilds it on the next run, the index runs again, and identical values are not
  rewritten (tested with a cache catalog bound); a season window that moves with the same scenes builds nothing and stores the
  new period.
- **One season.** With the two hot-season sentinels carrying different periods,
  `UrbanHeatLoader` fails and writes nothing.
- **Outage.** With the scene search failing, the run ends "partial", the rest complete,
  and the earlier green and heat observations are still current.
- **Sharing.** A test plan with two extraction loaders naming one layer loader builds
  the layer once.

## Left to the builder

- Class, type and attribute names.
- The wording of titles.
