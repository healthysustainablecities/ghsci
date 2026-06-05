<script lang="ts">
	import { Label } from '$lib/components/ui/label';
	import { FileUploadField } from '$lib/components/ui/file-dropzone';
	import { projectStore } from '$lib/stores/project.svelte';

	// Population source editor. The population grid is supplied as an uploaded
	// raster (GeoTIFF) — the preset (ghs_pop_2023a) carries the GHS-POP provenance
	// metadata, so the source is apply-valid without the user entering any. Writes
	// the draft directly: the upload sets `params.source_path` plus UI-only
	// provenance (original_filename / size_bytes) that the resolver strips before
	// the raster loader. The store's autosave persists it.

	const params = $derived(projectStore.config.sources.population.params);
	// Persisted provenance → re-show which file backs the source after a reload,
	// mirroring the Region boundary + OSM uploads.
	const uploadedName = $derived((params.original_filename as string | undefined) ?? null);
	const uploadedSize = $derived((params.size_bytes as number | undefined) ?? null);

	function onUploaded(result: { path: string; filename: string; sizeBytes: number }): void {
		projectStore.config.sources.population.params = {
			...projectStore.config.sources.population.params,
			source_path: result.path,
			original_filename: result.filename,
			size_bytes: result.sizeBytes
		};
	}
</script>

<div class="space-y-1.5">
	<Label>Population raster (GeoTIFF)</Label>
	<FileUploadField
		kind="population_raster"
		initialFilename={uploadedName}
		initialSize={uploadedSize}
		onuploaded={onUploaded}
	/>
	<p class="text-muted-foreground text-xs">
		Upload a GeoTIFF population grid (e.g. a GHS-POP crop covering your region). Each pixel becomes
		a grid cell carrying its population count, which feeds the density and population-access
		indicators.
	</p>
</div>
