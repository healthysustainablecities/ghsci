<script lang="ts">
	import { Label } from '#lib/components/ui/label/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { FileUploadField } from '#lib/components/ui/file-dropzone/index.js';
	import AdvancedSection from '#lib/components/settings/AdvancedSection.svelte';
	import ThresholdControl from '#lib/components/settings/ThresholdControl.svelte';
	import { projectStore, disabledThreshold, legacyGrid } from '#lib/stores/project.svelte.js';
	import { sourceMode } from '#lib/components/config/sourceMode.svelte.js';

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
	// default (legacy GHSCI's grid). The AggregationEditor owns the forcing rules
	// (rounding off outside raster_pixels, threshold disabled under canonical).
	const aggMethod = $derived((projectStore.config.aggregation ?? legacyGrid()).method);

	// The user's chosen source, reconciled from the draft only on a definite signal (a configured
	// fetch.provider ⇒ that dataset; a stored file ⇒ upload); a pending state never overrides the
	// choice. See `sourceMode` for the shared subtlety.
	const mode = sourceMode<Mode>('upload', () => {
		const p = projectStore.config.sources.population.params;
		const provider = (p.fetch as { provider?: string } | undefined)?.provider;
		if (provider === 'worldpop') return 'worldpop';
		if (provider === 'ghsl') return 'ghsl';
		if (p.source_path) return 'upload';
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
		{ value: 'upload', label: 'Upload a GeoTIFF' },
		{ value: 'worldpop', label: 'WorldPop — download for the region (100 m)' },
		{ value: 'ghsl', label: 'GHSL GHS-POP — download for the region (100 m)' }
	] as const satisfies readonly { value: Mode; label: string }[];

	const VARIANTS = [
		{ value: 'constrained', label: 'Constrained (recommended)' },
		{ value: 'unconstrained', label: 'Unconstrained (2000–2020 release)' }
	] as const satisfies readonly { value: Variant; label: string }[];
</script>

<div class="space-y-6">
	<SelectField label="Source" value={mode.current} options={MODES} onvalue={setMode} />

	{#if mode.current === 'worldpop'}
		<SelectField label="WorldPop variant" value={variant} options={VARIANTS} onvalue={setVariant}>
			{#snippet description()}
				The per-country WorldPop 100 m raster is downloaded once and clipped to your region at
				apply; where the region reaches another country, that country's raster is added, so a border
				is not a wall of zeros. <strong>Constrained</strong> (R2025A, 2015–2030) places population
				only on detected built-up areas (better for urban density);
				<strong>unconstrained</strong> is WorldPop's separate 2000–2020 UN-adjusted release, which spreads
				it across all land and stops at 2020 (a later year uses 2020). The project country (General page)
				selects the main country; when it is not set, the resolved study area provides it.
			{/snippet}
		</SelectField>
	{:else if mode.current === 'ghsl'}
		<p class="text-muted-foreground text-xs">
			The GHSL GHS-POP 100 m tile(s) covering your region are downloaded on the product's native
			World Mollweide grid, which the Standard grid shares, and clipped at apply. The year is
			snapped to the nearest GHSL epoch (5-yearly, 1975–2030). Global coverage — no country needed.
		</p>
	{:else if mode.current === 'upload'}
		<div class="space-y-1.5">
			<Label>Population raster (GeoTIFF)</Label>
			<FileUploadField
				kind="population_raster"
				initialFilename={uploadedName}
				initialSize={uploadedSize}
				onuploaded={onUploaded}
			/>
			<p class="text-muted-foreground text-xs">
				Upload a GeoTIFF of population counts (e.g. a GHS-POP crop covering your region). The counts
				are allocated to the analysis grid chosen under Aggregation, exactly when the raster sits on
				that grid, and feed the density and population-access indicators. The Standard grid accepts
				GHS-POP R2023A in World Mollweide at 100 m; for any other raster, choose the Custom grid.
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
					<h3 class="text-sm font-semibold tracking-wide">Map display</h3>
					<p class="text-muted-foreground text-xs">Which cells the population maps show.</p>
				</div>
				<ThresholdControl
					bind:threshold={pop.threshold}
					label="Hide sparsely-populated cells"
					unit="people"
					description="Empty (0-population) cells are always hidden from the population maps. Set a value here to also hide cells with fewer than that many people. All data, indicator results, and the region/neighbourhood aggregates keep the full grid."
				/>
				{#if aggMethod === 'raster_pixels'}
					<div class="flex items-center justify-between gap-3">
						<div>
							<span id="{uid}-round" class="text-sm font-medium">Round to whole people</span>
							<p class="text-muted-foreground text-xs">
								Store whole-person counts instead of exact fractional values.
							</p>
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
