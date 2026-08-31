<script lang="ts">
	import { Label } from '$lib/components/ui/label';
	import { SelectField } from '$lib/components/ui/select';
	import { Input } from '$lib/components/ui/input';
	import { Switch } from '$lib/components/ui/switch';
	import { FileUploadField } from '$lib/components/ui/file-dropzone';
	import AdvancedSection from '$lib/components/settings/AdvancedSection.svelte';
	import ThresholdControl from '$lib/components/settings/ThresholdControl.svelte';
	import { numberOrNull } from '$lib/utils';
	import { projectStore, disabledThreshold } from '$lib/stores/project.svelte';
	import { sourceMode } from '$lib/components/config/sourceMode.svelte';

	// Population editor. Three SOURCE modes (mirrors the OSM editor's
	// download/upload selector):
	//  - upload   → an uploaded GeoTIFF (preset ghs_pop_2023a carries provenance)
	//  - worldpop → auto-fetch the WorldPop per-country 100 m raster for the AOI
	//  - ghsl     → auto-fetch GHSL GHS-POP 3 arc-second (~90 m) tiles for the AOI
	// The dataset SOURCE lives in sources.population (loader/preset/params). The
	// grid-PROCESSING knobs (method, cell size, round, per-cell threshold) are a
	// SEPARATE typed section — project_config.population — so a source-mode switch
	// never touches the tuning, and the resolver threads it like sample_points.

	const LOADER = 'raster_grid_loader';
	type Mode = 'upload' | 'worldpop' | 'ghsl';
	type Variant = 'constrained' | 'unconstrained';

	const params = $derived(projectStore.config.sources.population.params);
	const fetchSpec = $derived(params.fetch as { provider?: string; variant?: Variant } | undefined);
	const variant = $derived<Variant>(fetchSpec?.variant ?? 'constrained');
	// Persisted provenance → re-show which file backs an uploaded source.
	const uploadedName = $derived((params.original_filename as string | undefined) ?? null);
	const uploadedSize = $derived((params.size_bytes as number | undefined) ?? null);

	// The typed grid-processing section. Seed to backend defaults so the bound
	// controls have a real object/value (ThresholdControl mutates threshold in
	// place; the Select needs a value) — seeding equals the backend default.
	$effect(() => {
		const cfg = projectStore.config;
		if (!cfg.population) cfg.population = {};
		if (!cfg.population.threshold) cfg.population.threshold = disabledThreshold();
		if (!cfg.population.grid_method) cfg.population.grid_method = 'metric_regular';
		// metric_regular needs a positive cell size (the loader rejects null at
		// apply); default to 100 m the moment that mode is selected.
		if (cfg.population.grid_method === 'metric_regular' && cfg.population.grid_size_m == null) {
			cfg.population.grid_size_m = 100;
		}
		if (cfg.population.grid_method === 'canonical' && !cfg.population.active_grid_name) {
			cfg.population.active_grid_name = 'g1_mollweide_100m';
		}
		if (cfg.population.grid_method === 'canonical') {
			if (cfg.population.grid_size_m != null) cfg.population.grid_size_m = null;
			if (cfg.population.grid_crs != null) cfg.population.grid_crs = null;
			if (cfg.population.round_value) cfg.population.round_value = false;
			if (cfg.population.threshold.enabled) cfg.population.threshold = disabledThreshold();
		} else if (cfg.population.active_grid_name != null) {
			cfg.population.active_grid_name = null;
		}
		if (cfg.population.grid_method === 'raster_pixels' && cfg.population.grid_size_m != null) {
			cfg.population.grid_size_m = null;
		}
		if (cfg.population.grid_method === 'metric_regular' && cfg.population.round_value) {
			cfg.population.round_value = false;
		}
	});
	const pop = $derived(projectStore.config.population);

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
		{ value: 'ghsl', label: 'GHSL GHS-POP — download for the region (~90 m)' }
	] as const satisfies readonly { value: Mode; label: string }[];

	const VARIANTS = [
		{ value: 'constrained', label: 'Constrained (recommended)' },
		{ value: 'unconstrained', label: 'Unconstrained' }
	] as const satisfies readonly { value: Variant; label: string }[];

	const GRID_METHODS = [
		{ value: 'raster_pixels', label: 'Raster pixels (native)' },
		{ value: 'metric_regular', label: 'Regular metric grid' },
		{ value: 'canonical', label: 'Canonical 100 m grid' }
	] as const;
