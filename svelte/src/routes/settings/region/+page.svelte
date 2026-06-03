<script lang="ts">
	import { projectStore } from '$lib/stores/project.svelte';
	import { regionPreviewQuery, type RegionInput } from '$lib/api/queries';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import RegionEditor from '$lib/components/region/RegionEditor.svelte';
	import MapPreview from '$lib/components/widgets/MapPreview.svelte';

	// A region is previewable only once it has the data its kind needs — so a
	// fresh (empty) project doesn't auto-fire a failing preview.
	function previewable(r: RegionInput | null): boolean {
		if (!r) return false;
		if (r.kind === 'bounds') return Array.isArray(r.bbox) && (r.bbox as unknown[]).length === 4;
		if (r.kind === 'place') return !!r.query;
		if (r.kind === 'wkt') return !!r.wkt;
		if (r.kind === 'geojson') return !!r.geojson;
		if (r.kind === 'file') return !!r.path;
		return false;
	}

	// The region we've asked to preview — the map reflects ONLY this. Seeded on
	// open from the saved region when it's complete, and cleared when the user
	// switches kind, so the map never shows a stale region for a different kind.
	const initial = projectStore.config.region as RegionInput;
	let submitted = $state<RegionInput | null>(previewable(initial) ? { ...initial } : null);

	const query = regionPreviewQuery(() => submitted);

	const data = $derived(query.data);
	const error = $derived(query.error ? (query.error as Error).message : null);
	const geometry = $derived((data?.geometry_geojson as GeoJSON.Geometry | null) ?? null);
	const bbox = $derived(data?.bbox ?? null);
	const provenance = $derived((data?.provenance ?? {}) as Record<string, unknown>);
	const displayName = $derived(
		typeof provenance.display_name === 'string' ? provenance.display_name : undefined
	);
	// Show the map only while previewing or when there's a result — otherwise a
	// neutral prompt (never a leftover region from a kind you've switched away).
	const showMap = $derived(query.isFetching || geometry != null);

	const fmt = (n: number, d = 4) => n.toFixed(d);
</script>

<ConfigSection
	title="Region"
	description="Define the study area and preview it on the map."
	{error}
>
	<div class="grid gap-6 lg:grid-cols-2">
		<div class="space-y-6">
			<RegionEditor
				onpreview={(region) => (submitted = { ...region })}
				onkindchange={() => (submitted = null)}
				busy={query.isFetching}
			/>

			{#if data}
				<dl class="bg-muted/30 grid grid-cols-2 gap-x-4 gap-y-2 rounded-lg border p-4 text-sm">
					{#if displayName}
						<dt class="text-muted-foreground col-span-2">Resolved</dt>
						<dd class="col-span-2 -mt-1 font-medium">{displayName}</dd>
					{/if}
					<dt class="text-muted-foreground">Kind</dt>
					<dd>{data.kind}</dd>
					<dt class="text-muted-foreground">Area</dt>
					<dd>{data.area_sqkm.toLocaleString(undefined, { maximumFractionDigits: 1 })} km²</dd>
					<dt class="text-muted-foreground">Centroid</dt>
					<dd>{fmt(data.centroid[0])}, {fmt(data.centroid[1])}</dd>
					<dt class="text-muted-foreground">BBox</dt>
					<dd class="tabular-nums">
						{fmt(data.bbox[0], 3)}, {fmt(data.bbox[1], 3)} →
						{fmt(data.bbox[2], 3)}, {fmt(data.bbox[3], 3)}
					</dd>
				</dl>
			{/if}
		</div>

		<div class="min-h-[420px]">
			{#if showMap}
				<MapPreview {geometry} {bbox} loading={query.isFetching} />
			{:else}
				<div
					class="border-border text-muted-foreground flex h-full min-h-[420px] items-center justify-center rounded-lg border border-dashed p-6 text-center text-sm"
				>
					Define the region and press Preview to see it on the map.
				</div>
			{/if}
		</div>
	</div>
</ConfigSection>
