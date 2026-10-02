<script lang="ts">
	import { Pencil } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { PaddingOptions } from 'maplibre-gl';
	import MapPreview from '#lib/components/widgets/MapPreview.svelte';

	// `editHref` is REQUIRED. Its default used to be the literal '/settings/region',
	// a top-level route that has never existed — every settings path is scoped to a
	// project. A default that can only ever be wrong is worse than no default, so
	// the caller must supply the scoped path and the bug is unrepresentable.
	let {
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false,
		editHref,
		// The map is sized by whoever mounts it — a strip beside a form, or the
		// dashboard hero. `h-52` stays the default so existing callers are unchanged.
		heightClass = 'h-52',
		// The hero overlays a title across the map's lower third, so it reserves that
		// band; the default is even padding on all four sides.
		fitPadding = 24,
		attributionPosition = 'bottom-right' as const
	}: {
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
		editHref: string;
		heightClass?: string;
		fitPadding?: number | PaddingOptions;
		attributionPosition?: 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right';
	} = $props();
</script>

<section class="relative h-full" aria-label="Study area preview">
	<MapPreview
		{regionGeometry}
		{bufferGeometry}
		{bbox}
		{loading}
		attribution="compact"
		{attributionPosition}
		interactive={false}
		fit={{ padding: fitPadding, maxZoom: 11 }}
		class={`min-h-0 ${heightClass}`}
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
