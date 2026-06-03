<script lang="ts">
	import { onMount } from 'svelte';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { projectStore } from '$lib/stores/project.svelte';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import RegionEditor from '$lib/components/region/RegionEditor.svelte';
	import MapPreview from '$lib/components/widgets/MapPreview.svelte';

	type Summary = {
		kind: string;
		area_sqkm: number;
		bbox: [number, number, number, number];
		centroid: [number, number];
		display_name?: string;
	};

	let busy = $state(false);
	let error = $state<string | null>(null);
	let summary = $state<Summary | null>(null);
	let geometry = $state<GeoJSON.Geometry | null>(null);
	let bbox = $state<[number, number, number, number] | null>(null);

	async function preview(region: Record<string, unknown>) {
		busy = true;
		error = null;
		const { data, error: err } = await api.POST('/api/v1/regions/preview', {
			body: { region, include_geometry: true } as never
		});
		busy = false;
		if (err || !data) {
			error = problemMessage(err);
			summary = null;
			geometry = null;
			return;
		}
		const provenance = (data.provenance ?? {}) as Record<string, unknown>;
		summary = {
			kind: data.kind,
			area_sqkm: data.area_sqkm,
			bbox: data.bbox,
			centroid: data.centroid,
			display_name:
				typeof provenance.display_name === 'string' ? provenance.display_name : undefined
		};
		geometry = (data.geometry_geojson as GeoJSON.Geometry | null) ?? null;
		bbox = data.bbox;
	}

	onMount(() => {
		if (projectStore.config.region) {
			preview(projectStore.config.region as Record<string, unknown>);
		}
	});

	const fmt = (n: number, d = 4) => n.toFixed(d);
</script>

<ConfigSection
	title="Region"
	description="Define the study area and preview it on the map."
	{error}
>
	<div class="grid gap-6 lg:grid-cols-2">
		<div class="space-y-6">
			<RegionEditor onpreview={preview} {busy} />

			{#if summary}
				<dl class="bg-muted/30 grid grid-cols-2 gap-x-4 gap-y-2 rounded-lg border p-4 text-sm">
					{#if summary.display_name}
						<dt class="text-muted-foreground col-span-2">Resolved</dt>
						<dd class="col-span-2 -mt-1 font-medium">{summary.display_name}</dd>
					{/if}
					<dt class="text-muted-foreground">Kind</dt>
					<dd>{summary.kind}</dd>
					<dt class="text-muted-foreground">Area</dt>
					<dd>{summary.area_sqkm.toLocaleString(undefined, { maximumFractionDigits: 1 })} km²</dd>
					<dt class="text-muted-foreground">Centroid</dt>
					<dd>{fmt(summary.centroid[0])}, {fmt(summary.centroid[1])}</dd>
					<dt class="text-muted-foreground">BBox</dt>
					<dd class="tabular-nums">
						{fmt(summary.bbox[0], 3)}, {fmt(summary.bbox[1], 3)} →
						{fmt(summary.bbox[2], 3)}, {fmt(summary.bbox[3], 3)}
					</dd>
				</dl>
			{/if}
		</div>

		<div class="min-h-[420px]">
			<MapPreview {geometry} {bbox} />
		</div>
	</div>
</ConfigSection>