</script>

<div class="space-y-6">
	<SelectField label="Source" value={mode.current} options={MODES} onvalue={setMode} />

	{#if mode.current === 'worldpop'}
		<SelectField label="WorldPop variant" value={variant} options={VARIANTS} onvalue={setVariant}>
			{#snippet description()}
				The per-country WorldPop 100 m raster is downloaded once and clipped to your region at
				apply. <strong>Constrained</strong> places population only on detected built-up areas
				(better for urban density); <strong>unconstrained</strong> spreads it across all land. The country
				is derived from the resolved study area when available.
			{/snippet}
		</SelectField>
	{:else if mode.current === 'ghsl'}
		<p class="text-muted-foreground text-xs">
			The GHSL GHS-POP 3 arc-second (~90 m) tile(s) covering your region are downloaded and clipped
			at apply. The year is snapped to the nearest GHSL epoch (5-yearly, 1975–2030). Global coverage
			— no country needed.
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
				Upload a GeoTIFF population grid (e.g. a GHS-POP crop covering your region). Each pixel
				becomes a grid cell carrying its population count, which feeds the density and
				population-access indicators.
			</p>
		</div>
	{/if}

	{#if pop?.threshold}
		<AdvancedSection>
			<div class="space-y-6">
				<!-- Grid construction group -->
				<div class="space-y-4">
					<div>
						<h3 class="text-sm font-semibold tracking-wide">Grid construction</h3>
						<p class="text-muted-foreground text-xs">How raster pixels become grid cells.</p>
					</div>
					<SelectField
						label="Grid method"
						labelClass="text-sm font-semibold tracking-wide"
						bind:value={pop.grid_method}
						options={GRID_METHODS}
					>
						{#snippet description()}
							<strong>Raster pixels</strong>: one cell per pixel — fast, exact, native resolution.
							<strong>Regular metric grid</strong>: a uniform square fishnet (mass-conserving),
							comparable across regions and rasters. <strong>Canonical grid</strong>: the versioned
							global 100 m lattice, with stable cell identity across datasets and vintages.
						{/snippet}
					</SelectField>
					{#if pop.grid_method === 'metric_regular'}
						<div class="space-y-2">
							<Label for="pop-grid-size" class="text-sm font-semibold tracking-wide"
								>Cell size (m)</Label
							>
							<Input
								id="pop-grid-size"
								type="number"
								min="1"
								step="any"
								class="w-32"
								value={pop.grid_size_m ?? ''}
								oninput={(e) => {
									const n = numberOrNull(e.currentTarget.value);
									if (n === null || Number.isFinite(n)) pop.grid_size_m = n;
								}}
							/>
							<p class="text-muted-foreground text-xs">
								Side length of each square cell, in metres. 100 m is typical.
							</p>
						</div>
					{/if}
				</div>

				{#if pop.grid_method !== 'canonical'}
					<!-- Population map display filter group -->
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
						{#if pop.grid_method === 'raster_pixels'}
							<div class="flex items-center justify-between gap-3">
								<div>
									<span class="text-sm font-medium">Round to whole people</span>
									<p class="text-muted-foreground text-xs">
										Store rounded whole-person counts instead of raw fractional values.
									</p>
								</div>
								<Switch
									checked={pop.round_value ?? false}
									onCheckedChange={(v) => (pop.round_value = v)}
								/>
							</div>
						{/if}
					</div>
				{:else}
					<p class="text-muted-foreground text-xs">
						Canonical ingestion keeps the complete lattice and exact allocated counts. Apply
						map-only styling after ingestion; value thresholds and rounding are intentionally
						unavailable here.
					</p>
				{/if}
			</div>
		</AdvancedSection>
	{/if}
</div>
