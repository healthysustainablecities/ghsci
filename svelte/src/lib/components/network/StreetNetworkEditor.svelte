<script lang="ts">
	import {
		projectStore,
		defaultStreetNetwork,
		disabledThreshold,
		DEFAULT_INTERSECTION_TOLERANCE_M
	} from '#lib/stores/project.svelte.js';
	import { defaultSamplePoints } from '#lib/stores/project/defaults.js';
	import { settingsHref } from '#lib/nav/paths.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import ThresholdControl from '#lib/components/settings/ThresholdControl.svelte';
	import AdvancedSection from '#lib/components/settings/AdvancedSection.svelte';
	import { numberOrNull } from '#lib/utils.js';
	import type { StreetNetwork } from '#lib/stores/project.svelte.js';

	// Ids that tie each switch to the visible text naming it.
	const uid = $props.id();

	// Seed the section for legacy drafts created before it existed, so the editor
	// always has a concrete object to bind to (single source of truth for the
	// defaults — no inline duplicate of defaultStreetNetwork()).
	if (!projectStore.config.street_network) {
		projectStore.config.street_network = defaultStreetNetwork();
	}
	const sn = $derived(projectStore.config.street_network as StreetNetwork);

	// Sample-point knobs live on `sample_points`; seed the origin threshold so the
	// advanced control has a concrete object to bind to (off by default).
	// In an $effect (not top-level) so it re-runs after async hydration replaces
	// `config` for a legacy draft — otherwise the seed lands on the cached object
	// and is discarded when the fetch resolves.
	$effect(() => {
		const cfg = projectStore.config;
		if (!cfg.sample_points) {
			cfg.sample_points = defaultSamplePoints();
		}
		if (!cfg.sample_points.origin_pop_threshold) {
			cfg.sample_points.origin_pop_threshold = disabledThreshold();
		}
		// Drafts saved before these fields existed: seed the backend defaults so
		// the toggles bind to concrete values (undefined would render as
		// enabled-with-empty-input).
		if (cfg.street_network && cfg.street_network.intersection_count_tolerance_m === undefined) {
			cfg.street_network.intersection_count_tolerance_m = DEFAULT_INTERSECTION_TOLERANCE_M;
		}
	});
	const sp = $derived(projectStore.config.sample_points);

	const inputClass = 'transition-all duration-200';

	const PROFILES = [
		{ value: 'ghsci_pedestrian', label: 'GHSCI pedestrian (default — published methodology)' },
		{ value: 'walking', label: 'Walking (OSMnx profile)' },
		{ value: 'cycling', label: 'Cycling (OSMnx profile)' },
		{ value: 'driving', label: 'Driving (OSMnx profile)' }
	] as const;

	const PEDESTRIAN_SAMPLE_MODELS = [
		{ value: 'network', label: 'Walkable-network samples (GHSCI)' },
		{ value: 'grid', label: 'Grid-cell samples' }
	] as const;
</script>

<div class="space-y-6 max-w-xl">
	<!-- Travel-mode profile -->
	<div class="bg-card text-card-foreground rounded-xl border shadow-sm p-6 space-y-6">
		<SelectField
			label="Travel mode"
			labelClass="text-sm font-semibold tracking-wide"
			bind:value={sn.profile}
			options={PROFILES}
		>
			{#snippet description()}
				The travel mode the routable network is built for — it selects which OpenStreetMap ways are
				traversable. <strong>GHSCI pedestrian</strong> replicates the published GHSCI street-network definition
				(Boeing &amp; Higgs 2022 custom OSM filter); the other modes use versioned OSMnx filter definitions.
				Changing the mode invalidates the prepared data and downstream results.
			{/snippet}
		</SelectField>

		<SelectField
			label="Pedestrian sample support"
			labelClass="text-sm font-semibold tracking-wide"
			bind:value={sn.pedestrian_sample_model}
			options={PEDESTRIAN_SAMPLE_MODELS}
		>
			{#snippet description()}
				Spatial support for the published pedestrian walkability metrics. Generic accessibility
				always uses every analysis-grid cell and is unaffected by this setting.
			{/snippet}
		</SelectField>
	</div>

	<!-- Specialised pedestrian sampling support. -->
	{#if sp}
		<AdvancedSection>
			<div class="space-y-4">
				<div>
					<h3 class="text-sm font-semibold tracking-wide">Pedestrian samples</h3>
					<p class="text-xs text-muted-foreground">Used by walkability metrics only.</p>
				</div>

				{#if sn.pedestrian_sample_model === 'network'}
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
							<span id="{uid}-clip" class="text-sm font-medium">Clip origins to grid cells</span>
							<p class="text-xs text-muted-foreground">
								Drop origins that fall outside every population grid cell — pair with a buffered
								region to keep origins inside the analysis area.
							</p>
						</div>
						<Switch
							aria-labelledby="{uid}-clip"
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
						description="Skip accessibility origins in grid cells with fewer than this many people. Off by default: accessibility is a property of a location, and population is applied afterwards as the weight. Turn it on to reproduce published GHSCI v0 numbers."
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
			<Checkbox bind:checked={sn.simplify} />
			<span>
				<span class="font-semibold">Simplify graph</span>
				<span class="block text-xs text-muted-foreground">
					Collapse degree-2 chain nodes into edge geometry (osmnx <code>simplify_graph</code>) — the
					standard routable graph. On by default; turn off only for raw shape-vertex topology.
				</span>
			</span>
		</label>

		<label class="flex items-center gap-3 text-sm">
			<Checkbox bind:checked={sn.retain_all} />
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

	<!-- Advanced intersection-counting analysis knobs. -->
	<AdvancedSection>
		<div class="space-y-6">
			<div class="space-y-4">
				<div>
					<h3 class="text-sm font-semibold tracking-wide">Intersection counting</h3>
					<p class="text-xs text-muted-foreground">
						How street intersections are counted for density indicators.
					</p>
				</div>

				<div class="flex items-center justify-between gap-3">
					<div>
						<span id="{uid}-consolidate" class="text-sm font-medium">Consolidate intersections</span
						>
						<p class="text-xs text-muted-foreground">
							Merge intersection nodes within the tolerance into one intersection before counting
							(published GHSCI methodology). Off: every node where three or more streets meet
							counts.
						</p>
					</div>
					<Switch
						aria-labelledby="{uid}-consolidate"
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
		The graph is projected into your study area's UTM zone, or into the map projection set under
		<a class="underline underline-offset-2" href={settingsHref(projectStore.id, 'region')}>Region</a
		>.
	</p>
</div>
