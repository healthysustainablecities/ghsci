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
	import { around } from '#lib/i18n/around.js';
	import * as m from '#lib/paraglide/messages.js';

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
		{ value: 'ghsci_pedestrian', label: m.network_profile_pedestrian() },
		{ value: 'walking', label: m.network_profile_walking() },
		{ value: 'cycling', label: m.network_profile_cycling() },
		{ value: 'driving', label: m.network_profile_driving() }
	] as const;

	const PEDESTRIAN_SAMPLE_MODELS = [
		{ value: 'network', label: m.network_sample_network() },
		{ value: 'grid', label: m.network_sample_grid() }
	] as const;

	const [projectBefore, projectAfter] = around((region) => m.network_projection_note({ region }));
</script>

<div class="space-y-6 max-w-xl">
	<!-- Travel-mode profile -->
	<div class="bg-card text-card-foreground rounded-xl border shadow-sm p-6 space-y-6">
		<SelectField
			label={m.network_travel_mode()}
			labelClass="text-sm font-semibold tracking-wide"
			bind:value={sn.profile}
			options={PROFILES}
		>
			{#snippet description()}
				{m.network_travel_mode_hint()}
			{/snippet}
		</SelectField>

		<SelectField
			label={m.network_sample_model()}
			labelClass="text-sm font-semibold tracking-wide"
			bind:value={sn.pedestrian_sample_model}
			options={PEDESTRIAN_SAMPLE_MODELS}
		>
			{#snippet description()}
				{m.network_sample_model_hint()}
			{/snippet}
		</SelectField>
	</div>

	<!-- Specialised pedestrian sampling support. -->
	{#if sp}
		<AdvancedSection>
			<div class="space-y-4">
				<div>
					<h2 class="text-sm font-semibold tracking-wide">{m.network_sample_points()}</h2>
					<p class="text-xs text-muted-foreground">{m.network_sample_points_hint()}</p>
				</div>

				{#if sn.pedestrian_sample_model === 'network'}
					<div class="space-y-2">
						<Label for="sn-interval" class="text-sm font-semibold tracking-wide">
							{m.network_spacing()}
						</Label>
						<Input
							id="sn-interval"
							type="number"
							min="1"
							step="any"
							class={inputClass}
							value={sp.interval_m ?? ''}
							oninput={(e) => {
								const n = numberOrNull((e.target as HTMLInputElement).value);
								if (n !== null && Number.isFinite(n) && n > 0) sp.interval_m = n;
							}}
							onblur={(e) => (e.currentTarget.value = String(sp.interval_m ?? ''))}
						/>
						<p class="text-xs text-muted-foreground">
							{m.network_spacing_hint()}
						</p>
					</div>

					<div class="flex items-center justify-between gap-3">
						<div>
							<span id="{uid}-clip" class="text-sm font-medium">{m.network_clip()}</span>
							<p class="text-xs text-muted-foreground">
								{m.network_clip_hint()}
							</p>
						</div>
						<Switch
							aria-labelledby="{uid}-clip"
							checked={sp.clip_to_grid_cells ?? false}
							onCheckedChange={(v) => (sp.clip_to_grid_cells = v)}
						/>
					</div>

					<div class="flex items-center justify-between gap-3">
						<div>
							<span id="{uid}-open-space" class="text-sm font-medium">
								{m.network_exclude_open_space()}
							</span>
							<p class="text-xs text-muted-foreground">
								{m.network_exclude_open_space_hint()}
							</p>
						</div>
						<Switch
							aria-labelledby="{uid}-open-space"
							checked={sp.exclude_open_space ?? false}
							onCheckedChange={(v) => (sp.exclude_open_space = v)}
						/>
					</div>
				{/if}

				{#if sp.origin_pop_threshold}
					<ThresholdControl
						bind:threshold={sp.origin_pop_threshold}
						label={m.network_min_population()}
						unit={m.settings_unit_people()}
						description={m.network_min_population_hint()}
						missingLabel={m.network_outside_grid()}
					/>
				{/if}
			</div>
		</AdvancedSection>
	{/if}

	<!-- Topology tuning -->
	<div class="bg-card text-card-foreground rounded-xl border shadow-sm p-6 space-y-6">
		<h2 class="text-md font-bold tracking-tight border-b pb-2">{m.network_topology()}</h2>

		<label class="flex items-center gap-3 text-sm">
			<Checkbox bind:checked={sn.simplify} />
			<span>
				<span class="font-semibold">{m.network_simplify()}</span>
				<span class="block text-xs text-muted-foreground">
					{m.network_simplify_hint()}
				</span>
			</span>
		</label>

		<label class="flex items-center gap-3 text-sm">
			<Checkbox bind:checked={sn.retain_all} />
			<span>
				<span class="font-semibold">{m.network_retain_all()}</span>
				<span class="block text-xs text-muted-foreground">
					{m.network_retain_all_hint()}
				</span>
			</span>
		</label>

		<div class="space-y-2">
			<Label for="sn-threshold" class="text-sm font-semibold tracking-wide">
				{m.network_connection_threshold()}
			</Label>
			<Input
				id="sn-threshold"
				type="number"
				min="1"
				step="1"
				class={inputClass}
				value={sn.connection_threshold ?? ''}
				oninput={(e) => {
					// Empty, or a whole number from 1 up: all the server's model takes.
					const n = numberOrNull(e.currentTarget.value);
					if (n === null || (Number.isInteger(n) && n > 0)) sn.connection_threshold = n;
				}}
				onblur={(e) => (e.currentTarget.value = String(sn.connection_threshold ?? ''))}
			/>
			<p class="text-xs text-muted-foreground">
				{m.network_connection_threshold_hint()}
			</p>
		</div>
	</div>

	<!-- Advanced intersection-counting analysis knobs. -->
	<AdvancedSection>
		<div class="space-y-6">
			<div class="space-y-4">
				<div>
					<h2 class="text-sm font-semibold tracking-wide">{m.network_intersections()}</h2>
					<p class="text-xs text-muted-foreground">{m.network_intersections_hint()}</p>
				</div>

				<div class="flex items-center justify-between gap-3">
					<div>
						<span id="{uid}-consolidate" class="text-sm font-medium">
							{m.network_consolidate()}
						</span>
						<p class="text-xs text-muted-foreground">
							{m.network_consolidate_hint()}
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
						<Label for="sn-int-tolerance" class="text-sm font-semibold tracking-wide">
							{m.network_tolerance()}
						</Label>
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
							{m.network_tolerance_hint({ tolerance: String(DEFAULT_INTERSECTION_TOLERANCE_M) })}
						</p>
					</div>
				{/if}
			</div>
		</div>
	</AdvancedSection>

	<p class="text-xs text-muted-foreground">
		{projectBefore}<a
			class="underline underline-offset-2"
			href={settingsHref(projectStore.id, 'region')}
		>
			{m.settings_section_region()}
		</a>{projectAfter}
	</p>
</div>
