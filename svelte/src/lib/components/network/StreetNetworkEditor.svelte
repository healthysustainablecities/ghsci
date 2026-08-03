<script lang="ts">
	import {
		projectStore,
		defaultStreetNetwork,
		defaultOriginThreshold,
		DEFAULT_INTERSECTION_TOLERANCE_M,
		DEFAULT_OVERPASS_MAX_AGE_DAYS
	} from '$lib/stores/project.svelte';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Switch } from '$lib/components/ui/switch';
	import ThresholdControl from '$lib/components/settings/ThresholdControl.svelte';
	import AdvancedSection from '$lib/components/settings/AdvancedSection.svelte';
	import { numberOrNull } from '$lib/utils';
	import type { StreetNetwork } from '$lib/stores/project.svelte';

	// Seed the section for legacy drafts created before it existed, so the editor
	// always has a concrete object to bind to (single source of truth for the
	// defaults — no inline duplicate of defaultStreetNetwork()).
	if (!projectStore.config.street_network) {
		projectStore.config.street_network = defaultStreetNetwork();
	}
	const sn = $derived(projectStore.config.street_network as StreetNetwork);

	// Sample-point knobs live on `sample_points`; seed the origin threshold so the
	// advanced control has a concrete object to bind to (default on @ 1 person).
	// In an $effect (not top-level) so it re-runs after async hydration replaces
	// `config` for a legacy draft — otherwise the seed lands on the cached object
	// and is discarded when the fetch resolves.
	$effect(() => {
		const cfg = projectStore.config;
		if (!cfg.sample_points) {
			cfg.sample_points = { interval_m: 30.0, clip_to_grid_cells: false, dedup_coincident: false };
		}
		if (!cfg.sample_points.origin_pop_threshold) {
			cfg.sample_points.origin_pop_threshold = defaultOriginThreshold();
		}
		// Drafts saved before these fields existed: seed the backend defaults so
		// the toggles bind to concrete values (undefined would render as
		// enabled-with-empty-input).
		if (cfg.street_network && cfg.street_network.intersection_count_tolerance_m === undefined) {
			cfg.street_network.intersection_count_tolerance_m = DEFAULT_INTERSECTION_TOLERANCE_M;
		}
		if (cfg.street_network && cfg.street_network.overpass_max_age_days === undefined) {
			cfg.street_network.overpass_max_age_days = DEFAULT_OVERPASS_MAX_AGE_DAYS;
		}
	});
	const sp = $derived(projectStore.config.sample_points);

	const inputClass = 'transition-all duration-200 focus-visible:ring-2 focus-visible:ring-primary';
</script>

