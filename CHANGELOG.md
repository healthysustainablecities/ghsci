# Changelog

One line per deployed build, newest first, keyed by the `code_version` string
(`<git-sha-short>[-dirty]/<package-version>`) that the app reports in
`GET /api/v1/health` and stamps on every run and incident row — and therefore on every
beta report a tester sends. A tester who reported something must be able to find the line
where it was fixed. See [`FEEDBACK.md`](FEEDBACK.md).

Add the line on the day the build ships, not later.

## Unreleased

- A new account starts with no projects, on the page made for that: a form for the first city, and the Las Palmas example beside it (**Use the example** makes your own copy). It used to start with two projects nobody had made, blank until run: a copy of the example and one of the 2025 legacy reference run. Copies already in an account stay and can be deleted. The example's description is shorter.
- Overview: the address search has a clear button. It empties the field, closes the address card, removes the pin and brings the whole city back; so does deleting the text by hand.
- Deploys disturb the site less: a release is built at low priority, so people using the site come first (the switch itself is not slowed). The build also no longer runs compiled code from a folder in `/tmp` that the API could write to. The low priority starts with the deploy after this one.
- An open project page asks the server for less while an analysis runs. The two heaviest status reads now go out every 5 s, not every 1.5 s; the progress bar still moves every 1.5 s, and both are read at once when a phase or the run ends.
- Overview: **Explore in Analysis** is now the panel's main button. Looking up an address zooms the map to its streets; the results map's own fit button brings the whole city back, as does closing the address card. An access share names the walking distance it was scored with, when a project overrides the 500 m, and says so when the score is gradual instead of yes or no (`GET /api/v1/projects/{id}/city-summary` carries it per figure as `walk`). Place names on its maps are now drawn over the coloured squares. The Spanish texts use the glossary's terms; they still await a native speaker's review.
- The Overview is a city profile once a project has results: a map of the longest walk to a daily need (fresh food market, convenience store, any public transport stop) beside the city's headline figures, then up to four topics (walkability and destination access, public transport, open space and green cover, urban heat), each with its figures, how they are measured, and a map where the results have one. A figure the project has not computed, or hides, is left out. During a run the page keeps the previous figures and says so; a project with no results, or whose last run failed, shows the project card. The footer credits the data the project used, as the report and the downloads do. A person can type a street address and read the walking distance from it to those places, to a frequent stop and to open space: `POST /api/v1/projects/{id}/address-lookup`. The address is sent to the configured Nominatim service (`geocoding.endpoint`, by default OpenStreetMap's public one); GHSCI does not store, cache or log it. The comparison with the 25 cities is no longer on the Overview; it stays in the report. `GET /api/v1/projects/{id}/access/{key}/view` accepts the key `daily_needs` (the longest of the three walks) and also names the rasters of the walking map (`distance_raster_key`, `no_result_raster_key`). A link to Analysis with `?metric=<key>` opens on that metric.
- Map layers drawn from rasters appear faster after a pause. The server dropped the threads that draw their tiles after 10 s without work, and each new one spent about 100 ms setting up its map projections; four threads now stay. Access views and the legacy table downloads also no longer hold up every other request while they read the published settings. No value moves.
- The Map layers panel no longer writes "Covered by …" under a layer that another layer or a result hides. The map draws the same as before, and a hidden layer still shows no legend.
- The Data page and `GET /api/v1/projects/{id}/assets` no longer say where the server keeps its files, in both editions. Each file came with its full path (`storage_uri`), shown when hovering its name; the field is gone, and hovering shows the whole file name. `metadata.fetched_from` is now given only when it is a web address: for an OpenStreetMap file supplied by the operator it was a path. `ingest.error` is gone too: it was the raw error text, which can name a path, and it was always empty for a listed file. No project needs a new run.
- The satellite rows in Analysis > Downloads ("Land surface temperature, Surface reflectivity", the Sentinel-2 hot-season row and "NDVI, year") now give the image itself: one GeoTIFF of the stored pixels, every band named (`lst`, `lst_mask`, `albedo`...), the data's credit and period in its tags. They gave a GeoJSON of the image's outline with no pixel value. `GET /api/v1/projects/{id}/layers/{type_slug}/export` answers `image/tiff` for `ndvi_year`, `landsat_hot_season` and `s2_hot_season`, and 404 when the project has no such image. The GeoJSON of a layer, downloaded or drawn, no longer says where the server keeps its files: the satellite images and the street network named their paths, in both editions. No project needs a new run.
- Every analysis run starts faster, and a restart is ready sooner. To tell which stored results are out of date the server hashes its own code, and it parsed the same 300 files thousands of times to do it; it now parses each file once (14.6 s to 4.6 s on the server). Once after this deploy: each project's next run recomputes every step, because the hashing code is itself part of what is hashed. No value moves.
- The ten inputs of the urban heat vulnerability index are now map layers, not indicators: land surface temperature, albedo, hot-season NDVI and NDBI (named so it cannot be read as the Green group's "NDVI, year"), the local climate zone rank, population density, the share of vulnerable people, child dependency, the deprivation index and infant mortality. They sit under Urban heat in the Map layers panel, each with its unit in the legend and the hover (translated), off until switched on. The layer list now names each layer by its own id, so saved layer visibility resets once: only the region starts visible. The nine heat-input metrics (everything but land surface temperature) are removed from the indicator list, Settings > Indicators and the API. A project whose `indicators.display` names one of them fails apply until the entry is removed in Settings > Config (YAML). The city and per-area population-weighted temperature stay indicators, with unchanged values; the per-square temperature is no longer in the indicator list as a grid map, the `heat_lst` layer is its map. The grid download (`/layers/grid_cell/export`) now carries the ten heat values of each square beside its population; a value a project never stored is left out. The report draws its temperature map from the grid layer, and only when the project computed temperature. The maintenance coverage audit counts Population only (heat inputs are blank by design). Every project is recomputed in full after this deploy.
- The home page lists the projects at once after a restart. It worked out for every out-of-date project what a run would redo, which it does not show, and that took 21 s on 2026-12-21, longer than the page allows, so it said "Could not load your projects". A project's own pages do need part of that work, the hashing of the server's code: the API now does it in the background as it starts. No project becomes out of date.
- Signing in is clearer. **Forgot password?** on the sign-in page mails a link (valid 1 hour, one use) to choose a new password; it ends every other session, access token and invitation link, and an administrator still needs the authenticator. A sign-in, password change or token creation that was checking the old password while it changed is now refused; it used to go through. Someone who uses Create account with an address that already has an account is now mailed that they have one, instead of nothing. A refused sign-in reminds people to open the confirmation email first. Password fields on the sign-in, sign-up, confirmation, invitation and reset pages have a Show button. Forgot password? appears where Create account does (SMTP mail and `auth.public_base_url`); no migration.
- The monitor that checks the public site every five minutes runs again. Since #1027 (2026-12-20) it could not open its own script, because the folder it runs from was closed to its user.
- Deploy hardening. Code execution in the API can no longer become root: the API's unit makes `/opt/ghsci` read-only to it except `data/` and `logs/`, releases are built in a home it cannot see, and a rollback record that is not a release id is refused. **One command to run once on an existing box** gives the folder to root (docs/DEPLOY.md, "Who owns `/opt/ghsci`"). The deploy timer no longer clears an admission marker or restarts a watchdog that a person stopped. A deploy that gives up waiting for a long analysis is tried again after 30 minutes instead of being given up on. After an nginx config change the switch checks the site through nginx and rolls back if it is not served.
- Each project chooses, per indicator, whether Analysis shows it, hides it (still computed and downloadable) or does not compute it, under Settings > Indicators (a Show and a Compute switch per indicator). Showing or hiding applies at once and marks nothing out of date; switching off applies at the next run, takes along every indicator that needs it (each says why) and leaves out its results from the lists and downloads. By default 12 of the 42 indicators are hidden: the six comparisons with the 25 cities (legacy's report leaves them out too), the five City profile figures (the Overview card still states population and area) and the urban-heat index's coverage check. **Breaking:** `indicators.disabled` (a list of slugs) is replaced by `indicators.display` (`{metric key: shown | hidden | off}`, only choices that differ from the default); a draft that still has `disabled` no longer validates. `GET /api/v1/projects/{id}/metrics` returns the catalog with each metric's `display`, `default_display`, `needed_by` and `off_reason`; `/catalog/metrics` gains `default_display`, and Compare lists only the metrics shown by default.
- Deploy safety. `deploy.sh --approve-destructive <sha>` now names the held commit and refuses any other, so an approval never ships a newer migration nobody read. A switch that fails after a release with destructive migrations started no longer flips back to the old code (which could corrupt data on the changed schema): the API stays stopped and masked and the deploy pages; restore the database or fix forward (docs/DEPLOY.md, "Restoring the database"). The migration lint also flags `UPDATE` of existing columns and `INSERT OR REPLACE` / `ON CONFLICT DO UPDATE`. A cancelled CI run no longer counts as a passed pull-request check.
- Deploys work again (none shipped since #1024). The frontend build (Vite 8.4.2, Rolldown 1.4.0) could keep a script's file name after the script changed, when a file it imports was renamed (rolldown/rolldown#11694); the server rightly refused to replace the stored file of that name. Vite 8.4.4 (Rolldown 1.5.1) gives the script a new name.
- Analysis map: after a run the map no longer stays empty for every indicator until a reload (a raster layer's hover cleanup threw while the map swapped rasters, which stopped the map's raster list). The walking-distance slider's thumb now sits centred on the dot of the distance it holds, at the ends too.
- Access rework. The `v1` methodology is removed: a project or draft still on it no longer validates. Under every method a map-grid square's access figure is the mean of its street sample points, and a square with no sample point has no value; that is legacy's rule, and in Las Palmas it leaves out 19 % of residents. A project search limit (default 2 km, 500 to 3,000 m) sets how far the nearest-destination search reaches, so stored distances, medians and soft scores move; legacy runs search to 2 km. `grid_distance_*`, the Explore card and the distance map are removed, replaced by a one-row threshold control on the map and view rasters. The access view's answer gains `raster_key`, `destination` and `destination_indefinite` and loses `views_available` and `reason`. The grid label is now "Average access score of the street points (%)". The legacy reference run changes only at 2 boundary junctions (city pub 27.429 → 27.432). Every project rebuilds its street network (and GTFS) at its next data preparation, then needs an analysis run.
- Create account: when the server can send mail, the sign-in page offers Sign in and Create account (needs SMTP mail and `auth.public_base_url`). A colleague whose email an administrator approved types their email and a password once, receives a confirmation email (valid 24 hours, one use), enters that password again and presses **Confirm my account**, and is signed in as a member (asking for the password again means nobody who merely knows an approved address can set the colleague's password); no per-person work for the administrator. Any other address gets the same answer and becomes an ordinary access request. `POST /api/v1/auth/signup` answers 202 for every address (400 for a weak password, not counted against any limit; 404 when mail is not configured), is limited to `auth.signup_max_per_ip_per_hour` (20) per client IP plus the deployment-wide access-request ceiling (charged once per request, whatever the address; an unknown address still becomes an access request, so up to 20 an hour per IP that way), does the address lookup, database write and mail in a background task after answering, and mails at most 3 confirmations per hour per address and client IP and 20 per hour per address in all; every link mailed works side by side (so a request typed by someone else does not kill the colleague's link), and confirming one cancels the others; `POST /api/v1/auth/signup/confirm` takes `{token, password}`, refuses every bad link or wrong password with the same 404 `signup_link_invalid` (a wrong password does not use up the link; 5 wrong tries per link → 429); `GET /api/v1/auth/providers` gains `signup`.
- Every rate limit counted per client address (failed sign-ins and failed access tokens, invite and OAuth requests, access requests) now counts one IPv6 /64 as one sender. A single IPv6 host is usually given a whole /64, so it could take a fresh quota for every request by changing its address. An IPv4-mapped IPv6 address counts as its IPv4 address. IPv4 limits are unchanged; sessions still record the full address. The rate-limit docs no longer claim an nginx `limit_req` layer, which the deploy does not have.
- An administrator can approve a list of emails from Admin > Invitations (one request, up to 30 days of validity). An approved colleague signs in with Google or GitHub, with no invitation link, and gets a member account; an approval never creates an administrator. The sign-in page now leads with Google and GitHub, and Google always shows its account chooser, so a colleague picks the approved address. An over-long validity answers 400 `approval_lifetime_too_long`; each sign-in through an approval is audited with the invitation it used.
- A new project near an existing one no longer downloads the same OpenStreetMap region again. Geofabrik publishes each region's file again every day, so a second project in Piedmont, created a day after Chivasso, downloaded all of nord-ovest (about 570 MB) again for a new checksum. When a new project's area falls in an extract already downloaded for another project, and that copy is at most 15 days old, the project now reads it and is pinned to it. Which extract covers the area is decided as before; only its date can be older. The limit is the OSM loader's `reuse_cached_extract_max_age_days` (`0` always takes the newest). Only a copy another project is pinned to is reused, since the cache never deletes those. "Check for source updates" and "Refresh sources" still take the newest extract, and the project shows when a newer one exists. No value of an existing project moves.
- Explore on each "Access to X" card in the Analysis view: switch from Published (the stored city share) to Explore and pick your own walking-distance threshold (50 m to the search horizon, in 50 m steps), a binary or gradual scoring, the share of people within it or the population-weighted median distance, and the whole city or your custom-area file. Every figure comes from the access view endpoint and is tagged "Exploratory" unless it is the published method; area figures note that they depend on the uploaded file. Zoomed in to one pixel per grid square, the map recolours at the threshold (no new tiles); zoomed out it keeps the classes and says to zoom in. Under `legacy_v4_16` and `v1` Explore is replaced by the reason it is unavailable.
- Access views over the API: `GET /api/v1/projects/{id}/access/{key}/view?unit=region|area:<file_id>&threshold_m=&scoring=&slope=&statistic=` reads a destination's walking distance at another threshold, scoring (binary or soft, with a slope) or statistic (the share of people within reach, or the population-weighted median distance), for the city or the areas of one custom-area file. It is computed on request by the functions the published figures are made by, so at the published parameters (read from the published results, the default for any parameter left out) it returns the stored figures, `exploratory: false`; anything else is `exploratory: true` and is never stored. The answer also gives the search horizon (`horizon_m`) and the project's custom-area files a unit can name (`area_files`). A threshold beyond the search horizon is refused (422). Under `legacy_v4_16` and `v1`, whose map-grid access comes from more than one point per square, views are unavailable: the answer says why, in the reader's language, and holds the published figures. The city summary's figures now carry their own basis note, so under those methods the Overview says the map and the city share use different points. A London-size grid (200,000 squares) answers in about 0.25 s once its data is read; the first view after a data preparation reads it (1.6 s for the city, 0.75 s for an area file).
- Legacy-shaped downloads: the Download panel offers legacy GHSCI's three output tables, `indicators_region`, `indicators_grid` and `indicators_sample_points`, with legacy's column names (`indicators.yml`), as GeoParquet or GeoPackage (`GET /api/v1/projects/{id}/exports/legacy/{layer}?format=geoparquet|gpkg`), under any methodology. They are read from the published generation snapshot, the grid from the published 500 m access scores, not the new walking distances; each file names the methodology and software its results were computed with. Under `legacy_v4_16` the sample-point distances are whole metres in a float column, as legacy writes them. The region names the country and its ISO 3166-1 alpha-2 code, each sample point its grid cell (`grid_id`, its stored containment edge, now also a column of `sample_point_results.parquet`; under `legacy_v4_16` a cell less than 10 % inside has no grid row, as in legacy), and the grid keeps only cells holding a sample point, as legacy does. Left out, because GHSCI holds none: the region's continent and urban-centre covariates, and the sample points' `edge_ogc_fid`; and, except under `legacy_v4_16`, the grid weights a border cell's people by its share inside the region, where legacy kept a cell whole at 10 % overlap. The panel and each file (`differences`) say so. A snapshot whose per-point file could not be written no longer breaks the reading of the rest of the snapshot.
- Every indicator run now writes the values of each street sample point (the distance to each destination, its access score, the neighbourhood densities, daily living and walkability) to one file in the generation snapshot, `sample_point_results.parquet`: the point's `feature_id` and one column per sample-point indicator, the file's metadata naming each column's result set; the point's geometry is in the snapshot's `sample_point` layer. A run that reuses a result copies its column from the file already holding it, so nothing is computed again for the file. No file without a snapshot (map archives off), for a scenario or for a cancelled run. The research switch `GHSCI_PERSIST_SAMPLE_GRAIN`, which stored these values as database rows, is removed; the file replaces it. No figure changes.
- One card per idea: the four simple-average cards (walkability, daily living amenities, neighbourhood population density and street connectivity) and the separate mapped-stops and timetabled-stops access cards are no longer listed. Any public transport and the frequency cards stay. They still compute: public transport of any source reads the two stop scores, and the legacy downloads read the averages.
- Each destination gains a stored walking distance per map-grid square, `grid_distance_<key>_m` (16 figures: the 15 routed destinations and public transport of any source): the metres from the square's representative street point to the nearest one, the distance the square's access score cuts at 500 m, read from the same search, so no extra routing. A square whose search reaches no destination within the 1,500 m horizon, or with no destination, has no value, never a zero; a reached value can exceed the horizon by the origin's connector and edge leg. The grid and sample-point producers of a destination also share that search again: it was keyed on a list each producer made afresh, so two producers running at once each routed the destination. The catalog is now 212 indicators. Computed from the next run.
- The 45 destination count indicators (`grid_dest_count_*`, `area_dest_count_*`, `dest_count_*`, `dest_per_sqkm_*`, `dest_per_sqkm_per_10kpop_*`) and the "Destinations" topic are removed, and the six food & drink categories (restaurants, cafes, food courts, fast food, pubs, bars) gain the walking-distance access family every other destination has: the distance to the nearest one, its 500 m score, and the map-grid, city and per-area shares. Every destination is now measured by access. A project that already holds results for a retired count still opens and serves; they are no longer listed or recomputed, and the next run does not write them. Access to the six new categories is computed from the next run.
- Points of interest are now a map layer, coloured by category, with a show/hide checklist in the Map layers panel (no counts). They are no longer clustered: a cluster carries no category, and hiding a category would not take its points out of a cluster's count.
- Each "Access to X" card's map now shows the walking distance in metres from each grid square (darkest = nearest, class breaks every 250 m so 500 m is a break; an empty square reached nothing within the search distance). The city figure stays the % of people with access within 500 m. In a project analysed before this release the access cards drop out of the map picker until its next analysis run, because the walking distances (`grid_distance_*`) they map do not exist yet.
- The street-point district access share (`area_pct_access_500m_*`, 16 figures: the plain mean of each sample point's score inside a custom area) is removed. The population-weighted `area_pop_pct_access_500m_*` stays and is the district access figure; it is also the one the report's maps and the Areas panel read. A project that already holds results for the removed figures still opens and serves; they are no longer listed or recomputed.
- The grid's values, the inputs (population, urban heat, greenness) and the indicators computed on it, are now stored as raster files, one per layer, no longer as one database row per square (ADR 0028). Rome's heat step takes 125 s instead of 397 s and its indicators about 2 minutes instead of 6.6, and no value on the grid changes; averages weighted by people move in their 15th digit, because they are now summed exactly. Every prepared project asks for one run after the upgrade. Until that run, the maps drawn on the grid are not available, and no indicator has a result: the upgrade removes them all. If Earth Engine cannot be reached during that run, heat or greenness is missing and the project still reads "Up to date": run it again with "Re-run workflow". On the server edition the upgrade runs at the first start, and the server does not answer meanwhile (about 1 min 45 s on a 6 GB database). The `artifacts/` folder now holds data, not only files that can be made again from the database: the off-host backups gain a copy of `artifacts/*/grid/`, with the map's records, every 30 minutes, off like the others until the store is provisioned (`docs/DEPLOY.md`). Maintenance's integrity check names a layer whose file is missing or damaged, and its repair lets the next run make it again; that check now works on the server edition too, where it failed. A project moved from DuckDB to Postgres takes its grid files along, also into another data folder (`--target-data-dir`), and the move stops if one is missing or damaged. If an indicator fails in a project's first run, or in the run after its grid changed, the others are now shown; before, none was. One moved before its run after this upgrade needs that run after the move.
- On the server edition, a large city's data step no longer fails with `out of memory DETAIL: Cannot enlarge string buffer containing 1073741808 bytes`. Rome's "Heat data per grid cell" (171,976 cells × 16 values, 2.75 million rows) sent its whole save as one SQL statement, and PostgreSQL refuses any single message over 1 GB. Every bulk save (features, values and their provenance, relationships) now streams with `COPY` in windows of 100,000 rows, and the checks around it are windowed too; a session under row-level security, where PostgreSQL refuses `COPY`, keeps a windowed insert. Saving Rome's 2.75 million heat values takes 222 s, against 318 s for the windowed insert, and binary `COPY` measured slower (327 s). No value moves.
- A disk that fills up while a satellite layer or a population clip is being saved can no longer leave a damaged file in the cache. The raster library does not report that error when it closes the file, so the cut file was kept as good and later runs read an empty map from it, or failed on it. Urban heat could likewise read nobody living in the city, or no Earth Engine input, from a temporary file cut the same way. Every GeoTIFF is now checked against its own index before it is kept or read back, and the step fails and names the file, asking "disk full?". No value and no cache key changes.
- The old project and run tables are dropped, and the one-time import of projects into the control plane is deleted. DuckDB's `global.duckdb` keeps only the layers manifest; Postgres loses `runs`, `tasks`, `incidents`, `project_config_snapshot` and their enum types, and its `projects` row keeps only `id`, `owner_id` and `created_at`; the control plane loses its `control_plane_import` marker. Three destructive migrations, so the deploy is **held** until `deploy.sh --approve-destructive` (check `backup_config.py status` first). **A deployment that skipped the previous release, the one that imported projects, loses its projects from before it.** Rolling back needs the pre-deploy backups. The plane repository's unused `save_intent` and `delete_project` are gone (`delete_project_if_present` is the one delete), the restore drill counts a plane whose rows sit only in its WAL, and `launch` returns only the orchestrator.
- Projects, drafts and config snapshots now live in the control plane (`global.sqlite`, the same file in both editions, already in the hourly backup and Litestream), no longer in the global DuckDB or Postgres project tables (ADR 0026). Postgres keeps only a thin `projects` row (`id`, `owner_id`, `created_at`) for its foreign keys and row-level security, and `ghsci_server.migrate` writes it inside each project's copy and must be run with the owner/maintenance DSN, not `ghsci_app`. A project with a deletion in progress is hidden everywhere, and a deletion waits while a workflow is running on the project. The incident pages now show the incidents of workflows (they read the old table, which nothing has written since ADR 0003); run history from before the workflow model is gone. **Rolling back to the previous release loses every project and draft created or saved since this deploy, because the old code reads tables the entry above drops: restore the pre-deploy backup of `global.sqlite` instead of flipping the symlink.**
- Saving a step's values is faster: the save reads back the rows it wrote only when a later step asks for them, and retires the old values in one statement. Rewriting 376,000 values, the size of Turin's urban heat save, takes 3.5 s instead of 11.6 s on a test database. No figure changes.
- Urban heat now runs legacy GHSCI's heat vulnerability method, formula for formula, and the app's own method ("reviewed") is removed. In Settings › Urban heat, Method has two choices: "Legacy method on Earth Engine" (`legacy_ee`, the default: the season, both composites and heat's inputs from Google Earth Engine, as legacy reads them) and "Legacy method on open data" (`legacy_open`: the same method on open copies of its data, from Planetary Computer, Earth Search, USGS, Zenodo, WorldPop, GRDI and the OpenStreetMap water polygons). A new first step, "MODIS temperature, hot season", finds the season as legacy does, from MODIS's day temperature of the five years before, where the climate (CHELSA) and the hand-set months found it; it also decides the season's year (empty: the latest hot season that has ended, up to the target year) and the projection (the region's UTM zone) for every heat step. The index, its three scores, its class and the ten inputs are legacy's results on legacy's grids, each project cell taking the coverage-weighted mean of the cells it touches; the slugs stay. Removed: the method's settings `season`, `season_start_month`, `scale_m`, `normalisation` and `min_land_share` (a stored draft drops them by itself), the four maps on each cell's own pixels (`lst_c_cell`, `albedo_cell`, `ndvi_hot_cell`, `ndbi_cell` and their `_cell` indicators) and CHELSA. The Data page credits each method's own copies: Landsat 8 and Sentinel-2 through Earth Engine under the default, and lists MODIS for the season, the climate zone map, WorldPop, GRDI or legacy's GUHVI assets, and the water polygons; the credits in reports, downloads, map files and the map follow the method the heat run used, even after Settings change it. Changing the method retires the other method's heat values in the same apply, so no map mixes two methods. Once after this deploy: every project's data phase says its settings changed, and its next run measures heat again under `legacy_ee`; its earlier heat values are retired then, and every heat figure moves. The server needs the Earth Engine credential for the default (without it the heat steps fail, say which setting is missing, and the run ends partial; `legacy_open` needs none). A run outside what legacy's study covered (another buffer, a region under 25 km², a season before 2025 and others) says "not checked against legacy" in its details. A season year whose five MODIS years before it have not ended, and `legacy_open` with the deployment's download store off (`GHSCI_CACHE__ENABLED=false`), stop the heat steps with a message that says why. New document `docs/architecture/METHOD_REVIEW_URBAN_HEAT.md`: the weak points of legacy's heat method, with a suggestion for each.
- A project now reads the same data on every run until its owner moves it, for every source, not only OpenStreetMap. A run records which snapshot it read of each source: the OpenStreetMap extract, each timetable, the population grid, the satellite scenes (and the hot season's dates), the climate zone map, GRDI and the age-structure files. Run again reads those, never newer ones, and another project's update check never takes the copy this one is pinned to (each timetable and age-structure copy read is kept by its content). One action, "Check for source updates" in the run button's menu, moves every source, and is the only way a pinned source moves: a new satellite scene, a hot season that has since ended, a newer timetable, or a GRDI copy an operator added later reaches a project only through it, and the steps that moved say "Updated" in the run's Details. If a pinned source is no longer served, the step fails with one message naming it: "The {source} this project was prepared from is no longer available. Choose Check for source updates in the run button's menu to move to the current one; results will change." The timetable card's "Use the newer copy" and "Use the {year} copy" buttons are gone, as is the separate message when a timetable's file changed; they all go through the one action. A timetable fixed to a dated Mobility Database copy has "Use the latest copy" instead (save and apply to use it), and a new Mobility Database timetable is no longer fixed to a dated copy: the project's pin holds the copy it read. Clear downloads keeps every project's pins, as it keeps their results; sources replaced in place upstream (OpenStreetMap extracts, timetable links and latest copies, WorldPop) then may need an update check on their next run, and its dialog names the projects that may (the first five, then how many more). Once after this deploy: the timetable, population and urban heat steps recompute with unchanged values, and satellite figures may move once on a project's first run, since the first run pins the scenes then served. Deploying needs `--approve-destructive`: migration 0013 rebuilds the pin table (every pin is copied across).
- Four urban heat maps are now drawn on each grid cell's own pixels: "Land surface temperature", "Surface reflectivity", "Hot-season vegetation" and "Built-up surface". They were drawn from 1 km squares, so a map of 100 m cells showed large blocks of one value. Each cell now takes the mean of the satellite pixels inside it (new observations `lst_c_cell`, `albedo_cell`, `ndvi_hot_cell`, `ndbi_cell`; new grid indicators with `_cell` after the slug). Nothing else moves: the heat vulnerability index, its three scores, the class, every city figure and the other inputs are still computed on the 1 km squares of the published method, and their maps now say so ("Measured at the scale of the heat method, 1 km unless the project sets another"). The PDF report's surface temperature map keeps the 1 km squares, as legacy's does. Urban heat is measured again once per project on its next run, and no image is downloaded again; until that run the four maps of an existing project are empty.
- The Data page lists the other data urban heat reads, each as a source like the satellite datasets: "CHELSA V2.1 monthly maximum temperature, 1981-2010" (when a hot-season layer found its season in it; not when the months are set by hand), "Global map of local climate zones", "WorldPop age structure" and "Global Gridded Relative Deprivation Index (GRDI)", with provider, licence, attribution, a link and the release that was read. A dataset the run wrote nothing from (no country WorldPop publishes, no copy of GRDI on the server, a city outside GRDI's extent) is not listed. They are built from what the last urban heat run recorded, so they appear without a new run and no value moves. In `GET /api/v1/projects/{id}/assets`, a read's `scenes_found` can now be null and a read carries `release`. On a dataset card the small count under the scenes reads "2 uses", where it read "2 layers".
- A step no longer stays "running" after its phase has stopped. A phase can end short from several places (its worker died, it could not be started again after a restart, its launcher failed, a restart found it mid-cancel) and only the first of them settled the phase's steps; after any other, a step was recorded as running, or waiting, for good, and the Details panel showed it at work under a phase that said "Stopped". Ending a phase as failed, cancelled or unavailable now settles its unfinished steps in the same write: a step that had begun is failed ("the phase stopped before this step finished"), one that had not is skipped, and under a cancelled phase both are cancelled. Runs already stored keep what they recorded; the panel shows those as stopped since the two-stage change. No value moves.
- In the run's Details panel, every step that found its result already here says "Cached", the satellite images included. Only a download did before: a satellite layer the app found again showed its few seconds ("3s") or "Completed", as if it had been made anew. The rule is now the same for every dataset, from the counters each step already records: it reused its earlier result or found its file in the cache, and fetched and built nothing. A step that fetched something shows its size beside its time, whichever step it is. No value moves.
- Green space now comes from Google Earth Engine by default, with legacy's own figures: Earth Engine evaluates legacy's expression for the year on legacy's 50 m grid, one request per city, in seconds where the open-data replica read a year of images for minutes. In the seven reference cities on 2025 every pixel is within 1e-6 of legacy's raster and the same parks are green, about 30 s a city. In Settings › Green space, Method has three choices: "Legacy (Earth Engine)" (`legacy_ee`, the default, legacy's `QA60` cloud mask, so no cloud mask for imagery from 2022-01-25 to 2024-02-27, as in legacy), "Legacy, better cloud mask (Earth Engine)" (`legacy_ee_scl`, the scene classification as the mask) and "Open data (no Google)" (`reviewed`, the 40 m method, unchanged). The server needs the Earth Engine credential, `GHSCI_EARTH_ENGINE__PROJECT` and `GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE`; without it, or if Earth Engine cannot be reached, the "NDVI, year" step fails and says why, green space is skipped, earlier values stay and the run ends with a warning. It does not switch to open data. The open-data imitation of legacy is removed: a project that names no method, or names `legacy_ee`, gets a new NDVI layer from Earth Engine on its next run, and its green cover, park greenness and access to large public green space move to legacy's values. A project that stored `reviewed` keeps it. Nothing changes for an existing project until its next run: its green figures stay as they are until then, and that run uses Earth Engine, or fails, naming the two settings, if the server lacks the credential. The layer is cached by the scene ids Earth Engine returns, so an identical re-apply reads nothing (ADR 0023).
- The cache's size limit (`cache.loader_max_bytes`, 20 GiB) no longer deletes an OpenStreetMap extract a project is pinned to. Geofabrik replaces each region's file every day, so a deleted pinned extract could not be downloaded again, and the project could not rerun with the same results; it failed asking for a source update unless its clipped copy was still kept. A pinned extract is now kept for as long as a project is pinned to it, and becomes ordinary cache once the project moves to a newer extract or is deleted. The cache can stay above its limit while pinned extracts take more than it. Clearing downloads removes the files and keeps every pin (see the source pins line above). No value moves.
- The run's Details panel shows data preparation in two numbered stages, each with its count: "1 · Get data" (the boundary, the downloads and the satellite images) and "2 · Build" (what the app makes from them). It had four headings, Setup, Sources, Layers and Processing. Each row is named by the thing it gets or makes: "Sentinel-2 images, year", "Landsat images, hot season", "Sentinel-2 images, hot season", "Transit timetable", "Map features", "Population grid", "Street network", "Sample points", "Destinations", "Transit stops", "Open spaces", "Greenness per grid cell" (was "Measure vegetation greenness") and "Heat data per grid cell" (was "Measure urban heat"); the last two are the values the green space and urban heat indicators are computed from. Rows keep one order from run to run. In a run that has stopped, no row spins and none says "Queued": a step left marked as running says "Stopped", without the red cross of the step that failed, and a step that never started says "Not run", as a skipped one now does; the indicator groups follow the same rule. A download that found its file already here says "Cached", as before ("Already downloaded" was tried, and was too long beside the other rows' durations). The failure card names a step by the same words. No value moves.
- The Analysis map can show the three satellite layers a project builds: "NDVI, year", "Surface temperature, hot season" and "Built-up, hot season". Each is drawn pixel by pixel, with its classes listed under its name in the layer panel and the pixel's value under the pointer; a pixel with no clear reading is left empty. NDVI is ruled the same in every city (0 to 1 in five classes, so 0.2, the app's line for "green", is a break); temperature and built-up are ruled by the city's own values. They are off until switched on. The layer panel now groups layers by what they are about (Population, Streets, Destinations, Green space, Urban heat, with the boundary last) where it had one list. Of the layers that paint the whole city (Population and the three above) only the one switched on last is drawn, and the others say "Covered by …" in their row; so does any of them while an indicator is shown over it, which was true of Population before and said nowhere. Nothing is switched off by itself. No run is needed and no value moves: the layers appear for a project that has run since they became steps of their own. New route `GET /api/v1/projects/{id}/layers/{slug}/raster`; the layers manifest gains `theme`, `surface`, `raster_url` and `value_unit`. Not shown: albedo, the hot season's own NDVI, the counts of clear readings.
- The Data page now lists the satellite datasets a project read, each as a source like the others: "Sentinel-2 L2A" and "Landsat Collection 2 Level-2", with provider, licence, attribution and a link to the dataset. Open, a card says what was read for each layer (the year's NDVI, the two hot-season composites): the period, the number of scenes the catalogue gave, and when. Scenes are read from the provider as they are needed and no file is kept, so the card shows a number of scenes where the others show a size. They appear for a project once it has run with the layers as steps of their own; no run is needed for this change and no value moves. `GET /api/v1/projects/{id}/assets` gains `reads`.
- Urban heat's two satellite composites are now steps of their own in a run, under "Layers": "Vegetation and built-up, hot season (Sentinel-2)" and "Surface temperature, hot season (Landsat)". "Measure urban heat" only measures them. The rules that compute the heat inputs are unchanged, and so are the credits. Every project shows its data preparation as out of date until it is run again; that run builds the two layers once more, from the image blocks already downloaded where they are still held. The hot season is now found by each of the two layers, from the same climate: CHELSA's twelve monthly means are read once per region and kept with the downloads, where they were read on every run. If the two layers were built for different seasons (a run that crossed the day after a season ended), urban heat stops with a message offering "Check for source updates", which moves both layers to one season (each layer pins its own season since source pins). Behaviour change: where CHELSA has no temperature over the region for some month, the two layers now stop with a message that says to set the months in the project (`urban_heat.season: fixed`), and urban heat is skipped; before, such a month silently gave a season from the wrong months (January to April where CHELSA has no value at all). Whether any city is affected is not known. A change of season in Settings now shows the two layers as updating and urban heat as to be checked. If a catalogue, the climate or the images cannot be reached, the layers' steps fail, urban heat is skipped, earlier values are kept and the run ends with a warning, as before. Deploy with no run in flight (ADR 0003, note of 2026-12-05).
- The year's vegetation index (NDVI) is now a step of its own in a run, "NDVI, year (Sentinel-2)", listed under a new group "Layers" between the sources and the processing; "Extract greenery" is now "Measure vegetation greenness" and only measures that layer. The rules that compute green space are unchanged, and so are the credits. Every project shows its data preparation as out of date until it is run again, and that run reads the year's imagery once more. If the imagery cannot be reached, the layer's step fails, green space is skipped, earlier values are kept and the run ends with a warning, as before. Deploy with no run in flight: a run caught mid-preparation stops and is started again (ADR 0003, note of 2026-12-05).
- "Green index", under "Green space", is now called "Vegetation greenness (NDVI)". It is the year's mean vegetation index of the land, not a measure of access to parks; that one is "Access to a large public green space". Values and slugs (`green_index`, `grid_green_index`) are unchanged.
- Under the legacy green methods (`green_space.method: legacy_ee`, the default, and `legacy_ee_scl`) a park's greenness is now measured on its public part, as legacy GHSCI does, where that part is smaller than the park. It was measured on the whole park. In the seven reference cities this concerns 2 of 818 public open spaces of at least 1 ha, and no park changes between green and not green. Open spaces and green space are read once more on a project's next run. The open-data method (`reviewed`) is unchanged. New document `docs/architecture/METHOD_REVIEW_GREEN_SPACE.md`: the weak points of legacy's green space method, with a suggestion for each.

- The green index is now a result: "Green index", under "Green space", maps the year's mean vegetation index (NDVI, from -1 to 1) of each grid cell and gives the city's own figure. The values were already measured for each cell; the city's is new, measured on the region's own pixels and not averaged from the cells, so green space is read once more on the next run, from the images already downloaded. Parks keep their index as stored data: results show grid cells and the city only.
- Green cover has a section of its own, "Green space", wherever its figures are grouped by topic: the Analysis list, the run timeline, Compare and the Overview. Settings › Indicators lists only the indicators with something to set, and green cover has nothing there: its threshold is under Settings › Green space. It was listed under "City profile", which the Overview leaves out, so the Overview now shows it. Access to a large public green space stays under "Access to destinations", with the other destinations. No value changes.
- Building the green space and urban heat images no longer plans for less memory than it uses. The rule that sets how many satellite passes are read at once counted 71 bytes a pixel for green space and 80 for urban heat, for a pass being read and one waiting; measured, the two come to as much as 84 and 110. No value changes. At 40 m, which both now read, 32 passes are still read at once up to about 5,100 km² for green space and 3,900 km² for urban heat (were 6,050 and 5,400); a larger study area reads fewer at once.
- Every project now measures urban heat, as every project measures green space. The "Measure urban heat" checkbox in Settings › Urban heat is gone: `urban_heat.enabled` is no longer a setting. A stored project that still carries it is read without it; an imported settings file that carries it is refused, naming the key. A project's next run prepares the heat inputs and adds the 17 heat indicators. Its first run downloads the climate zone map once (34 s for Las Palmas) and, once per country and deployment, WorldPop's age files (98 s for Spain). If a satellite catalogue, the climate files or the images cannot be reached, the heat step now fails with a warning and the run succeeds: earlier heat values stay, and the next run tries again. It used to stop the run. Without the deployment's copy of GRDI, the index and what depends on it are still left out. The built-in example keeps its build and gains the heat index on its next run.
- Urban heat now reads its satellite images as green space does, so its first run is short and nothing is downloaded twice: Sentinel-2 at 40 m and Landsat on each image's own pixels, both through the shared store of image blocks. Greater London's season takes 265 s and 1.8 GB from an empty store, where a London-size area took 69 minutes; Las Palmas takes 22 s. After green space has run, heat downloads only one more Sentinel-2 band; a second project on the same city, a rebuilt composite or a repair downloads no image, no WorldPop age file and no climate zone map. Heat values move, and every project with heat recomputes it once. Against the same images read at 10 m, on 1 km squares, NDVI and NDBI differ by 0.003 to 0.007 in four of seven test cities and by 0.010 to 0.043 in Wellington, Copenhagen and Tallinn, almost all of it in squares that are mostly water, since a 40 m pixel that holds any water is now left out whole; 1.4 % to 4.3 % of cells change vulnerability class in six cities, and 6 of 57 in Las Palmas. Land surface temperature moves by 0.08 to 0.24 °C at 1 km, because Landsat is no longer shifted by half a pixel. Values now reach the 1 km squares and the grid cells by exact area: a cell's people are split over the squares it lies on, a cell takes the climate zone covering most of it, and a cell that only touches a square by a rounding sliver no longer takes that square's value, so a cell on a square with no temperature now has none. The 1 km squares sit in the region's own UTM zone, whatever the project's map projection. New indicator "People with a heat index": the share of people living where the index could be measured; a cell with no temperature has no index, and none is filled in.
- Green space and urban heat read their satellite images faster, and no value changes: the composites are the same files, bit for bit. The images of one satellite pass are now read together, and a slow pass no longer holds back the ones behind it. First runs measured before and after in one hour, on one link: green space for Turin 97 s, then 42 to 53 s; for Rome 149 and 189 s, then 87 and 93 s; for Tallinn 120 s, then 57 and 63 s; urban heat's images for Tallinn 57 to 69 s, then 48 to 55 s. Then two waits were cut: a build keeps its connections from one pass to the next, and asks for the blocks side by side in a file at once. Measured before and after again: green space for Las Palmas 10.6 to 11.4 s, then 8.7 to 8.8 s; for Turin 70 and 74 s, then 30 and 37 s; for Tallinn 64 and 65 s, then 37 and 51 s; for Rome 117 and 123 s, then 90 and 104 s; urban heat's images unchanged: a build that large waits for the link, not for the code. A fault of the first change is put right: where a process may hold 256 files open, as under a macOS shell, a build the size of Turin's did not finish; the reads now fit the limit, and ask for more first. Both steps run once more on the next run, since the code they share changed, and find their composites already built. Cancelling a run while it reads these images now stops it at the next pass; it used to read every pass of the composite first.
- Green space now reads the satellite images at 40 m, the level legacy read, instead of 10 m, so a first run downloads far less: Turin 518 MB instead of 4,561 MB (99 s instead of 280 s on a 7 MB/s link), Las Palmas 78 MB instead of 483 MB, and Rome 1.9 GB. Green values move, and land closer to legacy's: in each of the seven cities with a legacy run, the parks' median distance from legacy's own values is smaller at 40 m than at 20 m, and over the seven together 10 parks differ from legacy's green flag against 12. Against 10 m, Las Palmas's 34 large parks read 0.025 NDVI lower on average, and two change their green flag; a park whose mean sits on the 0.2 line can change either way (one in Olomouc, half lake, does). A pixel now counts as clear only when every scene-classification pixel under it is. Each image tile is read on its own pixels, whatever its UTM zone, and the scene classification is kept with the image blocks, so a rebuilt composite downloads neither again; a tile of another zone and every classification used to be read again each time. A project with green space on rebuilds its composite once on its next run. Projects on `green_space.method: legacy_ee` keep their values and their composite, and urban heat's composite is bit-identical; both steps run once more on the next run, since the code they share changed. `resolution_m` takes 10, 20 or 40 only.
- A report's boundary-layer filter (`reporting.boundary_layers.*.where`) is now evaluated by ghsci, as a region file's is, rather than by pandas' `DataFrame.query`, and refused as a region file's is; the report then fails with the reason, naming the setting (such as `reporting.boundary_layers.urban.where`), the filter and the file as configured. A filter that compares columns with values selects the features it did, a filter in GDAL's comparison grammar (`=`, `<>`, `AND`, `OR`, `NOT`, `IN`) is still respelled into it, and the shipped example sets none. Five refusals are new. A bare number or text column (`pop`) is refused: `query` read a number column as row labels, so `code` drew the features at positions 0, 2 and 2, and failed with a `KeyError` on a text column. A number or text column as an operand of `and`/`or`/`not` (`pop > 5 and name`) is refused, where `query` combined it bitwise or by truthiness. `x in [col]` with one column is refused with a message that says to write `x == col` (it failed with an internal error). A filter that matches no feature is refused (it drew an empty layer, silently). A column the file does not have is refused with the file's columns (it failed with pandas' `UndefinedVariableError`). A missing value matches no comparison but `!=`, as before.
- The `where` filter of a region file or a custom-areas file is now evaluated by ghsci rather than by pandas' `eval`. Every filter selects the rows it did; a check of 120,000 generated filters (33,691 of them accepted) against the previous code found no difference in the rows selected or in which filters are refused. Three refusals change: a filter over more than one line, and `x in [col]` with one column in the list, are now refused before the file is read, the latter with a message that says to write `x == col` (it used to fail with an internal error); and a filter nested more than 470 deep is too long wherever it is read, where pandas gave up between 470 and 490 depending on the caller. A filter with several faults may now name a different one first. Report boundary filters now go through the same evaluator (the entry above). No result moves.
- Custom areas are now a "Results by" choice. A blank or spaces-only name in the name column is now numbered ("Area N"), as a missing one is, and a whole-number code in a column with a gap shows as `28079`, not `28079.0`. In Settings, the Custom areas page is merged into Aggregation as "Results by": the grid or your areas (`custom_areas.report_by_areas`, off by default). A project that reports by its areas opens the Analysis page on the Areas panel, and its report draws the nine maps by area (walkability, population density, street intersection density, public transport, public open space, green cover, green space access, land surface temperature and heat vulnerability, the last as a percentage of people), with an Areas note on About these figures that says whether the areas' residents add up to the city's and explains the grey. On a map by areas, an area with no value is filled in a neutral no-data grey, drawn in the same order as the other areas; a grid map still leaves a cell with no value unfilled. The area summary's new API fields are `shortfall`, `areas_population`, `region_population` and `AreaIndicator.copy_slug`. The snapshot carries the areas (`custom_area.parquet`, with `file_overlaps`). New figure `area_pop_all_cities_walkability`. A project that does not report by areas renders the reports it did before. A file can now be previewed before a run (`POST /api/v1/custom-areas/preview`; the editor says when the map draws only the first 20 rows wholly outside the city) and takes the options `layer`, `where` and `source_crs`. Behaviour change: a file with no coordinate system used to be refused; it is now read in `source_crs`, else the project's default source CRS, else EPSG:4326. A file with several layers with shapes and no layer chosen is refused, and the message names those layers; a GeoPackage's attribute tables (such as QGIS's `layer_styles`) do not count. The region file shares the reader, so it changes too: a `where` filter with `is` / `is not`, or one that is not a true/false condition (a bare column, or a number or text column joined with `and` / `or`, which used to select the wrong rows), is refused with a message, and so is a filter pandas cannot evaluate or that is too long; a file or layer with no geometry is a 400, not a 500. Every project with a custom-areas file runs the custom-areas loader once more after this deploy, since its canonical parameters changed. Its stored output is the same, except that the project's map projection (`metric_crs`) is now always used to measure how far two areas overlap, where a project with one and a region not in a planar CRS used the automatic UTM zone: a pair of areas near the 10 m threshold can change whether the file counts as overlapping (`file_overlaps`), and so how points on shared edges are counted.
- Review round 2 of the one-cell rule (ADR 0021). Every multi-pixel cell's people share is now P(cell ∩ boundary) ÷ P(cell), both measured on the source pixels in one pass (`population_shares`, `pieces_population`); the cell's stored value only decides whether it holds people. GHSCI-method projects on the Standard grid (`legacy_grid`) or with `resample_m`: a resampled cell's border share is restamped from the original raster's pixels (`RasterGridLoader.derive_columnar`), so `region_population` and the population-weighted region means now come from the source pixels, not the cell area. GHSCI-method projects on the 500 m / 1000 m Custom grid or a fishnet: border-cell shares now divide by the cell's pixel people measured on its footprint rather than its allocated value, so region figures move by at most about 1e-6 relative and recompute once. Legacy GHSCI 4.16 figures do not move (its runs never read the people shares), though their result fingerprints change and they recompute once. A value within 1e-9 × max(1, |bound|) of its declared range is stored at the bound under every method (`bounds_gate`), the one exception to legacy parity. A custom-areas file with two identical areas now counts as overlapping (`overlapping_areas`), so its counts no longer depend on row order. Restoring default settings keeps the grid and method of a project whose population raster is an upload. The population editor and restore treat a stored path as an upload even alongside a fetch (the file wins, as in the backend); a blank path is not.
- Custom areas count points by the file. A file whose areas do not overlap counts each destination and intersection once, a point on an edge two areas share in one of them (`owned_counts`), so tiling areas add up to the city; a file in which some pair overlaps by more than 10 m on average (`overlapping_areas`) counts a point in every area that touches it, so a district and its barrios each count their edges. Neighbours digitised a few metres apart still tile. How a grid cell counts a point on its edge is now its own methodology setting, `grid_point_ownership`. Under the GHSCI method the custom-areas loader reads the population raster path and digest from the grid's run, measures every area in one pass shared with the city, and under legacy GHSCI 4.16 stores no shares and never opens the raster. Downloads wait only for required upstreams. Existing projects keep the method they ran on (migrations `global/0004`, Postgres `0025`); every loader and indicator recomputes once on the next run.
- New projects use the GHSCI method on the canonical grid again (Settings › Aggregation › Custom), and one rule moves a grid value into a boundary, the city or a custom area: the share of the cell inside it (ADR 0021). So the areas of a file that tiles the study area add up to the city: in Las Palmas 2025, eight areas tiling it hold 375,998 people, as the city does, to 7 parts in 10^12. Existing projects keep the method and grid they ran on. The Las Palmas 2025 reference run keeps legacy GHSCI 4.16 on the Standard grid and legacy's figures, 379,235 people and 10,192 per km²; on the new defaults it has 375,998 and 10,105. The built-in Las Palmas example moves to the new defaults. Under the GHSCI and reviewed methods (`legacy_v0`, `v1`) a destination or street intersection on the edge of two grid cells now counts in one of them, drawn by a fixed-seed hash of its coordinates, so `grid_dest_count_*` and `grid_intersection_count` can move; legacy GHSCI 4.16 still counts a destination in both and an intersection in neither. The city's `intersection_count` under the GHSCI method now counts an intersection exactly on the study area's boundary once, as a custom area does. Under those methods a custom area's figures move slightly too: its cells are weighted by the shares stored when the areas are prepared, measured on the source population pixels (geodesic for land), instead of the planar share in the map projection, and a destination or intersection on an edge two areas share counts in one of them, under every method, legacy GHSCI 4.16 included. A sample point on a shared edge is in both areas' averages and counts, so the areas' sample-point counts can sum to more than the city's. Under legacy GHSCI 4.16 the areas keep the planar share for people. A value within 1e-9 × max(1, |bound|) of its declared range is now stored as the bound, so a mean of 100s is 100: some values flagged `suspect` become `ok`, under every method, legacy runs included; nothing further out moves. Custom areas gain 13 figures: the nine destination counts, green cover (measured on the satellite pixels over each area, as the city's is; green space for the areas reruns when the area file changes, and a year with nothing found clears the areas' green cover with the city's) and the three walkability z-scores. The area summary says whether the areas add up to the city (`adds_up_to_region`): it is true when the areas' people add up to the city's within a relative 1e-6, read from the results, and false before the indicators have run; so a file that overlaps or leaves out part of the city where people live is false, while overlaps or gaps where nobody lives do not show in it. On the default grid an uploaded population raster must be like GHS-POP: 100 m cells in World Mollweide. Any other count raster runs on the Standard grid or, under the GHSCI method, on the Earlier custom grid of a project that already uses it, and the upload's error and hint say so. Every project prepares its data and computes its indicators once more after this deploy, since the loaders' code and the areas' stored attributes changed. Custom areas stored before this deploy have no stored shares and their indicators fail until the custom-areas loader runs again, which that prepare does.
- Daily living amenities relative to 25 cities no longer loads forever on the map; it hit every project that publishes it, and neighbourhood population density relative to 25 cities hit Mexico City and Chivasso. A rounding error of one part in a quadrillion on values many cells share made the browser refuse the map's distribution, and nothing cleared the spinner. Percentiles now stay exact on tied values; no stored value changes. Any indicator whose distribution cannot be read now says so over an empty map, rather than loading for ever under the previous one.
- A report now has legacy's further pages, before the back page: vegetation cover and access to large public green space with the parks drawn on the map and, for a project with urban heat, land surface temperature for the hot season and heat vulnerability in five classes. Temperature reads in °F in the five countries that use it. A page prints only when its map exists, so a project with no green space or heat values keeps its twelve pages, and its report is not made again. The credits page and About these figures name the imagery: the published methods, how many scenes, which season, and the versions of the climate zone map, WorldPop and GRDI. The map's attribution and the downloads credit the satellite data too. Eight languages had broken placeholders in the phrases of these pages, unused until now; they are fixed, and no wording moved. The class 5 sentence compares areas of one city and cannot compare two cities.
- Settings › Urban heat turns on the urban heat vulnerability index. It is off by default, so no project downloads images unless it asks. Turned on, a run reads a season of satellite images and adds 31 indicators, on the map and for the whole city: the index, its three parts (heat exposure, sensitivity and limited capacity to adapt), the ten inputs behind them, a class from 1 to 5 for each area, and the share of people in the most vulnerable fifth of the city. A project with its own custom areas gets the same figures for each area. Each input scores within the city, so scores compare areas of one city, not two cities. Only land enters the heat measures, and squares that are mostly water do not set the city's scale; Advanced settings change that share, the hot season and the averaging square. Without the deployment's copy of GRDI (`docs/DEPLOY.md`), the index and what depends on it are left out, and the rest still runs. In English and Spanish. Switching it off retires its values, and a season with no image for one satellite retires that satellite's values. Every project computes its indicators once more after this deploy, since their shared code changed.
- With green space on, images are no longer downloaded again. Downloaded image blocks are kept for every project (up to 16 GiB; Clear downloads removes them), so a new composite for another project, a changed study area or a changed image list reads them: Chivasso took 103 s the first time and 16 s to rebuild, 19 s with its area moved 300 m, and Florence 50 s, 7 s and 3 s. A year's composite also survives runs that reuse it. It used to be deleted at the end of such a run, as if no setting needed it any more, so the next real change downloaded a year of images. The first download is lighter too: one satellite pass is read once rather than once per tile, and a block with no clear pixel is skipped, so Chivasso went from 170 s to 108 s on the same connection, while a city on one tile gains little (Florence 78 s to 72 s, its figures unchanged bit for bit). Where tiles overlap a pass used to count twice, and it now counts once: in Chivasso a 100 m cell's NDVI moves by at most 0.02 and the city's green share by 0.004 points, and no large public green space changes. Urban heat counts its Sentinel-2 passes the same way and keeps its composites; its near infrared and red blocks are kept too, while its Landsat images and its 20 m shortwave band are still read again when a composite is rebuilt. Projects with either on rebuild the step once. The run details now call the step "Extract greenery".
- The Analysis preview, the run bar and the Overview now give the same number of indicators as the Results list. They used to count every output of an indicator: Turin's "111 indicators" are 36, each reported at several grains and aggregations. A simple average, a per-km² figure and a custom area declare the indicator they read (`output_of`) and stay in the catalog as they were. No value changes, but the declarations are shared indicator code, so each project's next run recomputes its indicators once.
- A project with `urban_heat.enabled` now also prepares five more inputs of the urban heat index, which is still to come: each 1 km square's local climate zone, from a published global map, ranked by the heat it keeps; from WorldPop for the project's year, the share of people under 5 or 65 and over and the number of children per 100 people of working age; and two deprivation measures, SHDI and IMR, from GRDI. WorldPop's files are downloaded once per country and deployment. GRDI is not downloaded: an operator copies two files to `/opt/ghsci/reference/grdi` once, and without them a run skips those two measures and says so. It is off by default and has no page in Settings yet, so nothing changes for any project.
- Settings › Custom areas takes a file of your own polygons, such as school districts or suburbs, and a run then reports the indicators area by area. The Analysis page has an Areas panel: pick a measure and the map colours each area by how the people living there score, with the areas ranked beside it, the whole city on top to read them against, and a CSV of every figure. A cell on the edge of two areas gives each its share of the people. Each area is cut to the study region, and the list says when part of one lies outside. If the polygons overlap, the map shows outlines only, because their colours would mix; the list still ranks them. In English and Spanish. A project with no file computes exactly what it did. Every project computes its indicators once more after this deploy, since their shared code changed.
- A timetable with a `headway_secs` above 32767 (nine hours) is now refused as unreadable, with the reason. It used to wrap round to a negative headway without a word.
- `make dev`: a change under `src/`, such as a `git pull` into the checkout, no longer restarts the API under a running analysis, which ended the run `failed` with `worker exited (code=-9)`. The reload waits until the server is executing nothing, read from the probe the deploy drain uses, and a change outside `src/` restarts nothing. Production is unchanged.
- A year the image catalogue has nothing for, or whose images show no clear pixel, no longer keeps another year's vegetation values. They stayed current, so the run said it had found nothing while the six green-space indicators went on computing from the earlier year. They are now retired (kept as history, not deleted), the indicators leave the next run, and they come back as soon as that year has images.
- The grid maps of counts (destinations, street intersections, analysis sample points) now show where things are. Stored values were always right: every Turin count matches a separate recount of its points. The map was wrong in three ways. Zoomed out, a block showed the average of its cells, a fraction under every class on a 100 m grid, so 179 of the 188 blocks holding a bar painted as empty; a block now shows its busiest cell. Food courts and pubs had one class that painted the whole city one colour, because a class holding only the top value was dropped. Cells with nothing in them are no longer painted, and the classes divide the cells that hold something, in whole numbers: "1, 2, 3, 4–5" instead of "1.667–2.333". On street intersection density, classes no longer split rounding noise around 100 per km². Every map archive is built once more on a project's next run, so a map keeps its old blocks until then. No result moves.
- The Analysis page's "Checks: N indicators" now counts what the run will do. It counted every indicator in the catalog, including those the project has no data for, so Las Palmas said 117 and then ran 111, and a project with no timetable said 117 and ran 99. It now asks the rule the run itself uses, on the sources the settings ask for. A source that turns out empty (a feed with no stops, an area with no mapped open space) still counts, since only the run can find that out. Changing the green space settings now lists the six indicators they feed, which the line left out. No result moves.
- A project with `urban_heat.enabled` now prepares the satellite inputs of the urban heat index, which is still to come: it finds the region's hottest four months from the climate, or takes four fixed ones, and writes land surface temperature, albedo, NDVI, NDBI and population density onto the grid, each averaged at a 1 km scale. It reads a season of Landsat 8 and 9 and Sentinel-2 images. It is off by default and has no page in Settings yet, so nothing changes for any project.
- Preparing the data again with nothing changed no longer repeats the green-space zonal statistics: the step writes nothing and is reused, as the others are. It still asks the image catalogue on every run, so a new or withdrawn image rebuilds the composite. A year that found no images used to stay empty once images appeared; it now picks them up.
- The Analysis bar now counts steps, so its percent always matches what it says: "5 of 11 done" fills 45 % of its phase, and the run's percent is the average of its phases. It used to pace itself on how long earlier runs took, and in a typical run that strayed about 50 points from the steps: Mexico City read 95 % with 13 of 70 indicators done, Chivasso 2 % with every data step finished. A first run now has a percent too, and after the last step the bar says "Publishing results" instead of standing still while map files are finished. The Details panel counts the same way. A long step now holds the bar still; its name, the clock and the motion show it is going. The API's `expected_seconds` is gone.
- Every project now measures greenery from Sentinel-2 satellite imagery: a run reads a year of images and adds six indicators: the distance to the nearest large public green space (a public open space of at least 1 ha whose vegetation index is at least 0.2), whether one is within 500 m, the share of sample points and of people with one within 500 m, and the green cover of each grid cell and of the study area. Settings › Green space chooses the year of the images, the greenness threshold and the most cloud an image may have. In English and Spanish. A project already prepared shows its data as out of date until it is prepared again, which adds this step. If the images cannot be reached, the run still finishes: that step fails, data preparation succeeds with a warning, the values of the last good run stay in place, and the next run tries again.
- Settings › Green space has a Method under Advanced settings. Legacy replica repeats the figures of GHSCI's Earth Engine version, known defects included, without Earth Engine: a run reads the same scenes and each image's public cloud mask (about 10 KB per image), and works on a 50 m grid over the study area itself. Checked against seven cities that ran the original: the same large public green spaces in all seven. It covers 2024 onwards exactly; 2022 and 2023 are read without a cloud mask, as the original did, and earlier years write nothing. Reviewed stays the default. In English and Spanish.
- On Settings › Open space, the minimum public area's value box now has a label for screen readers.
- Indicators of one kind now share one definition. Each destination is one row of a registry (`indicators/builtins/destinations.py`), so adding access to a pharmacy or a count of restaurants is one row; every count of points and every density (per km², per 10,000 people) is a row of one table each (`city_profile.py`), and the 25-city walkability flags are one table too. Four intermediate distances are renamed after their destination: `sp_distance_public_transport_osm_m` is now `sp_distance_pt_osm_any_m`, `sp_distance_pt_stop_m` is `sp_distance_pt_gtfs_any_m`, and `sp_distance_pt_stop_headway_le_{30,20}_m` are `sp_distance_pt_gtfs_freq_{30,20}_m`. A project whose `indicators.disabled` or `indicators.overrides` names an old one now fails to plan, naming it. The intersection tolerance belongs to `intersection_count` and `grid_intersection_count`: an override of it on `intersections_per_sqkm` or `grid_intersections_per_sqkm`, which now only divide those counts by the area, fails the same way. Settings › Indicators and the run timeline group indicators by the portal's five topics (access, walkability, density, destinations, city profile), headed in the reader's language by `GET /api/v1/catalog/enums` (`topics`). No value moves: under all three methodologies Las Palmas gives the same results bit for bit, except that a few city-wide population-weighted averages differ in their last digit (at most 3 parts in 10^15), as they do between any two runs, since the database adds in parallel. Every project computes its indicators once more after this deploy, since their code changed.
- The street network of a project under `legacy_v4_16` can now be built on arrays instead of with OSMnx and networkx: the same network, bit for bit (the same tables, the same file bytes), and on Greater London 17 s and 4.5 GiB against 250-290 s and 12 GiB. It is off: `GHSCI_EXECUTOR__LEGACY_FOLD_ENGINE` is `oracle`, which builds every network as before, and `auto` turns the arrays on, building with OSMnx the few networks the arrays cannot promise an equal result for. Setting it back to `oracle` is the way back to OSMnx; it touches no other project, and an artifact OSMnx built is reused. No result moves.
- After an update to the app, the Analysis page lists as "checks" only the steps and indicators whose own code changed, and what reads them, instead of every step. Indicators now record their code in their results; results computed before this keep the old behaviour until they are next computed.
- The server's API code is about 620 lines shorter: helpers with one caller, unused options and hand-written copies of what FastAPI and Pydantic already do are gone, and nothing the app uses was removed. Three things a client can see change. `GET /api/v1/catalog/loaders`, which nothing called, is gone. The administration's user list no longer sends `next_cursor`, which has been empty since the list stopped paging. `POST /api/v1/config/annotate` reads its body as JSON only, and answers a malformed body with the same validation problem as every other route. No result moves.
- When results are out of date, the Analysis page now says what the next run would do, beside "Needs an update": for example "Updates: Transit stops, Report · Checks: 26 indicators". What it checks it keeps unless what it reads came out different. In English and Spanish; not on a phone, where the bar has no room for it.
- The analysis state now says, for each part that is out of date, what a run would do: which data steps and which indicators will be recomputed because their own settings changed, and which will only be checked because something they read changes (`affected` on `GET /projects/{id}/analysis/state`). Adding a timetable lists the timetable step and the 26 transit indicators; changing the study area lists the area first. It explains, it never decides: each step's own record of what it was built from still decides what runs.
- The projects page is a gallery. Each project is a card with its study area's outline, its country, year and area, and whether its results are up to date, running, need attention or have not been run; the most recently active come first. A search and a filter by status narrow the list, and each card's menu opens, renames, duplicates or deletes the project. A new project starts from a city or area picked by name, which sets its boundary and country, or from the Las Palmas example, whose outline is now drawn in the same blue as every study area. Outlines of projects prepared before this deploy are drawn once when the server starts.
- Indicator certification now runs where it costs least. A pull request that changes indicator code certifies the embedded edition at city scale (about 2.5 minutes, was up to 12); both editions and the write-path scaling checks run every night on `main` and on demand, and a red night opens an ops alert. A dependency bump alone no longer triggers it. It was a fifth of all CI runner time and had failed in none of about 280 runs.
- Re-running a project whose settings barely changed is quicker. A data step that is reused no longer reads back every row it wrote (a city's grid and population) unless a later step actually needs them, and a small step that does write (the study area, the points of interest) no longer re-checks every observation and link in the project afterwards: on Mexico City that check took about 16 s per step and now takes milliseconds. No result moves.
- The upload limit and the storage the administration shows for an account now measure it the same way: a link to a file counts for nothing in either. Before, the limit also counted each link's own size, so it could refuse an upload a byte or two before the page said the account was full.
- A step of a run is marked out of date only by a setting that changes what that step builds. Data preparation answers to its loaders' settings, the indicators to their own parameters, the report to what it prints: a dataset's citation now marks only the report out of date, the map's population display threshold nothing, and a change to the street network shows the indicators as waiting for new data, not as changed settings. On legacy's grid, where cells always hold whole people, the rounding option changes nothing and no longer asks for a run. When the server starts, each project's last run is re-stamped in the new form, so a project that was up to date stays up to date.
- Changing your password now counts a wrong current password against the same attempt limits as signing in. Before, someone holding a stolen session could guess the account's password there without limit. Nothing changes when the current password is right.
- Reports are put together quicker: the five grid maps merge each colour's cells by dropping the edges neighbouring cells share, instead of a general union, and write their outlines in one pass. Gathering Mexico City's report takes 21 s instead of 72 s (Las Palmas 0.35 s instead of 0.77 s). The maps and the PDF are byte for byte the same, so a report already made keeps its name and is not made again.
- A re-run rebuilds only the map files whose data changed. Each map archive and each layer of the analysis snapshot is now named by what it is built from (the rows of its layer, and for the grid the results it carries), so a data preparation that left the street network, the grid or the sample points alone links the file an earlier run built instead of building it again: an unchanged re-run calls tippecanoe for nothing, and a timetable change rebuilds only the grid archive that carries the results. The report phase no longer rewrites the snapshot's results the indicator run has just written, and a report whose inputs are unchanged takes the imagery and the PDF the earlier run made, so it fetches no imagery and prints the same pages. Imagery is now fetched once per map window rather than once per run. Every map archive is built once more after this deploy, under its new name, and every project's indicators are computed once more, since their code changed.
- Downloading an indicator result that was only a step in a calculation (a sample-point result the grid result is built from, which is not kept) now answers "not found" with the reason, as reading its values already did. Before, the download was an empty file that looked like an indicator that produced nothing.
- A run after a failed one no longer mixes results. A composite indicator now reads, and is matched against, the results its upstreams produced in its own run, never newer ones a failed run left unpublished: before, it could be computed from those (or reused on them) while the map showed the older upstream, and one built on a sample-point intermediate failed outright. A composite whose required upstream cannot run now leaves the run instead of reading that upstream's old result. Removing every GTFS feed now removes the transit stops: the next data preparation retires them, so the public-transport indicators are no longer computed from, or reused on, stops the project no longer has. No result moves for a project whose last run succeeded.
- Dependencies: seven known vulnerabilities published on 2026-10-27 fixed, each by its first fixed version, both in what ships: six in `authlib` (1.9.1, now the lowest version accepted), the OAuth library behind sign-in, and one in `dnspython` (2.9.0), which validating an email address uses. Nothing in the app changes.
- A run recomputes only the loaders whose own code, settings or inputs changed. Each loader's reuse key now holds its own code, not every loader's: an edit to the public transport loader used to recompute the street network, the population grid and the sample points too, to the same rows. A loader is keyed on what its upstreams stored rather than on the runs that stored them, so an upstream that recomputes to the same rows leaves the loaders after it reused. A fetched timetable's download timeout, refresh and pin reason no longer re-key it, nor do the OpenStreetMap download timeouts. An indicator is keyed on the rules of the methodology it runs under (their SHA-256) instead of on the file that lists every version's rules, so a change to another version's rules no longer recomputes it. No result moves. Every project prepares its data and computes its indicators once more after this deploy, since every key is computed differently.
- Installs are reproducible: `make install-dev` installs the hash-locked pins CI installs, server extra included, so `make type-check` passes on a fresh clone; the container's base images are pinned by digest and refreshed by Dependabot, and `npm ci` in the image runs with install scripts off. A nightly job runs the unit tier on Python 3.14 to show when the next interpreter is ready.
- Resetting a project, or deleting every indicator result, now marks its reports out of date too. Before, the reports still showed as current, and a reset project listed report PDFs that had been deleted and failed to download.
- Dependencies: five known vulnerabilities fixed, each by its first fixed version. Two are in what ships: a slow-parse denial of service in `opentelemetry-api` (1.45.1), which FastAPI would reach once tracing is configured (it is not yet), and a CA root with compromised intermediates in `certifi` (2026.10.19). The rest are build and test tools: `uv` (0.13.4, the same CA root), `setuptools` (84.1.0) and `pypdf` (6.21.2). Nothing in the app changes.
- SQL built from text is checked on every change: ruff's rule for it (S608) is on, after its 308 places were read one by one. None of them puts a value from a request or a file into SQL. One setting outside them did: a report's boundary layer filter (`reporting.boundary_layers.*.where`) went to GDAL as SQL, so a GeoPackage ran whatever the filter said, subqueries included. It is now the region file's filter (`name == "Las Palmas"`), checked and applied after the read. A filter written for GDAL, as legacy's were, still selects the same features when it only compares (`name = 'Las Palmas' AND …`, `<>`, `IN`); anything more (a subquery, a function, `LIKE`) is refused, saying why. Compacting a project's database no longer fails when the data directory's name has a quote in it, and the baseline repair command no longer counts a table whose name has a `"` in it as empty. No result moves.
- Supply chain, checked on every change: CI fails on any known vulnerability in the Python locks (exceptions need a reason and expire within 90 days) and on a secret in the code, and ruff's security rules run over it. Every release now keeps bills of materials (CycloneDX) for what it installs and bundles. `SECURITY.md` says how to report a vulnerability. Five vulnerable packages and pip-audit's own `filelock` were brought to their first fixed versions. Nothing in the app changes.
- When the account database cannot be reached, every page of the administration now says the sign-in service is temporarily unavailable (503, retry in 10 seconds). Before, listing invites or access requests, answering a request, revoking an invite or changing a user answered an unexplained server error (500) instead.
- Checks before a deploy: the loader integration and end-to-end apply tests now run on every change before it can deploy, not only overnight. A check run that cannot reach its Postgres now fails instead of quietly skipping the server edition's tests, and a hung test fails by name after five minutes. Nothing in the app changes.
- Deploys: the server ships only a commit signed by a key it trusts (GitHub's, which signs every merged pull request), once that key is installed on it; a commit pushed straight to `main` or `production` is refused. CI's promote step no longer leaves its write token in the runner's workspace. Nothing in the app changes.
- Someone can now be told when the server goes down. Until now nothing was: the watchdog and the frontend monitor only wrote to the server's own log, and the GitHub job that opens `ops-alert` issues runs on the same machine. The watchdog now pings an outside heartbeat service at most once a minute, so if the server, its timer or its network stops, the service raises the alert within about five minutes. It also judges what no restart can fix: backups older than the 1 h recovery point, a disk past 70 % (a page at 85 %), memory pressure, a certificate with three weeks left, a database not ready for 15 minutes. Each is a warning or a page sent to a second check. The frontend monitor reports to a third. A deploy keeps the heartbeat going while it pauses the watchdog, so a long drain does not look like an outage. A small script can probe the site from another machine, and `ops-alert` issues can reach Slack, Teams or email through GitHub itself. Nothing is sent until the heartbeat URLs are put in `/etc/ghsci/ops.env` (docs/DEPLOY.md, "Alerting").
- Accessibility: the country picker and the file drop zone are named by the text they show. Their names were "Country code" over "MA · Morocco", and "Choose a file or drag and drop" over "Click to choose or drag a file here", so someone using voice control could not reach them by saying what is on screen (WCAG 2.5.3). The country picker still says which country is set.
- Production's database can now be backed up off the box, and the backup proven by restoring it. Until now only the two identity databases were copied, hourly, onto the same disk, and the Postgres data nothing at all. pgBackRest sends Postgres to an off-site S3-compatible store, encrypted before it leaves: a full backup every Sunday, a differential the other nights and every change within five minutes, keeping 8 weekly and 14 daily restore points and any moment of the last two weeks. Litestream streams the identity databases to the same store within seconds, and the hourly local copy stays. A restore drill brings the newest backup back on a scratch port, starts the API against it, checks `/ready` and a project count, and records the data lost and the time taken against the 1 h and 4 h objectives. A release with migrations the live one has not run takes a backup and a named restore point before it switches. One whose migrations drop, rename or retype something is built and then held until someone runs `deploy.sh --approve-destructive`, and CI fails a destructive migration that does not declare itself. None of it runs until the bucket, keys and passphrase are provisioned (docs/DEPLOY.md, "Off-host backups"). Until then the watchdog logs, once an hour, that there are no off-host backups.
- With sign-in off (a local install's default), the server now answers only the machine it runs on: another computer gets a `403` that says how to turn accounts on, or to set `GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true` if everyone who can reach it may change and delete every project. In every mode, a change a browser sends on behalf of another website — a factory reset posted to `localhost` by a page you happened to open — is refused. `docker compose` publishes the port on 127.0.0.1 only (`GHSCI_PUBLISH_ADDRESS=0.0.0.0` shares it on purpose); a plain `docker run` now needs `-p 127.0.0.1:8000:8000 -e GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS=true` (INSTALL.md). nginx can also limit administration (the admin and system APIs) to listed addresses, off unless an operator copies `ghsci-admin-allowlist.conf.example` into place (DEPLOY.md). Nothing changes on the beta, where accounts are on.
- Logs and stored runs no longer keep secrets: authorization headers, bearer tokens, passwords in database addresses, OAuth codes in the server's request log, keys named like `secret_key`, and token formats such as JWTs are replaced by `[redacted]` everywhere text leaves the app. Cache keys, error codes and other identifiers stay readable.
- Administrators' second factor: each stored authenticator secret now opens only for its own account. Before, a secret copied into another administrator's row (one database write, or a restore from an old backup) made the copier's codes verify for that administrator; now the code is refused. Secrets enrolled before this deploy are re-sealed when the API starts, so nobody re-enrolls and nothing changes at login. New recovery codes carry 128 bits instead of 64, read in groups of four (`3f9a-0c2e-…`) and listed one per numbered line at enrollment (a phone too narrow for a whole code wraps it between groups, never inside one). They are accepted with or without the hyphens, in either case; the codes already printed still work.
- Uploads can no longer fill the server's disk. Before, a file was stored whole before its size was checked: nginx kept up to 1 GB of any request on the system disk, and the app copied the upload into `/tmp` before looking at it. Now an upload goes straight to its place on the data volume and is refused at the first byte over its type's limit (10 MB for a report photograph), or before any byte if it says up front that it is too big. Each account may keep 20 GB of uploads and start 60 uploads an hour, and an upload is refused if it would leave the volume less than 5 GB free; the refusal says which limit it met. Every other request is limited to 10 MB. A GTFS `.zip` that would unpack like a zip bomb, or is not a zip at all, is refused when it is uploaded rather than when a run first opens it. Nothing changes for uploads within the limits.
- Under `legacy_v4_16`, the distance to the nearest destination is found by a search that stops at the 500 m cap instead of measuring the whole street network from every destination: on a 600,000-node network with 4,000 destination ends it takes 0.12 s instead of 34 s. No result moves. Every project's indicators are computed once more after this deploy, since their code changed.
- CI checks only what a change can affect. A change to the web app alone no longer runs the backend's Tier 3-5 tests, and a backend change no longer runs the frontend build and journeys. The tests that compute the reference project or a real feed end to end (minutes each) run only when the computation changed, and every night. On `main` the comparison is with what production runs, so nothing deploys untested. The four shared CI runners were 94% busy over a day, which is where the 30-40 minute waits came from.
- The map projection (Settings › Region) must now measure the study area true to scale. Web Mercator (EPSG:3857), Equal Earth (EPSG:8857), EASE-Grid 2.0 (EPSG:6933) and other world projections passed the check for metres while measuring London 1.61 and Bergen 2.02 times too long (Equal Earth 0.89 one way and 1.13 the other), so buffers, sample-point spacing, snapping distances and grid cells came out that much off on the ground. A projection that strays more than 0.5 % from true scale, or bends angles more than 0.57°, anywhere on the study area is refused, unless EPSG publishes it for that area, as it does a UTM zone, a national grid or the Las Palmas example's EPSG:5635. **A saved project set to such a projection now stops at data preparation** with "The map projection does not fit this study area" (`metric_crs_invalid`); the error names the study area's UTM zone to use instead, and the Map projection field names that zone too. A projection in degrees is no longer answered with a suggestion of EPSG:3857. The region preview's area no longer depends on the way a WKT or GeoJSON region's rings are drawn: a valid two-part region whose parts wind opposite ways showed almost no area, and a hole drawn the same way as its outline was added instead of removed, and the grid-size warning read the same number. Every project's data preparation reruns once after this deploy, since the loaders' code changed.
- Building a street network is quicker: naming the network by its digest takes 0.11 s instead of 0.45 s on Las Palmas
  (about 9 s instead of 26 s on a London-sized network), with the same digest. The distance and neighbourhood searches
  now run on the network renumbered so that nearby streets sit together in memory: twice as fast on a London-sized test
  network, the same on Las Palmas, which fits in memory either way. No result and no network digest moves. Every
  project's data preparation and indicators run once more after this deploy, since their code changed; the street
  network itself is reused.
- A Las Palmas figure you can cite: a second built-in example, "Las Palmas 2025 — reference run (legacy 4.16 inputs)",
  runs legacy GHSCI 4.16's own Las Palmas worked example on its own inputs: the OpenStreetMap.fr map of 2026-07-28,
  GHS-POP E2025 R2023A, the 2025 Guaguas timetable (weekdays 5 April to 4 June 2025), target year 2025, and legacy's
  region (the municipality within the GHS-UCDB R2024A urban centre, 37.21 km², derived from legacy's two files because
  legacy ships no copy of it). Every input ships with the app, about 5.3 MB, and the project names each file's SHA-256,
  so it runs offline and every instance reads the same bytes; a file with other bytes is refused. Each source records
  where it came from and its licence (the Guaguas feed carries none, and the example says so). The first Las Palmas
  example keeps its inputs and numbers, but now says that its map is the latest OpenStreetMap extract, so its numbers
  move when the map is refreshed. That description change clears its prepared data once, so it needs one run after
  this deploy; the reference run arrives unprepared and needs one run too.
- A run's staged copies of its uploaded sources are now deleted before the run is marked finished, not just after, so anything that sees the run end finds them already gone. Before, a look at the staging folder the moment a data preparation succeeded could still find one there, which is how the uploads test failed now and then in CI. No result moves.
- Public transport settings no longer save a project the run refuses, or show a check made for other settings. A pasted link the browser repairs (`https:/host/feed.zip`) is saved as repaired, instead of blocking every later save while its card said "Checking it…" forever; two copies of one timetable no longer crash the page; a timetable added with "Use the 2023 copy" is no longer offered "Use the newer copy", which moved the run to another year; changing the hours clears the days of any timetable they do not measure, its own days too, and the card's check names such days; switching between `legacy_v0` and `v1` checks the timetables again (only `v1` fills in blank stop times); a slow answer no longer replaces the check of newer settings; and a link whose file has changed can be pinned to the new file instead of removed and added again. No result moves.
- Public transport (GTFS): a pasted timetable link that carries its key in its query string (`?api_key=…`) no longer keeps that key in the project. The project keeps the link without its query; the query is sealed in the project's own store (AES-256-GCM, bound to the project and the link, under the new `GHSCI_GTFS__LINK_SECRET_KEYS` ring) and put back only on the request that fetches the file, so the key is in no draft, YAML export, snapshot, stored run or log line. Links saved with a key before are moved out at the first start with the ring set. Without the ring, a link with a query string is refused when it is added, with a message saying so; one saved before stays as it was until the ring is set. A run's download of a pasted link now stops after 10 minutes in all (`GHSCI_GTFS__LINK_DOWNLOAD_DEADLINE_S`), as the settings page's did, instead of only after a read went quiet. A link claiming a SHA-256 that is not its file's now counts against the 10 new links an hour like any other. The Mobility Database client no longer holds its lock while it waits its turn, and a reply of another shape is the catalogue being unavailable instead of a server error. A link without a query string is fetched exactly as before; no result moves.
- Public transport (GTFS): a timetable that is not quite GTFS no longer ends in a server error on the settings page or an unexplained failure of the run. A calendar dated in year 1 or 9999 (dates outside 1900–2199 are now read as no service; a row that runs from year 1 still runs), a calendar row with a field missing, a weekday flag that is not a number, or a time that is not one (an hour of twenty digits, or a frequency's time left blank, which now counts as no frequency, as gtfs-kit counts it) gets an answer, or "A timetable cannot be read". A timetable inside a zip of feeds that is also added on its own is measured once (the run used to stop on its duplicate stops), and one timetable added twice with different days is refused by name instead of keeping the second one's days. An hour written with a zero too many (`010:00:00`, in the hours or in a timetable) is read as `10:00:00`, so under `legacy_v4_16` it is measured instead of giving no headway. Under `v1`, a mode filter now reads suburban railway (route type 300) as rail, metro (500) and underground (600) as metro, and a monorail (405) as a monorail, not a metro. No result moves for a project without those inputs, Las Palmas included

- Public transport (GTFS), under `v1`: a stop counts as frequent service only when the service its headway reports runs on 80 % of the days measured. Those days are now counted in the direction the headway comes from (a stop served every 10 minutes one way on Mondays only, and hourly the other way every weekday, used to count as frequent), and over the days the whole timetable covers, not only the routes the project keeps (a tram line whose calendar ends midweek used to count as running all week). A project measured on a single day has no such share, so no stop counts as frequent service there and the stop's card on the map says "Not counted: measured on one day": measure a week instead. In Las Palmas, over the example's days, no result moves; measured on one day, its 448 stops within 20 minutes become none. Each stop also stores how many days its coverage is taken over. `legacy_v0` and `legacy_v4_16` are unchanged. Every project's data preparation reruns once after this deploy, since the loaders' code changed.
- Public transport (GTFS): a run no longer stops with an unexplained gtfs-kit error when, on a day it measures, the only trips running are outside the study area (a weekday line on a Saturday, or a line that ends partway through the stated week). That day has no service in the area: the other days are measured as before, and when no day has any, the run says "No public transport in the chosen days and hours". A timetable gtfs-kit still cannot work out now stops the run with "A timetable cannot be read", which points to the public transport settings. No result moves for a run that used to finish. Every project's data preparation reruns once after this deploy, since the loaders' code changed.
- A deploy that only rewords a docstring or a comment no longer makes every project prepare its data and compute its
  indicators again: the code a result is keyed on is now read as its syntax tree without docstrings, not as the bytes
  of its files. And an indicator whose input indicator was recomputed to exactly the values it had is reused instead of
  recomputed, because it is now keyed on those values rather than on the run that produced them; one whose own code,
  parameters or methodology changed still recomputes. Every result set records the digest of its values
  (`values_sha256`) for this, and an indicator task that reuses a result set counts `reused_result_set`. No value
  moves. Every project prepares its data and computes its indicators once more after this deploy, since every key is
  now computed differently; after that, only what changed recomputes.
- Every report ends with an "About these figures" page: the method and the SHA-256 of its rules, the software version,
  the OpenStreetMap replication time ("not recorded" when the extract does not say), the timetables with the hours and
  days they were measured in, the population release, the grid's cell size with how far the figures move with it, and
  whether the public transport coverage gate is on; then the data credits. The credits come from one registry, which
  the downloads and the results map read too: "© OpenStreetMap contributors" with the ODbL notice, GHS-POP and WorldPop
  with their DOIs, and each timetable's licence as its settings or the Mobility Database state it, or "licence not
  stated". A GeoJSON download carries them in an `attribution` member, a CSV download in a `Link` header, the
  snapshot's GeoParquet layer files in their metadata, and the results map's credit line shows them. The page is in
  English and Spanish (the Spanish awaits review); the other report languages print it in English. No value moves.
  Every report is rendered again once, and every project's data preparation and indicators run once more after this
  deploy, since the storage and snapshot code they are keyed by changed.
- Every computed result names the rules and the software it was computed with. A result set records the SHA-256 of its
  methodology's rules (`legacy_v0` included) and, under `legacy_v4_16`, whose rules change under one name at each parity
  step, how many legacy rules are aligned ("25 of 38 aligned"). It also records, by name, the libraries it ran on, the
  EPSG registry, typst, tippecanoe and DuckDB's spatial extension with its PROJ; the extension's GDAL and GEOS cannot be
  read and are recorded as unknown. A result's CSV download gains `methodology` and `methodology_sha256` columns and its
  GeoJSON a `result_set` member, so two results under one label but different rules can be told apart from the file
  alone. A run's lineage events name the files it read (SHA-256, OpenStreetMap replication time, the population dataset's
  DOI) and the result sets it computed, and an ingestion run that a later run reuses now names that later run instead of
  the first. No value moves. Every project's data preparation and indicators run once more after this deploy, since the
  loaders', the indicators' and the storage code changed.
- Snapshot layer files (the GeoParquet each indicator run publishes for analysis and the report) now come from one writer in both editions. Each carries one `geo` key instead of two on the local edition, a `geometry` column of Parquet's native GEOMETRY type in OGC:CRS84 (GeoParquet 2.0's type, beside a 1.0 key that older readers such as DuckDB 1.3 need), and rows in Hilbert order then by id rather than by id alone. The reporting scope file is zstd instead of snappy, and every snapshot file uses 100,000-row groups at zstd level 3. On a 200,000-cell grid a snapshot is about 5 % larger and takes about as long to write. An empty layer's file has no `geo` key, only the native type. Files already published are not rewritten. No indicator value moves.
- A project whose OpenStreetMap extract has left the server's download cache runs again, from the part of the map it
  clipped from that extract, instead of failing every time with "Treat as transient corruption — rerun the apply".
  Geofabrik replaces each region's file under the same link every day, so once the cache let the extract go it could
  not be downloaded again. A project's pin now records the extract's SHA-256; a rerun finds the clipped map and the
  OpenStreetMap data parsed from it by their recorded checksums and reads exactly what it read before, with no
  download. With nothing of the extract left (an extract too small to clip, or a study area that changed) the run says
  a newer extract is available (`osm_newer_extract_available`) and to check for source updates, which moves the project
  to the newer map and changes its results; a download damaged in transit still says to rerun, and a download for a
  pinned extract that brings other bytes is refused. The cache catalog lists the extracts a project is pinned to
  (`cache_retained_artifacts`), for an off-host archive to keep. No value moves. Every project prepares its data and
  computes its indicators once more after this deploy, since the loaders' code changed.
- The server no longer freezes for a moment on every new map tile once its tile cache is full. The cache kept one file per tile, and past its 1024 tiles each new tile made it list and open every file to choose one to delete — 20–110 ms during which no other request was answered, and up to 0.3 s when a pan asked for many new tiles at once. Tiles now live in one SQLite file in the cache directory, `map_tiles/tiles.sqlite`, written off the request path in about a millisecond or less; the least recently viewed tiles go first, and the cache also stops at 512 MiB (`GHSCI_CACHE__MAP_TILES__MAX_BYTES`). The first start after this deploy deletes the old tile files; tiles are made again as they are viewed. Tiles and their headers are unchanged.
- Every list in the API pages the same way: `limit`, now capped on every list, and `page_token` in; `next_page_token` and a `Link: <…>; rel="next"` header out. The administration lists' `cursor` and `next_cursor` are now `page_token` and `next_page_token`; the old names still work for one release. A run's incidents and an indicator's values (`/values`, 50 000 to a page) are paged now. The layer feed takes a `bbox` (`minx,miny,maxx,maxy`, longitude then latitude) and refuses a `limit` above 50 000. HEAD now answers on every GET route instead of a 404. `If-None-Match` takes a list of tags and weak `W/` tags, and the tile archives, report PDFs and template previews now answer it with a 304. A split-origin deployment can send PATCH. The sign-in, invitation, access-request and timetable routes send `RateLimit` and `RateLimit-Policy` headers saying how many requests are left. Reusing an `Idempotency-Key` for a different request is a 422 now, not a 409. A snapshot's `created_at` carries its UTC offset, and a malformed run id is a 400 instead of a 500. No result moves.
- The API's contract (`openapi.json`, and the typed client made from it) now says how each operation fails: an RFC 9457 problem by default, 400 for input that does not validate (it listed a 422 the API never sent), and the 401, 403, 404, 409, 429 and 503 its sign-in, ownership, maintenance and rate-limit checks answer. Tiles, tile archives, city cards, reports and downloads name the media type they send, and operation ids are the handlers' names (`login`, not `login_api_v1_auth_login_post`). Three errors that answered `{"detail": ...}` are problem documents now, with the same status: a busy database's 503 (`db_unavailable`, `Retry-After: 1`), the 422 for a `minimum` sent without `format=summary`, and a 405 or a 404 off the API. `docs/errors.md` lists every error code. No result moves.
- Scripts and notebooks can call the API without a browser. Preferences → Personal access tokens creates a token once you confirm it is you (your password, or an authenticator code for an administrator), shows it once with a copy button, lists each token's scopes and when it was last used, and revokes it. A script sends it as `Authorization: Bearer ghsci_pat_…`; it acts as you, but only to read your projects or to start and cancel their runs, as its scopes say, and never for account settings, other tokens or administration. Every token expires, after 90 days unless you choose up to a year, and changing your password or an administrator disabling your account ends them all. Signing in and the browser app work as before.
- Every page loads about 16 KiB less (Home 184 → 168 KiB compressed): the map's stylesheet now arrives with the map, and a second copy of a styling library is gone; nothing looks different. Turning on a large input layer on the Analysis map no longer freezes the page for over half a second while it is read: the map reads it in the background. A layer the server refuses now says so on the map instead of staying silently blank, and an expired session sends you to sign in from the map too. The sign-in page has a title in the browser tab.
- Analysis: the map can be read without a mouse. Tab to it, move it with the arrow keys, zoom with + and − or its new zoom buttons, and press Enter to hear (and see) the value of the cell under the crosshair at its centre. The legend now lists every class instead of only the lowest and highest value: each range, how many cells fall in it and what share of the people live in them; on a phone it starts folded into the colour strip. The legend sits on a solid card, so its text stays readable over any map. The Turbo palette is gone, because colour-blind readers could not tell its classes apart; a map set to Turbo is painted in blues until another palette is picked. An accessibility statement is published at /accessibility, linked from the Help menu and the sign-in page.
- Privacy: a privacy notice at `/privacy`, readable signed out and linked from the request-access form and the account menu, says what the app keeps about people, why, for how long and who else receives it — from the settings the server enforces — and who runs this deployment, from the new `GHSCI_PRIVACY__*` settings; anything the operator has not set is shown as not stated. Preferences → Account lets a signed-in person download what the app holds about them as one JSON file, its personal access tokens listed by name, scopes and dates (no password hash, secret or token value in it; five downloads an hour) and delete their own account, after typing its address and their password (an administrator re-verifies their authenticator; an account that signs in only with Google or GitHub signs in again first). Deleting is the same deletion an administrator starts: the account's projects, their results and its uploaded files go with it, and the only active administrator cannot. The API no longer writes uvicorn's access line, which carried each visitor's whole IP address into the journal; `deploy/` gains a journald drop-in and nginx files that keep logs 14 days and log only a visitor's network (docs/DEPLOY.md, "Privacy").
- Every page loads about 2.4 KiB less: the toast messages' styles now arrive with the toasts instead of in every page's stylesheet. Nothing looks different.
- Analysis: the workflow bar is one bar, the same size at rest, while a run goes and when it ends, so the map under
  it no longer jumps three times every run (it was 44 px at rest, about 90 px running and 66 px finished; now 87 px
  throughout). Each phase has a third of the track, whatever it took last time, so no name is cut off; its fill still
  follows time. At rest the bar says whether the results are ready, need an update or did not finish, and shows each
  phase's state and time; a phone shows the same two rows with short names and icon buttons, with no sideways scroll.
  Each phase's expected time, which paces its fill, is now the median of its last three runs instead of the last one,
  so one slow report (Florence's took 17, 35, 168 and 69 s) no longer skews the bar. The bar no longer predicts the
  time left in any form ("About 3 min left", "Finishing up", "No estimate yet"): it gives the time elapsed only.
- The worker imports every module its threads load before it starts them, so a download, publication or indicator thread never makes a module's first import (the cause of the `_ModuleLock` deadlock). Tests compare that list with the code, and the worker logs `module first imported on thread …` for anything they cannot see. A data preparation worker starts about 1 s later on its first pool, an indicator worker about 0.8 s. No result moves.

- A data preparation run no longer stops with `deadlock detected by _ModuleLock('ghsci.cache.sources')`. The worker's download threads (OpenStreetMap, population, public transport) each made the process's first import of the shared cache, from two sides at once, and Python's import locks deadlocked; the cache now loads when the worker and the API start, before any thread, and two import contracts keep it below the loaders. No result moves. Every project's data preparation reruns once after this deploy, since the loaders' code changed.
- Analysis: while a run goes, the workflow bar shows the whole run instead of a 2 px line for one phase. It says what is
  happening, the step running now and the time elapsed, and has a real Cancel button, over one track for the whole run.
  The track never starts again at zero between phases, never shows 100 % before the run has ended, and holds short of
  full when a phase runs past its usual time. On a phone the run fits two lines, and tapping it opens the whole run in a sheet. A run that ends well turns the track
  green for a moment and says how long it took. The Indicators panel no longer repeats the step count.
- A running analysis follows you off the Analysis page. On Settings and Data the top bar's black "Running… 3/10" button
  is now a capsule — a ring that fills with the run, and its phase — that opens the same run card the
  phone sheet shows, with a way back to Analysis. The browser tab shows the run's share in its title and icon, and a
  tick (or a cross) once it has ended unseen; coming back says what happened. On a computer, "Notify me when it
  finishes" raises a notification when a run ends in a background tab (the browser asks for permission only then).
  Phones get the tab and the message, not notifications: their browsers stop background tabs.

- Under `v1`, a transit stop's card on the Analysis map no longer calls a stop "Frequent" (or "≤30 min") when it has service in the hours on too few of the days measured for the frequent-service indicators to count it (`v1` asks for 80 %); it says "Only on some of the days measured". The indicators response now names the built methodology's `gtfs_coverage_gate`. Legacy methodologies are unchanged.

- Legacy GHSCI 4.16's method no longer refuses a large study area. It used to stop at
  "This area is too large for legacy GHSCI 4.16's method" above 1.5 million street
  network nodes; Greater London (2.7 million) now builds its street network that way in
  about 5 minutes and 12 GiB, half of what one run may use. A run that needs more memory
  than the deployment allows is stopped by the same limit as every other step. Every
  project's data preparation reruns once after this deploy, since the loaders' code
  changed.

- Public transport (GTFS) inputs: a custom window bound is read as GTFS `HH:MM:SS` (a one-digit hour such as `7:00:00` is padded; under `legacy_v4_16` such a window used to give every stop a null headway, and now gives its real one), and malformed bounds are refused. Header names with spaces around them no longer stop a run. The same timetable added twice is read once. Days that cannot be meant (a range without its representative date, a representative date outside its range, a range over a year) are refused instead of being changed silently. Two pinned copies of one feed keep their own days. A project with an uploaded timetable no longer recomputes its transit layer on every apply.
- Settings › Public transport lists only timetables that serve the study area: a timetable appears once its check finds stops inside the area, not because the catalogue's box for it grazes the area. Timetables that can't be checked before they are added fold into one line, those with no stops in the area are left out, and those the catalogue gives no location (Melbourne's PTV) are found by search. Feeds served from a CDN can now be checked.
- Public transport (GTFS) fetches are tighter: every zip is checked for its compression ratio as a whole, the row checks included; a cancelled or stalled catalogue download stops within its read time; addresses that hide a private IPv4 inside IPv6 are refused; secrets named after their service (`transitland_api_key`, `GHSCI_GTFS__…`) are redacted from stored diagnostics; and a project's settings can no longer force a refetch of the copy other projects share. If a Transitland key was ever configured, rotate it.
- Public transport (GTFS): the days ghsci picks are judged against the usual service near the study year, from the days that run: a small service listed to 2099, or a cut-back timetable longer than the full one, no longer makes a few-trip week count as a full one (all methodologies, projects that state no days). A calendar row to 2099, or a crafted one to year 9999, is read only around the study year, and of two weeks as near, the one whose days come nearer is picked.
- The results map paints every indicator on the grid as soon as it is published, at every zoom: an indicator its tile
  archive does not carry (computed mid-run, after a failed tile build, past the 24-indicator archive cap, or from an
  older archive after a rerun) is drawn from tiles made on request, with exactly the archive's values. "Not on the map
  yet" shows only while a run is still building the grid's overview blocks, and the map asks again on its own; "Zoom in
  to see this indicator" is gone. Switching indicators never blanks the map, and overview tiles on a large grid are
  read from blocks stored once per grid (hundreds of milliseconds instead of seconds). The tile archive now keeps the
  few overview blocks too small to see, which it used to drop, so each project's archive is rebuilt once on its next
  run. A slow tile read stops after 15 s instead of holding a connection. The server needs PostGIS 3.4 or newer.

- Settings › Public transport is rebuilt.
  - It lists the timetables for the study area at once, ranked by how much of the area each covers. Every row fills in as it is checked: modes, stops in the area, dates, size.
  - Expired timetables are grouped, national ones are folded, and two copies of one network are labelled as such.
  - Add downloads and checks a timetable in the background; a card shows the progress, then the stops the run will measure.
  - The days read "picked from your timetables", and the days and hours can be set instead.
  - The page reads in Spanish too (machine-translated, marked draft until reviewed).
  - With a free Mobility Database token in the deployment (`GHSCI_GTFS__MOBILITYDATABASE_REFRESH_TOKEN`), a timetable whose latest copy does not run in the project's year offers the copy of that year.
  - A network the catalogue lacks can be added from a link to its GTFS .zip, or uploaded. A link is fetched from the public internet only and pinned to the copy that was checked.
- Public transport (GTFS), behind that page:
  - Every feed download goes to the public internet only. The Transitland key is stored as a secret and scrubbed from stored runs.
  - Projects get a ranked list of timetables for their study area, each row checked with small reads of the zip.
  - The loader reads only the trips that serve the study area. Same results, much less memory on national feeds.
  - A project that states no transit days is measured in a full weekday week picked from its timetables, near legacy's late-spring window.
  - A timetable added from the list is downloaded and checked in the background and pinned to its exact file.
  - Every read a timetable needs is bounded: range reads take only the bytes asked for and stop at a deadline, a link's download stops after 10 minutes, a zip is checked before anything reads it, and a calendar spanning centuries is refused. A timetable that cannot be read no longer stops the days of the others.
  - A link that cannot be fetched (not https, a name and password in it) is refused when the project is saved; its citation keeps no query string.
  - A timetable read with range requests always gets every byte it asks for: a short read had made zipfile call a good feed truncated, and its days were left out.
  - A run whose public transport layer would be empty now stops with a message pointing to the settings.
  - A zip of feeds, one per mode (Melbourne's PTV), is read as its feeds: 13,993 Melbourne stops measured from one download.
  - The loader holds about half the memory on a city feed (Rome: 3.2 GB to 1.4 GB), with the same results.
  - "Use the newer copy" downloads that copy and pins it with its own hash (it pinned the new copy with the old file's hash, and the next run was refused); "Try again" refreshes the card; a card checks its timetable again when the saved days, hours or area change, and stops asking for a download the server has forgotten twice.
  - A card says how many stops in the area have no times in the timetable (left out unless interpolated), and when the days measured run past the timetable's dates; a picked week reads in order whatever its representative day; a link already listed is shown, not added twice.
  - Under `v1`, a stop counts as covered on a day only when it has a departure inside the hours measured, not any departure that day: a stop served every weekday at midday but in the morning peak only on Mondays is no longer frequent.
  - A requested day past a timetable's calendar is left out of its coverage share instead of counted as a day without service, so a timetable that ends mid-week no longer drops its stops under `v1` (methodology decision).
  - Stops that every trip passes with blank times (GTFS allows them between timepoints) are counted and said; `v1` interpolates their times, as gtfs-kit and ArcGIS do, unless the project chooses otherwise (methodology decision; every `v1` GTFS project runs its transit layer once more).
  - Under the legacy methodology, a stop served only by a frequency-based trip (`frequencies.txt`, how many metros and BRT lines are written) is no longer dropped when the trip's template times fall outside the hours measured; its trip count is the frequency's departures, and its coverage the share of the days the trip runs.
  - Hours that cannot be measured (not HH:MM:SS, or ending before they start) are said next to the field and not saved; days set that new hours do not measure go back to being picked; a single day the hours do not measure cannot be chosen. The server names such days or hours (`gtfs_service_day_invalid`) instead of calling the timetable unreadable, and the page shows why.
  - The days picked from the timetables count only the trips of the routes the project measures (its modes and operators, and legacy's ten modes).
  - An operator filter on a timetable with one operator, whose routes leave the operator out (GTFS allows it), keeps or drops the timetable by that operator instead of being ignored.
  - Under `v1`, a mode filter counts a route of an extended type (100–1700, used by Swiss and German timetables) as its base mode, so 700s are buses (methodology decision). Legacy's ten modes still leave them out, now with a warning, and an empty layer's message names the filters.
  - Results do not move for any project that states its days. Under `legacy_v0` and `v1`, stops served by frequency-based trips (`frequencies.txt`) now get their headway.
  - Transit stop ids change once, since a feed is now named by its content. Every GTFS project's data preparation runs once more after this deploy.

- The transit stop reader has a third way of counting a stop's service, legacy GHSCI's counter with two rules that depend
  on how a feed is written put right (times read as times, not as text, so a feed with `7:15:00` keeps its morning; the
  last stop of a trip, where nobody boards, and a stop with no pickup not counted as departures) and one made visible
  (a stop with a counted departure from a trip that has no `direction_id` is stored as not split by direction, and the
  run says how many; the headway there is still pooled, as in legacy and in the other tools). No method uses it yet:
  nothing a project computes changes. Every project's data preparation runs once more after this deploy, since the
  loader code changed.

- Fixes. A project on the "reviewed corrections" method (`v1`) no longer stops with an error
  when a kind of place (a stop with a service every 20 minutes, a large park) is absent from
  the study area: its map squares score 0 for it, as on every other method. On the same
  method a map square's access to public transport is the average of each street point's
  better score of the two sources, as it is on the default method, instead of the better of
  the two squares' averages (which read too low when different points of a square reach
  different sources); the other methods do not move. Text in the settings and the
  documentation that said something the code does not do was corrected (the transit window
  includes its end in the default model, a map square is kept when it touches the study area,
  the coincident-point setting is decided by the method, and others). The `v1` public
  transport figure runs once more after this deploy.

- The city's sample-point count is the number of sample points in the map squares the
  analysis keeps, as legacy GHSCI counts them, instead of every point inside the study
  area outline (Las Palmas: 26,722, was 26,744; legacy 26,721). A point in a square with
  under a tenth inside the area no longer counts. This is the default method; a project on
  another grid (Settings › Aggregation) keeps the outline count. Every project's city
  sample-point count runs once more after this deploy.

- The city's street intersection count, and the density per km² built on it, count as legacy
  GHSCI counts them: the intersections inside every map square that touches the study area,
  whole, instead of only those inside its outline (Las Palmas: 4,415, was 4,343). This is the
  default method; a project on another grid (Settings › Aggregation) keeps the outline count.
  Every project's two city intersection indicators run once more after this deploy.

- The city's area, and the densities per km² that divide by it, are measured as legacy
  GHSCI measures them: flat, in the project's metric CRS, instead of on the ellipsoid
  (6e-7 apart for Las Palmas, in an equal-area CRS; up to 0.1 % in a UTM zone). This is
  the default method; a project on another grid (Settings › Aggregation) keeps the
  ellipsoid. Every project's region and city indicators run once more after this deploy.

- The city has the plain average of its map squares as well as the one weighted by where
  people live, for neighbourhood population density, neighbourhood street connectivity,
  daily living amenities and walkability (legacy GHSCI's city table holds both). They
  appear in the city summary and the metric picker as "… simple average". New for every
  project; nothing that existed moves. A project's indicators run once more after this
  deploy to compute them.

- The map grid has the cell's own area, population, intersection count and intersection
  density as maps, next to the city figures of the same names (legacy GHSCI's population
  grid keeps all four). They are new for every project and every methodology; nothing
  that existed moves. A project's indicators run once more after this deploy to compute
  them.

- A stopped run explains itself in plain words. With sign-in on, the failure card in
  the workflow panel could not load the failure's details (its request was refused
  for the project's own owner) and only said "The last run did not complete", while
  the task list printed the raw error underneath. The card now names the step and
  what to do; task rows say "Stopped" or "Skipped" in plain words, with the raw error
  behind "Technical details"; the map's "Analysis stopped" banner steps aside while
  the panel is open; and the panel says "stopped" throughout instead of "failed".

- Deploys: the server now fetches each tested build itself. The GitHub runner that used
  to push builds onto it, its admin rights there, and the two manual workflows that ran
  through it (collect logs, reset project data) are gone; both are now commands run on
  the server. Nothing changes on screen, and no project's data is recomputed.

- A run no longer stops at the population grid with "computed an overlap fraction of
  1.0000002…, … probably not in the same CRS" when the study area's boundary has a
  corner within millimetres of a grid cell's edge (it happened for Rome, Georgia).
  That was rounding in the geodesic area of the cell, not a CRS error; the check now
  allows for it, and still stops a cell that is really in the wrong CRS. Projects
  that ran before get the same results; every project's data preparation re-runs
  once after this deploy, since the loader code changed.

- Code tidy-up in the storage layer (the control-plane migrations directory is named in
  one place; a stale comment). Results are unchanged, but every project's data
  preparation and indicators re-run once after this deploy, since the storage code
  they fingerprint changed.

- The orchestrator no longer builds run and task events that nothing received (the
  live progress stream they were for was removed long ago; progress is polled from the
  run's own status). The worker also stops reading each task back from the database
  just to build one. Nothing changes on screen, and no project's data is recomputed.

- The server no longer keeps a per-run event log. It recorded every step of every
  run for a live progress stream that was never built, and nothing read it: progress
  has always come from the run's own status. Existing databases drop the log the
  first time the upgraded server starts. Nothing changes on screen.

- A run refused for a setting now links to the settings page that fixes it, in plain
  words and without Run again: the study area (a missing or unreadable file, a place
  without its boundary, no streets inside it) to Region; the population raster
  (missing, not covering the study area, unusable with the chosen grid) to
  Population; the OpenStreetMap extract (not covering the area, incomplete, unsorted)
  to OSM Data; a public transport feed or its representative service date to Public
  transport; indicator settings naming indicators the project cannot compute to
  Indicators; a project name that no longer matches to General; custom data sources
  to Config. They used to show a generic message and link to General.

- An indicator run refused because the street network's travel mode is cycling or
  driving (their one-way streets cannot be routed yet) now says so and links to
  Settings › Street network. It used to show "An unexpected error stopped the build."
  and offer Run again, which fails the same way.

- An indicator run with nothing to compute (every indicator turned off, or the ones
  left need data the project does not have) now says so and links to Settings ›
  Indicators. It used to show "An unexpected error stopped the build." and offer Run
  again, which fails the same way.

- A run refused for its map projection (in degrees or feet, or made for another part
  of the world) now says so and links to Settings › Region. A run refused before any
  step ran (its configuration checked at launch, or by the worker while preparing)
  used to record no incident at all, so the failure screen said only "The last run
  did not complete." and linked to General; it now keeps one, and the screen shows it.

- Every setting can be changed, and Settings › General › Restore default settings puts
  them all back: with the defaults, results reproduce legacy GHSCI 4.16's. It resets the
  grid, the acquisition buffer, the street network, population, open space and indicator
  settings, and keeps the project's name, study area, map projection and data sources.
  Legacy GHSCI's grid no longer refuses a run whose street network settings differ from
  the defaults (another travel mode, "Simplify graph" off, a connection threshold): it
  builds the street network legacy GHSCI's way with those settings. Every project's data
  preparation reruns once after this deploy, since the network loader's code changed.

- A run refused because its region is too large for legacy GHSCI 4.16's street
  network build now says so in plain words and links to Settings › Aggregation, where
  a grid other than legacy GHSCI's switches the project to the GHSCI method. It used
  to say "a step produced fewer records than this project requires", offer Run
  again (which fails the same way) and link to General.

- Settings: the analysis method is no longer a setting of its own. The grid chosen under
  Aggregation carries it: legacy GHSCI's grid runs legacy GHSCI 4.16's method, any other
  grid the GHSCI method (a project on the reviewed method keeps it on every grid). The
  map projection moved from General to Region. A project whose method and grid were
  paired otherwise keeps its method until a grid is chosen.

- New projects now use legacy GHSCI 4.16's method and its 100 m population grid by
  default, so their population figures match legacy GHSCI's: on legacy's Las Palmas
  example, every grid cell's population and the city's population and density come out
  equal. The GHSCI method (exact population counts) is one choice away: any grid other
  than legacy GHSCI's under Settings › Aggregation. Settings › Region sets the map
  projection; legacy GHSCI uses each study's own (EPSG:5635 for Las Palmas). Existing
  projects keep their method, grid and rounding. The built-in Las Palmas example
  switches to the new defaults and rebuilds its data once.

- `GHSCI_PERSIST_SAMPLE_GRAIN=1` keeps the sample-point results again. Since
  early September, when runs started cleaning up their own history, those rows
  were written and then deleted the moment the run published, so a research run
  ended with every sample-point result set empty. They now stay until an
  explicit Maintenance reclaim. Runs without the setting are unchanged.

- Population: a city's population and its population-weighted results no longer
  depend on the grid size. A grid cell on the region's edge used to count its people
  in proportion to its area inside the region, which on a coast put people in the sea:
  Las Palmas lost 0.5% of its population at 200 m cells, 3.8% at 500 m and 11.9% at
  1000 m, and some 1000 m access figures moved by up to 6%. Each edge cell now counts
  the people its population pixels actually place inside. Also: WorldPop projects
  near a border with a country WorldPop publishes nothing for (every Rome region
  reaches the Vatican) or on a coast no longer fail to build; a cell with no
  population data no longer changes the street-junction density around it; empty
  WorldPop countryside in the buffer counts as unpopulated, not unknown, so densities
  near the region's edge are no longer overstated (by up to 26%); zoomed-out
  population density maps show people per km² instead of up to four times more; an
  invalid (self-crossing) study-area polygon is repaired once instead of halving its
  area; under the v1 method, a grid cell whose access could not be measured is left
  out of the city's percentages instead of counting as no access; and the datasets
  are cited with their DOIs (WorldPop's was wrong). Projects on a custom grid, a
  coarser Standard grid level or WorldPop show their results out of date once
  ("The population data was updated").

- A new methodology version, `legacy_v4_16`, reproduces legacy GHSCI
  (global-indicators 4.16) rule by rule. Its first rule: the region's population
  and population density count every grid cell that touches the region with all
  its people, as legacy's "Population estimate" does, where the other versions
  count each border cell's share inside the region; the density is reported as a
  whole number, as legacy stores it. With the legacy population grid
  (`resample_m`) and rounding, Las Palmas gives legacy's 379,235 people and
  10,192 people per km² exactly. Its second rule: the margin around the study
  area that data is collected from (the acquisition buffer) has legacy's corner
  shape, 8 segments to a quarter circle where the other versions draw 16, so
  Las Palmas collects the same 10,831 grid cells as legacy instead of 10,841.
  The extra ten lie beyond the study area, and its population and density do not
  change. Its third rule: the street network is built the way legacy builds it.
  Legacy reads the streets with their one-way directions, folds them into one edge
  per street and drops dead ends shorter than half the sample-point interval (15 m
  at the default 30 m); the direction a street is stored in then decides where its
  sample points sit, since they start at the edge's first end. Las Palmas gives
  legacy's 11,979 nodes and 17,365 edges, each with legacy's ends, direction and
  street type, and all 26,743 of legacy's sample-point origins land on legacy's
  points. As in legacy, two streets of different OSM ways that meet on the same pair
  of nodes become one edge (50 pairs in Las Palmas). This build holds the whole
  network in memory and is refused for a region of more than 1.5 million network
  nodes, so a new project over such a region has to choose another grid, which runs
  the GHSCI method, for now.
  Its fourth rule: a street node counts as an intersection when at least two streets
  are left at it on that network, as legacy counts them (the count OSMnx stored was
  made before the dead ends were dropped and the network was cut to the collection
  area). Las Palmas gives legacy's 5,591 intersections in the same places, and every
  grid cell the same count (10,831 of 10,831); the intersection density around a
  sample point, and the walkability index built on it, move accordingly, mostly near
  the edge of the collection area.
  Its fifth rule: the walking sample points are placed as legacy places them. One
  point where several streets meet instead of one per street, none on streets OSM
  tags `trunk` or `trunk_link` (a street with several tags, one of them `trunk`, keeps
  its points), each point's distances to its street's two end nodes in whole metres,
  and, when the project keeps sample points out of open space, none inside any area
  of open space, public or not (legacy also keeps them out of private gardens and
  sports grounds, which ghsci's access indicators do not count as parks). Las Palmas
  goes from 32,951 sample points to 26,744 against legacy's 26,743; the other nine
  lie within 2 mm of the edge of an area of open space, where a point can fall on
  either side. Access results move accordingly.
  Its sixth rule: a destination (a point of interest, a transit stop, an open-space entry
  point) can attach to a street that starts and ends at one node, a loop such as a
  cul-de-sac circle, as in legacy; the other versions pass such a street by and use the
  next nearest. In Las Palmas 30 of the 9,921 open-space entry points sit nearest a loop.
  Every other snap already matches legacy's, in the street and in whole metres.
  Its seventh rule: distances to the nearest destination are measured as legacy
  measures them. The 500 m limit bounds the walk along the network and the walk along
  the destination's street is added after it, and the destination's offset and each
  node's distance are whole metres. Given legacy's own network, destinations and
  origins, Las Palmas gives legacy's distances exactly, for all eight categories and
  the same origins without one; with ghsci's own destinations, 99 % of the transit
  distances equal legacy's, from almost none before. A distance is now a whole number
  of metres, and an origin with no destination within a 500 m walk has none (before,
  up to 1,500 m).
  Its eighth rule: destinations are made from OSM the way legacy's import presents it.
  An area (a market hall, a station building) is placed at the centroid of its outline,
  not at a point on its surface; a multi-part area is one destination per part; a line
  drawn for a platform is not a destination; and the destination setting "Duplicate
  handling" now defaults to counting every matched element, as legacy does (Las Palmas:
  1,170 public transport destinations, not 1,123). Las Palmas gives legacy's 2,768
  destinations, every one within 1.4 mm of legacy's; the distance to the nearest shop,
  market or stop then equals legacy's for 99.7 to 99.8 % of the sample points (from 85
  to 99 %).
  Its ninth rule: areas of open space are made from OSM the way legacy's import presents
  it. A park drawn as a multipolygon is one area per outer ring; the ring of each area is
  ordered as legacy's import orders it, so the 20 m entry points along its edge fall where
  legacy's fall; roundness and the 800 m limit use PostGIS's bounding circle; areas within
  1 mm of each other join; a park the exclusion mask cut into pieces is lost from its area,
  as in legacy; and an area is large when it is more than 1.5 ha, not at least 1.5. On Las
  Palmas the distance to the nearest public open space equals legacy's for 83.6 % of the
  sample points (from 31.3 %), and no sample point has a distance where legacy has none.
  Its tenth rule: how often a transit stop is served is counted as legacy counts it. A
  stop's headway is the length of the time window divided by its departures in it, rounded
  to whole minutes, per direction and day, averaged over the days it runs, the lower
  direction kept; the end of the window is not part of it, a stop with one departure has the
  whole window, and a feed's frequencies.txt is read. Las Palmas gives legacy's headway for
  all 837 stops of its feed (12 matched before), the same 723 stops within 30 minutes and
  485 within 20, and the share of people near a stop that runs every 30 minutes follows.
  Its eleventh rule: a place type that no sample point can reach has no access score. Where
  legacy GHSCI finds no convenience store within walking distance of any sample point, the
  score is missing for every point rather than 0, and the daily living score adds the scores
  that exist. Las Palmas reaches every place type, so nothing moves there.
  Its twelfth rule: the access figure of a map square is the share of its walking sample
  points that reach the place type, as in legacy GHSCI, and not one point per square (which
  could only read 0 or 100). Las Palmas gives legacy's figure in 3,034 to 3,068 of legacy's
  3,068 squares for each of the nine place types (2,646 to 2,834 before), and the
  population-weighted city figures move from 0.4 to 2.2 points below legacy's to within
  0.26 points of it.
  Its thirteenth rule: a project that chooses no transit analysis window is measured over
  07:00–19:00, as in legacy GHSCI, and not over the 07:00–10:00 morning peak; the window
  picker opens on it. A window the project sets is used as set, and the other versions keep
  the morning peak. Las Palmas with no window chosen: 817 of 817 stop headways equal legacy's
  (334 before), and the stops served every 30 and every 20 minutes are legacy's, stop for stop.
  Its fourteenth rule: a map square counts only if at least a tenth of it lies inside the
  study area, as in legacy GHSCI. A square with less has no figures and weighs nothing in the
  city's; it still counts in the area's population, as in legacy. In Las Palmas 12 squares
  that legacy leaves out no longer carry figures, and the access and walkability map layers
  have exactly legacy's 3,068 squares, no more and no fewer.
  Its fifteenth rule: the city's figures (the share of people near a shop or a stop, the
  walkability and density averages) weigh each map square by everyone who lives in it, as in
  legacy GHSCI, not by the part of them inside the study area, and a square with no figure
  keeps its people in the total. Las Palmas: the convenience, bus-stop and any-transit shares
  equal legacy's to 14 decimals (0.07 to 0.26 points off before); the others are within 0.07
  points, which is the squares' own figures.
  Its sixteenth rule: a map square's area is its flat area in your project's projection, as in
  legacy GHSCI (exactly 0.01 km² for a 100 m square), not its area on the globe. Las Palmas: the
  area and the people per km² of every square equal legacy's to the last digit (3 and 448
  squares before), and the walking neighbourhood densities equal legacy's in 3,036 to 3,039 of
  3,068 squares (none before).
  Its seventeenth rule: a street node, a street intersection and a walking sample point are
  put in the map square they fall in by the square's exact outline, as in legacy GHSCI, not by
  its stored shape, which a projection's round trip moves by a millimetre or two. Las Palmas:
  the walking neighbourhood densities of all 26,739 sample points equal legacy's to the last
  digit (26,684 before), and the map squares' densities equal legacy's in every square but the
  nine that hold one of the sample points that differ at the edge of a park.
  The grid chosen in Settings › Aggregation decides the version. Existing projects are
  unchanged; a project on it rebuilds its street network and population grid on its next run.

- The distance and access score of every sample point to a large public open space (more than
  1.5 ha) and to a stop with service every 30 or every 20 minutes are computed again, as in
  legacy GHSCI; they were dropped in September because nothing used them, and the grid access
  of the next parity step does. A project stores about a third more results; list the slugs in
  `indicators.disabled` to skip them.

- Legacy GHSCI's population grid can be built inside ghsci. Under
  `aggregation: {method: raster_pixels, resample_m: 100}` the population raster is
  clipped to the buffered region's bounds and resampled with GDAL's `sum` onto 100 m
  cells in the project's `metric_crs`, exactly as legacy GHSCI does it, before its
  pixels become cells. Reproducing legacy's population no longer needs legacy's own
  output raster as an upload: on legacy's Las Palmas 2025 example the lattice and the
  integer populations equal legacy's on every cell. Configuration and API only; the
  setting is off unless set, and existing projects are unchanged.

- Settings › Aggregation says what each grid is in plain words. The grid types
  (Standard grid, Custom grid, which used to be called "Custom fishnet", and Raster
  pixels under the legacy methodology) are a list of choices that each describe
  themselves and when to pick them, instead of one paragraph of jargon that read the
  same whichever was selected; the settings below are only the selected grid's;
  a cell size that cannot work is said so instead of being silently ignored; and the
  "too fine for your region" warning (here and on Region) now states the cell count,
  the limit and what to do about it.

- Recomputing a project's indicators no longer leaves the results map showing
  the old values. The map paints each metric from values baked into the grid's
  tile archive, and a recompute rebuilt that archive in place under the same URL,
  which the server tells the browser to keep for a year. Two more copies of the
  same stale fact followed it: the cached layer list (keyed by a build version a
  recompute does not change) and the file registry (first write wins on the
  path), so a newly computed metric was never advertised as baked and painted as
  no data until the next full data preparation. A rebuilt archive is now a new
  file at a new URL (`?r=<revision>`), the previous one is kept for pages still
  holding the old layer list, and the cached list and the analysis page's layer
  state follow the archive on disk. Existing projects keep serving what they have
  until their next run bakes the grid.

- A loader that re-runs on unchanged data no longer rewrites it. Every apply
  used to retire and re-insert all of its observations and relationships, even
  identical ones: new ids, new lineage rows, and a bumped generation that made
  every indicator downstream recompute. On a London re-run that was about two
  million new row versions and most of the data-preparation time
  (sample_points spent 386 s re-linking 1.6 million points). An identical row
  is now kept, with its id and the run that wrote it; only rows that differ
  are re-issued, and generations move only when something changed. Both
  storage engines, columnar and row writes alike.

- A re-run after a deploy that changed no data-preparation code reuses the
  prepared data instead of recomputing it. Each loader's reuse key included
  the deployed commit, so any deploy (an API, frontend, indicator or deploy
  script change) made every loader recompute and rewrite identical rows on the
  next run: about 14 minutes for London on production. The key now follows the
  code the loaders actually run, including the storage code they read and
  write through, and the numeric and geometry library versions. The first run
  after this build recomputes data preparation and indicators once.

- A project can no longer hold two current copies of the same grid cell. Each
  cell's `cell_key` (lattice, row, column) is its logical identity, and a
  second source keeping a current copy of the same lattice would count the
  same people twice in every aggregate. Such a write is now refused; row ids
  stay versioned (ADR 0011). Production had no duplicate when this was added.

- A project whose region is an uploaded file no longer recomputes everything on
  every run. Each upload is staged to a fresh random path, and that path was
  part of the region's identity and stored on the region feature, so identical
  bytes counted as a new region and every downstream loader ran again. The
  file is now identified by its bytes. The street-network feature also stops
  carrying build timings, which made an identical network look changed after a
  rebuild. The first run after this build re-issues the region and network
  features once.

- Indicator results are recomputed when code they depend on changes outside
  the indicator package (geodesic-area helpers, network profiles, the storage
  adapters that read their inputs) or when a numeric or geometry library is
  upgraded. Before, only the indicator package itself and the spatial core were
  part of a result's code identity, so such a change could reuse a result the
  new code would compute differently. The first indicator run after this build
  recomputes every indicator once.

- Grid cells are reprojected in one batch instead of one at a time. Building a
  grid transformed every cell into EPSG:4326 through a separate call, and the
  off-frame path then transformed every cell again into the raster's CRS; each
  loop paid a Python call and a PROJ call per cell, over hundreds of thousands of
  cells. The vertices now go out as two coordinate arrays, get projected in a
  single call and are written back, which is the same arithmetic on the same
  values in the same order: the emitted cells, observations and lineage are
  byte-identical (checked as a sha256 over 80k features on both allocation
  paths). In isolation the derive step goes 86 → 63 us/cell where the source is
  congruent with the grid and 242 → 191 us/cell where it is not; driven through
  the real workflow API on a whole city (Monaco, 18,384 cells, two runs per arm
  in fresh data directories) its grid step goes 4.53 s → 3.90 s, −14%, with
  every one of the 48 tasks succeeding and all 49 indicator value digests
  unchanged. On Rome's last run the grid step was 129.8 s of 195.2 s, so expect
  18-27 s off it. Nothing about the science moves; this is the same footprint of
  record, computed faster.

- Turning the population gate off actually reaches new projects. The frontend
  kept its own copy of the backend's defaults and seeded every new project's
  draft with the old on-at-one-person value, so a change made in the settings
  model reached nobody who created a project through the UI — two cities were
  configured the old way before it was caught. The seed now uses the disabled
  threshold, the settings editor no longer re-applies the old value to configs
  that omit the field, and a test pins the frontend's seeded sample-point
  defaults against the committed backend schema so the next drift fails loudly.
- A tile build no longer reports indicators it never managed to look up. The
  step that decides which indicators to bake answered "none" on any error, and
  the archive's manifest then published that as the project's actual state —
  which is how one cancelled query produced a map that looked plausible and was
  wrong. "None computed" and "could not find out" are now different outcomes:
  the second fails that one layer, which falls back to dynamic tiles and is
  rebuilt on the next run, instead of shipping a false claim. An archive built
  with indicator attributes is also no longer reused by a run that has none to
  declare, so the tiles and the manifest cannot disagree.
- Accessibility is now measured wherever the street network runs, not only where
  people live. `sample_points.origin_pop_threshold` is off by default; on the Las
  Palmas example it had been removing the sample points from 619 of the study
  region's 6,758 cells, leaving each estimated from a single representative
  point; turning it off took the sampled cells from 4,471 to 5,090 and the
  sample points from 43,528 to 46,382. Population re-enters where it belongs, as the weight in
  the population-weighted aggregates. The packaged Las Palmas example opts back
  in (template version 4) so it keeps reproducing the published v0 origin set;
  any project reproducing published GHSCI v0 numbers should do the same. Reasoning
  and measurements in
  [`METHODOLOGY_DECISIONS.md`](docs/architecture/METHODOLOGY_DECISIONS.md).
- The map no longer paints an indicator it cannot show faithfully. Below a grid
  layer's native zoom the tiles carry aggregate blocks labelled with one member
  cell's id, so an indicator that is not baked into the tiles was being painted
  with that single cell's value across the whole block — a different claim about
  the data, not a coarser one, and the legend said nothing. Those blocks now read
  as no-data and the legend says to zoom in.
- The map now appears when a run finishes. The tile bake reads a project's
  indicator results the instant the indicator phase ends, and the partition
  holding them was created empty with the project — so the bake planned its
  slug query against a relation the planner believed had no rows, and picked a
  shape that is right for zero and catastrophic for a city's worth. On the
  deployment that statement was planned 32 seconds before autoanalyze reached
  the partition and was still burning CPU 4m40s later, with the map stuck on
  "computing"; with statistics present it takes 193 ms. The indicator persist
  now refreshes its own partition's statistics in the transaction that writes
  them, the same guard the curated apply already makes for `feature` and
  `observation`, and the bake's slug query carries `project_id` so it prunes to
  one project's partitions.
- The factory reset now purges the control plane before PostgreSQL, so a
  failure on either side can no longer leave projects the UI still lists with
  their data gone (the 2026-09-09 shape); and the reset is exercised in the
  release gate's own tier, through the route, over completed workflows on both
  editions — the state that broke it and that no gate had ever seeded.
- Administration › System › "Delete everything" (factory reset) works again on
  the Postgres edition, and finishes in seconds instead of minutes. It used to
  spend six minutes in row-by-row `DELETE FROM feature` (1.25M rows, one
  foreign-key check per referencing table each) and then fail with
  `NOT NULL constraint failed: project_phase_state.current_output_id` while
  purging the SQLite control plane — after PostgreSQL had already been emptied,
  so every retry answered 503 while the first attempt was still running and 500
  when it ended. The control-plane purge no longer tries to NULL pointers that
  the schema forbids (the table is deleted before the outputs it points at), and
  the PostgreSQL purge drops each project's partitions and truncates the parents
  instead of deleting rows.
- Persisting a population grid on the Postgres edition no longer takes minutes
  to hours. The foreign-key check every observation-lineage row runs against
  `observation` was reusing a plan cached while the project's partition was
  empty, so each of the 183k rows of a 183k-cell city scanned the whole
  partition: 2802 s to persist, quadratic in the grid. Each bulk insert into
  `feature` and `observation` now refreshes its own partition's statistics
  inside the writing transaction, which replans the check against a populated
  relation (0.7 s for 60k rows in the reproduction). The population-weighted
  rollups (`pop_*`) also stopped scanning every project's partitions: their
  joins carry `project_id`, and they pin the hash join their sibling already
  pinned — one `pop_nh_intersection_density` resolve took 3584 s on the same
  city.
- Methodology `v1` keeps the published open-space access model. `v1` previously
  switched on an entrance-first model that defined a park's entrances as the
  points where routable edges cross its boundary. Measured across the nine-city
  sweep corpus, that moved `pop_pct_access_500m_public_open_space_large_score`
  DOWN in eight of nine cities (median −12.4 %, Monaco −51.1 %) — from the
  median of the published 25-city reference distribution to its bottom
  quartile. The cause is the strictness of the test rather than the idea: a road
  CENTRELINE never coincides with a park boundary, so the published method's
  30 m tolerance is an allowance for that offset, and a strict geometric
  intersection partly measures how the boundary was digitised instead. The
  entrance model is retained, off by default in every version, and still
  covered by tests. Reasoning and the evidence tables:
  [`docs/architecture/METHODOLOGY_DECISIONS.md`](docs/architecture/METHODOLOGY_DECISIONS.md).
  The open-space boundary sampling interval (20 m) and street gate (30 m) are
  now tunable `MethodologyPolicy` fields rather than kernel constants.

- The methodology comparison report picks its statistic from the indicator's
  declared scale. A percentage needs a real zero, and the index scores
  (`pop_walkability`, `pop_daily_living`) are sums of z-scores — centred near
  zero and freely negative — so a percentage on one measures proximity to the
  origin rather than size of change. Valletta's walkability moved 0.026 index
  units and was being reported as +40 %, topping the largest-movers table above
  real changes twenty times its size. Ratio-scale and index indicators are now
  ranked in separate tables, in their own units.

- Light / dark / system appearance, default system, switchable from the account
  menu or Preferences → Appearance. The app previously hardcoded `<html class="dark">`;
  the shadcn light palette existed all along but nothing could reach it. The choice is
  device-level — kept in this browser, and deliberately not wiped on sign-out, since it
  is the machine's appearance and not the user's data. A pre-paint script resolves it
  before the first frame so a light-mode user never sees the dark shell flash; it is an
  external file because the CSP blocks inline scripts. Surfaces that can't read the CSS
  tokens follow along explicitly: the basemap now defaults to `positron` in light mode
  and `dark` in dark (a style you pick yourself still wins and survives a theme change),
  the map's hover accents, choropleth seams and point halos invert per theme, and the
  YAML editor, toasts and guided tour follow. The distribution chart's hover outline,
  preview band and value chip were near-black on a dark card — legible only by accident —
  and are now theme tokens. The `/preferences` link moved out of the project-scoped part
  of the top bar: appearance is an app setting and must be reachable with no project open.
- Metro-scale performance, phase P3: the sample-point loader's street walk is
  vectorized and reads the network GeoParquet directly — the osmnx graph is no
  longer rebuilt inside the loader. The physical output (point set, geometry,
  containment, populations, endpoint measures) is exact-parity with the previous
  walk; the `point_index`-derived `source_record_ref` ids follow the new
  deterministic order, so the first apply after this build re-keys each
  project's sample points once (the orphan sweep retires the prior generation
  automatically; `impl_version="2"` prevents stale no-op manifest reuse).
  `GHSCI_LEGACY_EMIT=1` restores the previous walk at runtime.
- Closed beta split into two rounds. Round 1 (running) is unscripted: no task list,
  no questionnaire, free-text reports by email or GitHub issue, triage and the weekly
  digest unchanged. The instrumented evaluation — GQM table, SEQ, SUS, CIT, think-aloud
  — is preserved in `FEEDBACK.md` as round 2 and explicitly not running, because fixed
  instruments are only worth their norms if the wording stays frozen across the builds
  being compared, and round 1 is expected to change the workflows they would measure.
  `TESTING.md` rewritten for round 1; the invitation no longer links a document inside
  the private repository, no longer describes a landing screen that only the first
  tester on a shared instance sees, and states the deadline, the do-not-forward rule
  and how reports are attributed. The `TESTING.md` task number is dropped from the
  issue form and the mail template.
- Documentation pass: `INSTALL.md` covering both install routes, a rewritten
  `README.md`, and a `Dockerfile` / `compose.yaml` optional container build
  (source install remains the supported path). `CONFIGURATION_REFERENCE.md`
  corrected against the code — it documented a `["*"]` CORS default that is now
  empty, omitted five settings sections, and listed env vars that either crash
  startup (`GHSCI_CACHE__IDEMPOTENCY_TTL_S`) or are silently ignored
  (`GHSCI_LOG__LEVEL`; the section is `logging`). Catalog size corrected to 55
  slugs across the living docs, and §6 rewritten — it claimed no indicator used
  `parameters_model` when 31 do.
- `12_ORCHESTRATION.md` reconciled with ADR 0003: it now says which of its
  sections still stand, documents the workflow layer above it, and drops the
  removed `/api/v1/runs/*` surface and the SSE stream that was never shipped.
  `17_API_DESIGN.md` likewise — its endpoint catalog now marks each row live or
  planned, and its Health section said `/health` and `/ready` were unrouted when
  both are live and load-bearing for the deploy watchdog.
- `tests/unit/test_docs_parity.py` fails the build on all three classes of
  drift: indicator counts, env-var names, and documented endpoints missing from
  `openapi.json`.
- Dropped two declared-but-unimported dependencies the documentation pass
  surfaced: **`sse-starlette`** (the SSE endpoint it was for no longer exists)
  and **`matplotlib`** (declared for M12 report figures; there is no reports
  package). Both lockfiles re-exported; the second also removes contourpy,
  cycler, fontTools, kiwisolver and pillow.
- Container image 1.7 GB → **1.4 GB** on disk (371 → 311 MB pulled): venv
  1032 → 832 MB by dropping matplotlib, the libraries' vendored test suites
  (pandas 31 MB, scipy 29 MB), and pip/setuptools. `.pyc` bytecode is kept
  deliberately — each analysis runs in a fresh subprocess, so stripping it would
  recompile the geospatial stack per run rather than once.
- Container verified by a **full Las Palmas analysis end to end** — 8/8 data
  preparation tasks, 55/55 indicators, 33,598 sample points and 4,080 grid cells,
  entirely offline (all example inputs ship inside the wheel). Region population
  351,814 over 62.99 km² = 5,585 people/km², matching the computed
  `pop_per_sqkm`; map tiles serve through the dynamic-MVT fallback as documented
  for a tippecanoe-less install.
- The parity test now checks the HTTP **method**, not just the path. That caught
  `GET …/indicator-results` (the path is `DELETE`-only), a `POST /projects/{id}`
  that does not exist (a project is created by `PUT …/draft`), and five stale
  endpoints in `17_API_DESIGN.md` — including the SSE conventions section, whose
  two worked examples were never routed.
- **Fixed: the image was missing `libexpat1`**, so `import rasterio` failed and
  any analysis in a container would have died — while `/health`, `/ready` and the
  UI all came up green, because nothing at startup imports rasterio. The image
  build is now verified by importing the whole geospatial stack and running real
  GDAL, exactextract, DuckDB-spatial, pyproj and rustworkx operations, not by
  probing HTTP endpoints alone.
- Closed-beta groundwork: `TESTING.md` test plan, `FEEDBACK.md` measurement plan,
  in-app **Help → Report a problem** and **Report this failure** opening a prefilled
  GitHub issue, and `make beta-report` for weekly Layer 0 metrics.
- Removed the developer-only `/parity-check` legacy comparison route and its document.
