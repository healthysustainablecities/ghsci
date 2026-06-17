<script lang="ts">
	// Download the selected indicator's result_set as CSV or GeoJSON. The export
	// endpoint streams an attachment (Content-Disposition), so plain same-origin
	// <a download> links are all that's needed — no fetch/blob plumbing. CSV is the
	// raw feature_id,value dump; GeoJSON joins the values onto feature geometry.
	import type * as GeoJSON from 'geojson';
	import { Download } from '@lucide/svelte';

	let { projectId, resultSetId }: { projectId: string; resultSetId: string } = $props();

	const base = $derived(`/api/v1/projects/${projectId}/indicator-results/${resultSetId}/export`);
</script>

<div class="text-muted-foreground flex items-center gap-1.5 text-[11px]">
	<Download class="size-3.5" />
	<span>Export</span>
	<a href={`${base}?format=csv`} download class="hover:text-foreground underline">CSV</a>
	<span class="text-muted-foreground/40">·</span>
	<a href={`${base}?format=geojson`} download class="hover:text-foreground underline">GeoJSON</a>
</div>
