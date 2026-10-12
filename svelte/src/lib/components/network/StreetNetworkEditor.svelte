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
		{ value: 'ghsci_pedestrian', label: 'GHSCI pedestrian (default)' },
		{ value: 'walking', label: 'Walking' },
		{ value: 'cycling', label: 'Cycling' },
		{ value: 'driving', label: 'Driving' }
	] as const;

	const PEDESTRIAN_SAMPLE_MODELS = [
		{ value: 'network', label: 'Along the streets (GHSCI)' },
		{ value: 'grid', label: 'One per grid cell' }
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
				Which streets the network includes. Changing it rebuilds the network and every result.
			{/snippet}
		</SelectField>

		<SelectField
			label="Walkability sample points"
			labelClass="text-sm font-semibold tracking-wide"
			bind:value={sn.pedestrian_sample_model}
			options={PEDESTRIAN_SAMPLE_MODELS}
		>
			{#snippet description()}
				Where walkability is measured. Access indicators are unaffected.
			{/snippet}
		</SelectField>
	</div>

	<!-- Specialised pedestrian sampling support. -->
	{#if sp}
		<AdvancedSection>
			<div class="space-y-4">
				<div>
					<h3 class="text-sm font-semibold tracking-wide">Sample points</h3>
					<p class="text-xs text-muted-foreground">Used only by walkability indicators.</p>
				</div>

				{#if sn.pedestrian_sample_model === 'network'}
					<div class="space-y-2">
						<Label for="sn-interval" class="text-sm font-semibold tracking-wide"
							>Point spacing (m)</Label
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
							Distance between points along each street. Default 30&nbsp;m.
						</p>
					</div>

					<div class="flex items-center justify-between gap-3">
						<div>
							<span id="{uid}-clip" class="text-sm font-medium">Keep points inside grid cells</span>
							<p class="text-xs text-muted-foreground">
								Drops points outside every population grid cell.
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
						label="Minimum population per cell"
						unit="people"
						description="Skips points in cells with fewer people than this. Turn on to reproduce GHSCI v0."
						missingLabel="Points outside the grid"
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
					Merges street segments between intersections. On by default.
				</span>
			</span>
		</label>

		<label class="flex items-center gap-3 text-sm">
			<Checkbox bind:checked={sn.retain_all} />
			<span>
				<span class="font-semibold">Retain all components</span>
				<span class="block text-xs text-muted-foreground">
					Keeps disconnected streets. Off keeps only the largest connected network.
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
				Drops disconnected pieces smaller than this. Empty keeps all.
			</p>
		</div>
	</div>

	<!-- Advanced intersection-counting analysis knobs. -->
	<AdvancedSection>
		<div class="space-y-6">
			<div class="space-y-4">
				<div>
					<h3 class="text-sm font-semibold tracking-wide">Intersection counting</h3>
					<p class="text-xs text-muted-foreground">How intersections are counted for density.</p>
				</div>

				<div class="flex items-center justify-between gap-3">
					<div>
						<span id="{uid}-consolidate" class="text-sm font-medium">Consolidate intersections</span
						>
						<p class="text-xs text-muted-foreground">
							Counts nearby junctions as one intersection.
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
							Junctions closer than this count as one. Default {DEFAULT_INTERSECTION_TOLERANCE_M}&nbsp;m.
						</p>
					</div>
				{/if}
			</div>
		</div>
	</AdvancedSection>

	<p class="text-xs text-muted-foreground">
		Measured in the map projection set in
		<a class="underline underline-offset-2" href={settingsHref(projectStore.id, 'region')}>Region</a
		>.
	</p>
</div>
