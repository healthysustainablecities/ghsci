<script lang="ts">
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { FileUploadField } from '$lib/components/ui/file-dropzone';
	import { projectStore } from '$lib/stores/project.svelte';

	// Population source editor. Three modes (mirrors the OSM editor's
	// download/upload selector):
	//  - upload   → an uploaded GeoTIFF (preset ghs_pop_2023a carries provenance)
	//  - worldpop → auto-fetch the WorldPop per-country 100 m raster for the AOI
	//               at apply (Constrained / Unconstrained)
	//  - ghsl     → auto-fetch GHSL GHS-POP 3 arc-second (~90 m) tiles for the AOI
	// Single-writer sets sources.population = {loader, preset, params}; the preset
	// carries the dataset metadata/citation, so none is entered here.

	const LOADER = 'raster_grid_loader';
	type Mode = 'upload' | 'worldpop' | 'ghsl';
	type Variant = 'constrained' | 'unconstrained';

	const params = $derived(projectStore.config.sources.population.params);
	const fetchSpec = $derived(params.fetch as { provider?: string; variant?: Variant } | undefined);
	const variant = $derived<Variant>(fetchSpec?.variant ?? 'constrained');
	// Persisted provenance → re-show which file backs an uploaded source.
	const uploadedName = $derived((params.original_filename as string | undefined) ?? null);
	const uploadedSize = $derived((params.size_bytes as number | undefined) ?? null);

	// Explicit mode, reconciled from the draft only on a definite signal (matches
	// the OSM editor): a configured fetch.provider ⇒ that dataset; a stored file ⇒
	// upload. A pending state (empty params) never overrides the choice.
	let mode = $state<Mode>('upload');
	$effect(() => {
		// Read EVERY reactive input before branching: Svelte 5 tracks only the
		// reads that actually execute, so a `source_path` read hidden behind the
		// provider branches would be dropped as a dependency whenever a provider
		// is set — and a later switch to upload-only params wouldn't re-run this.
		const p = projectStore.config.sources.population.params;
		const provider = (p.fetch as { provider?: string } | undefined)?.provider;
		const sourcePath = p.source_path;
		if (provider === 'worldpop') mode = 'worldpop';
		else if (provider === 'ghsl') mode = 'ghsl';
		else if (sourcePath) mode = 'upload';
	});

	function setPopulation(preset: string, p: Record<string, unknown>): void {
		projectStore.config.sources.population = { loader: LOADER, preset, params: p };
	}

	function setMode(next: Mode): void {
		if (next === mode) return;
		mode = next;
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
</script>

<div class="space-y-6">
	<div class="space-y-2">
		<Label for="pop-mode">Source</Label>
		<Select id="pop-mode" value={mode} onchange={(e) => setMode(e.currentTarget.value as Mode)}>
			<option value="upload">Upload a GeoTIFF</option>
			<option value="worldpop">WorldPop — download for the region (100 m)</option>
			<option value="ghsl">GHSL GHS-POP — download for the region (~90 m)</option>
		</Select>
	</div>

	{#if mode === 'worldpop'}
		<div class="space-y-2">
			<Label for="pop-variant">WorldPop variant</Label>
			<Select
				id="pop-variant"
				value={variant}
				onchange={(e) => setVariant(e.currentTarget.value as Variant)}
			>
				<option value="constrained">Constrained (recommended)</option>
				<option value="unconstrained">Unconstrained</option>
			</Select>
			<p class="text-muted-foreground text-xs">
				The per-country WorldPop 100 m raster is downloaded once and clipped to your region at
				apply. <strong>Constrained</strong> places population only on detected built-up areas
				(better for urban density); <strong>unconstrained</strong> spreads it across all land. The country
				is derived from the resolved study area when available.
			</p>
		</div>
	{:else if mode === 'ghsl'}
		<p class="text-muted-foreground text-xs">
			The GHSL GHS-POP 3 arc-second (~90 m) tile(s) covering your region are downloaded and clipped
			at apply. The year is snapped to the nearest GHSL epoch (5-yearly, 1975–2030). Global coverage
			— no country needed.
		</p>
	{:else if mode === 'upload'}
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
</div>
