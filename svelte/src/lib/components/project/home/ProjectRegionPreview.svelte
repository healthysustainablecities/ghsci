<script lang="ts">
	import { Pencil } from '@lucide/svelte';
	import { Button } from '$lib/components/ui/button';
	import MapPreview from '$lib/components/widgets/MapPreview.svelte';

	let {
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false,
		editHref = '/settings/region'
	}: {
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
		editHref?: string;
	} = $props();
</script>

<section class="relative" aria-label="Study area preview">
	<MapPreview
		{regionGeometry}
		{bufferGeometry}
		{bbox}
		{loading}
		attribution="hidden"
		interactive={false}
		fit={{ padding: 24, maxZoom: 11 }}
		class="min-h-0 h-52"
	/>
	<Button
		href={editHref}
		variant="secondary"
		size="sm"
		class="absolute top-3 right-3 shadow-md shadow-background/30"
	>
		<Pencil class="size-3.5" />
		Edit region
	</Button>
</section>