<div class="space-y-6 max-w-xl">
	<!-- Travel-mode profile -->
	<div class="bg-card text-card-foreground rounded-xl border shadow-sm p-6 space-y-6">
		<div class="space-y-2">
			<Label for="sn-profile" class="text-sm font-semibold tracking-wide">Travel mode</Label>
			<Select id="sn-profile" bind:value={sn.profile}>
				<option value="ghsci_pedestrian">GHSCI pedestrian (default — published methodology)</option>
				<option value="walking">Walking (OSMnx built-in)</option>
				<option value="cycling">Cycling (OSMnx built-in)</option>
				<option value="driving">Driving (OSMnx built-in)</option>
			</Select>
			<p class="text-xs text-muted-foreground">
				The travel mode the routable network is built for — it selects which OpenStreetMap ways are
				traversable. <strong>GHSCI pedestrian</strong> replicates the published GHSCI street-network definition
				(Boeing &amp; Higgs 2022 custom OSM filter); the other modes use OSMnx's built-in filters. One
				mode per apply; results are tagged with the mode, so applying the same project under two modes
				produces side-by-side, comparable results.
			</p>
		</div>

		<div class="space-y-2">
			<Label for="sn-origin" class="text-sm font-semibold tracking-wide">Origin model</Label>
			<Select id="sn-origin" bind:value={sn.origin_model}>
				<option value="street_sample_points">Street sample points (GHSCI)</option>
				<option value="grid">Grid centroids (industry standard)</option>
			</Select>
			<p class="text-xs text-muted-foreground">
				Where accessibility is measured from. <strong>Street sample points</strong> places origins
				along the network every 30&nbsp;m (Liu et al. 2022). <strong>Grid centroids</strong> places one
				origin at each population grid-cell centre (r5py / Conveyal style). Both feed the same indicators
				— only the origin placement differs.
			</p>
		</div>

		<div class="space-y-2">
			<Label for="sn-reader" class="text-sm font-semibold tracking-wide">Reader</Label>
			<Select id="sn-reader" bind:value={sn.reader}>
				<option value="overpass">Overpass / OSMnx (default; needs internet)</option>
				<option value="pyrosm">pyrosm (offline PBF; not OSMnx-exact)</option>
			</Select>
			<p class="text-xs text-muted-foreground">
				<code>overpass</code> queries OSM through OSMnx directly. <code>pyrosm</code> reads the downloaded
				OSM extract offline, but it can produce a different graph for the same area.
			</p>
		</div>
	</div>

	<!-- Origins: how/where accessibility sample points are placed -->
	{#if sp}
		<AdvancedSection>
			<div class="space-y-4">
				<div>
					<h3 class="text-sm font-semibold tracking-wide">Origins</h3>
					<p class="text-xs text-muted-foreground">Where accessibility is sampled from.</p>
				</div>

				<!-- interval_m + clip apply only to street-sampled origins; the backend
				     ignores them under origin_model='grid' (grid-cell centroids). -->
				{#if sn.origin_model === 'street_sample_points'}
					<div class="space-y-2">
						<Label for="sn-interval" class="text-sm font-semibold tracking-wide"
							>Origin spacing (m)</Label
						>
						<Input
							id="sn-interval"
							type="number"
							min="1"
							step="any"
							class={inputClass}
							value={sp.interval_m ?? ''}
							oninput={(e) => {
								const n = numberOrNull((e.target as HTMLInputElement).value);
								if (n !== null && Number.isFinite(n)) sp.interval_m = n;
							}}
						/>
						<p class="text-xs text-muted-foreground">
							Distance between origins placed along the network (street sample points). Default
							30&nbsp;m.
						</p>
					</div>

					<div class="flex items-center justify-between gap-3">
						<div>
							<span class="text-sm font-medium">Clip origins to grid cells</span>
							<p class="text-xs text-muted-foreground">
								Drop origins that fall outside every population grid cell — pair with a buffered
								region to keep origins inside the analysis area.
							</p>
						</div>
						<Switch
							checked={sp.clip_to_grid_cells ?? false}
							onCheckedChange={(v) => (sp.clip_to_grid_cells = v)}
						/>
					</div>
				{/if}

				{#if sp.origin_pop_threshold}
					<ThresholdControl
						bind:threshold={sp.origin_pop_threshold}
						label="Minimum population per origin cell"
						unit="people"
						description="Skip accessibility origins in grid cells with fewer than this many people — don't measure walkability where it's uncertain anyone lives. On at 1 by default."
						missingLabel="Origins with no population data (outside the grid)"
					/>
				{/if}
			</div>
		</AdvancedSection>
	{/if}

	<!-- Topology tuning -->
	<div class="bg-card text-card-foreground rounded-xl border shadow-sm p-6 space-y-6">
		<h3 class="text-md font-bold tracking-tight border-b pb-2">Topology</h3>

		<label class="flex items-center gap-3 text-sm">
			<input type="checkbox" class="h-4 w-4 rounded border-input" bind:checked={sn.simplify} />
			<span>
				<span class="font-semibold">Simplify graph</span>
				<span class="block text-xs text-muted-foreground">
					Collapse degree-2 chain nodes into edge geometry (osmnx <code>simplify_graph</code>) — the
					standard routable graph. On by default; turn off only for raw shape-vertex topology.
				</span>
			</span>
		</label>

		<label class="flex items-center gap-3 text-sm">
			<input type="checkbox" class="h-4 w-4 rounded border-input" bind:checked={sn.retain_all} />
			<span>
				<span class="font-semibold">Retain all components</span>
				<span class="block text-xs text-muted-foreground">
					Keep every island. Off (default) keeps only the largest connected component.
				</span>
			</span>
		</label>

		<div class="space-y-2">
			<Label for="sn-threshold" class="text-sm font-semibold tracking-wide"
				>Connection threshold (nodes)</Label
			>
			<Input
				id="sn-threshold"
				type="number"
				min="1"
				step="1"
				class={inputClass}
				value={sn.connection_threshold ?? ''}
				oninput={(e) =>
					(sn.connection_threshold = numberOrNull((e.target as HTMLInputElement).value))}
			/>
			<p class="text-xs text-muted-foreground">
				Drop connected components smaller than this. Leave blank to keep all.
			</p>
		</div>
	</div>

	<!-- Advanced analysis knobs: OSM freshness (governs when the cached
	     Overpass graph is re-fetched) + intersection counting (feeds the
	     density/covariate indicators; never modifies the routing graph). -->
	<AdvancedSection>
		<div class="space-y-6">
			<div class="space-y-4">
				<div>
					<h3 class="text-sm font-semibold tracking-wide">OSM data freshness</h3>
					<p class="text-xs text-muted-foreground">
						When the downloaded OpenStreetMap network is considered stale.
					</p>
				</div>

				<div class="flex items-center justify-between gap-3">
					<div>
						<span class="text-sm font-medium">Auto-refresh stale OSM data</span>
						<p class="text-xs text-muted-foreground">
							Re-query Overpass when the cached network is older than the window below. Off: the
							first build is reused until you run data preparation again from Analysis. Setting an
							explicit
							<code>overpass_date</code> in YAML pins a historical snapshot and disables this.
						</p>
					</div>
					<Switch
						checked={sn.overpass_max_age_days !== null}
						onCheckedChange={(v) =>
							(sn.overpass_max_age_days = v ? DEFAULT_OVERPASS_MAX_AGE_DAYS : null)}
					/>
				</div>

				{#if sn.overpass_max_age_days !== null}
					<div class="space-y-2">
						<Label for="sn-osm-max-age" class="text-sm font-semibold tracking-wide"
							>Maximum age (days)</Label
						>
						<Input
							id="sn-osm-max-age"
							type="number"
							min="1"
							step="1"
							class={inputClass}
							value={sn.overpass_max_age_days ?? ''}
							oninput={(e) => {
								const n = numberOrNull((e.target as HTMLInputElement).value);
								if (n !== null && Number.isInteger(n) && n > 0) sn.overpass_max_age_days = n;
							}}
						/>
						<p class="text-xs text-muted-foreground">
							OSM changes slowly; {DEFAULT_OVERPASS_MAX_AGE_DAYS} days balances freshness against re-download
							cost and Overpass API load.
						</p>
					</div>
				{/if}
			</div>

			<div class="space-y-4">
				<div>
					<h3 class="text-sm font-semibold tracking-wide">Intersection counting</h3>
					<p class="text-xs text-muted-foreground">
						How street intersections are counted for density indicators.
					</p>
				</div>

				<div class="flex items-center justify-between gap-3">
					<div>
						<span class="text-sm font-medium">Consolidate intersections</span>
						<p class="text-xs text-muted-foreground">
							Merge intersection nodes within the tolerance into one intersection before counting
							(published GHSCI methodology). Off: every node where three or more streets meet
							counts.
						</p>
					</div>
					<Switch
						checked={sn.intersection_count_tolerance_m !== null}
						onCheckedChange={(v) =>
							(sn.intersection_count_tolerance_m = v ? DEFAULT_INTERSECTION_TOLERANCE_M : null)}
					/>
				</div>

				{#if sn.intersection_count_tolerance_m !== null}
					<div class="space-y-2">
						<Label for="sn-int-tolerance" class="text-sm font-semibold tracking-wide"
							>Consolidation tolerance (m)</Label
						>
						<Input
							id="sn-int-tolerance"
							type="number"
							min="1"
							step="any"
							class={inputClass}
							value={sn.intersection_count_tolerance_m ?? ''}
							oninput={(e) => {
								const n = numberOrNull((e.target as HTMLInputElement).value);
								if (n !== null && Number.isFinite(n) && n > 0)
									sn.intersection_count_tolerance_m = n;
							}}
						/>
						<p class="text-xs text-muted-foreground">
							Nodes closer than this are one intersection. Published methodology:
							{DEFAULT_INTERSECTION_TOLERANCE_M}&nbsp;m.
						</p>
					</div>
				{/if}
			</div>
		</div>
	</AdvancedSection>

	<p class="text-xs text-muted-foreground">
		The metric CRS used to project the graph is auto-picked from the study area unless an explicit <strong
			>metric_crs</strong
		> override is set in YAML.
	</p>
</div>
