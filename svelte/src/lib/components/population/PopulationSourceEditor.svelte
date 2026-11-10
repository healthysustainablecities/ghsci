<script lang="ts">
	import { Label } from '#lib/components/ui/label/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { FileUploadField } from '#lib/components/ui/file-dropzone/index.js';
	import AdvancedSection from '#lib/components/settings/AdvancedSection.svelte';
	import ThresholdControl from '#lib/components/settings/ThresholdControl.svelte';
	import { projectStore, disabledThreshold, canonicalGrid } from '#lib/stores/project.svelte.js';
	import { sourceMode } from '#lib/components/config/sourceMode.svelte.js';
	import { populationIsUpload } from '#lib/stores/project/population.js';
	import * as m from '#lib/paraglide/messages.js';

	// Ids that tie each switch to the visible text naming it.
	const uid = $props.id();

	// Population editor. Three SOURCE modes (mirrors the OSM editor's
	// download/upload selector):
	//  - upload   → an uploaded GeoTIFF (preset ghs_pop_2023a carries provenance)
	//  - worldpop → auto-fetch the WorldPop per-country 100 m raster for the AOI
	//  - ghsl     → auto-fetch GHSL GHS-POP 100 m World Mollweide tiles for the AOI
	// The dataset SOURCE lives in sources.population (loader/preset/params); the
	// VALUE knobs (round_value + map display threshold) are the typed
	// project_config.population section, so a source-mode switch never touches
	// them. The analysis lattice itself is the Aggregation settings page
	// (project_config.aggregation) — this page only reads its method to gate the
	// value knobs that depend on it.

	const LOADER = 'raster_grid_loader';
	type Mode = 'upload' | 'worldpop' | 'ghsl';
	type Variant = 'constrained' | 'unconstrained';

	const params = $derived(projectStore.config.sources.population.params);
	const fetchSpec = $derived(params.fetch as { provider?: string; variant?: Variant } | undefined);
	const variant = $derived<Variant>(fetchSpec?.variant ?? 'constrained');
	// Persisted provenance → re-show which file backs an uploaded source.
	const uploadedName = $derived((params.original_filename as string | undefined) ?? null);
	const uploadedSize = $derived((params.size_bytes as number | undefined) ?? null);

	// The typed value-knob section. Seed to backend defaults so the bound
	// controls have a real object/value (ThresholdControl mutates threshold in
	// place) — seeding equals the backend default.
	$effect(() => {
		const cfg = projectStore.config;
		if (!cfg.population) cfg.population = {};
		if (!cfg.population.threshold) cfg.population.threshold = disabledThreshold();
	});
	const pop = $derived(projectStore.config.population);
	// The lattice choice gates which value knobs apply; unset = the backend
	// default (the canonical grid). The AggregationEditor owns the forcing rules
	// (rounding off outside raster_pixels, threshold disabled under canonical).
	const aggMethod = $derived((projectStore.config.aggregation ?? canonicalGrid()).method);

	// The user's chosen source, reconciled from the draft only on a definite signal (a configured
	// fetch.provider ⇒ that dataset; a stored file ⇒ upload); a pending state never overrides the
	// choice. See `sourceMode` for the shared subtlety.
	const mode = sourceMode<Mode>('upload', () => {
		const p = projectStore.config.sources.population.params;
		// An explicit file wins over a fetch, as in the backend: check it before the providers.
		if (populationIsUpload(projectStore.config.sources.population)) return 'upload';
		const provider = (p.fetch as { provider?: string } | undefined)?.provider;
		if (provider === 'worldpop') return 'worldpop';
		if (provider === 'ghsl') return 'ghsl';
		return undefined;
	});

	function setPopulation(preset: string, p: Record<string, unknown>): void {
		// SOURCE selection only — processing knobs live in project_config.population
		// (a separate typed section), so source-mode switches never touch them.
		projectStore.config.sources.population = { loader: LOADER, preset, params: p };
	}

	function setMode(next: Mode): void {
		if (next === mode.current) return;
		mode.current = next;
		if (next === 'upload') setPopulation('ghs_pop_2023a', {});
		else if (next === 'worldpop')
			setPopulation('worldpop_r2025a', {
				fetch: { provider: 'worldpop', variant: 'constrained' }
			});
		else if (next === 'ghsl') setPopulation('ghsl_ghs_pop_r2023a', { fetch: { provider: 'ghsl' } });
	}

	function setVariant(next: Variant): void {
		setPopulation('worldpop_r2025a', { fetch: { provider: 'worldpop', variant: next } });
	}

	function onUploaded(result: { path: string; filename: string; sizeBytes: number }): void {
		setPopulation('ghs_pop_2023a', {
			source_path: result.path,
			original_filename: result.filename,
			size_bytes: result.sizeBytes
		});
	}

	const MODES = [
		{ value: 'upload', label: m.population_mode_upload() },
		{ value: 'worldpop', label: m.population_mode_worldpop() },
		{ value: 'ghsl', label: m.population_mode_ghsl() }
	] as const satisfies readonly { value: Mode; label: string }[];

	const VARIANTS = [
		{ value: 'constrained', label: m.population_variant_constrained() },
		{ value: 'unconstrained', label: m.population_variant_unconstrained() }
	] as const satisfies readonly { value: Variant; label: string }[];
</script>

<div class="space-y-6">
	<SelectField label={m.settings_source()} value={mode.current} options={MODES} onvalue={setMode} />

	{#if mode.current === 'worldpop'}
		<SelectField
			label={m.population_variant()}
			value={variant}
			options={VARIANTS}
			onvalue={setVariant}
		>
			{#snippet description()}
				{m.population_variant_hint()}
			{/snippet}
		</SelectField>
	{:else if mode.current === 'ghsl'}
		<p class="text-muted-foreground text-xs">
			{m.population_ghsl_hint()}
		</p>
	{:else if mode.current === 'upload'}
		<div class="space-y-1.5">
			<Label>{m.population_raster()}</Label>
			<FileUploadField
				kind="population_raster"
				initialFilename={uploadedName}
				initialSize={uploadedSize}
				onuploaded={onUploaded}
			/>
			<p class="text-muted-foreground text-xs">
				{m.population_raster_hint()}
			</p>
		</div>
	{/if}

	<!-- Under the canonical lattice the AggregationEditor forces the threshold off
	     (and rounding off outside raster_pixels), so there is nothing advanced to
	     show — no disclosure at all. -->
	{#if pop?.threshold && aggMethod !== 'canonical'}
		<AdvancedSection>
			<div class="space-y-4">
				<div>
					<h3 class="text-sm font-semibold tracking-wide">{m.population_display()}</h3>
					<p class="text-muted-foreground text-xs">{m.population_display_hint()}</p>
				</div>
				<ThresholdControl
					bind:threshold={pop.threshold}
					label={m.population_threshold()}
					unit={m.settings_unit_people()}
					description={m.population_threshold_hint()}
				/>
				{#if aggMethod === 'raster_pixels'}
					<div class="flex items-center justify-between gap-3">
						<div>
							<span id="{uid}-round" class="text-sm font-medium">{m.population_round()}</span>
							<p class="text-muted-foreground text-xs">{m.population_round_hint()}</p>
						</div>
						<Switch
							aria-labelledby="{uid}-round"
							checked={pop.round_value ?? false}
							onCheckedChange={(v) => (pop.round_value = v)}
						/>
					</div>
				{/if}
			</div>
		</AdvancedSection>
	{/if}
</div>
