<script lang="ts">
	import type { PaddingOptions } from 'maplibre-gl';
	import MapPreview from '#lib/components/widgets/MapPreview.svelte';

	// The study area as a picture: region solid, buffer dashed, no interaction. Its
	// "Edit region" link lives with whoever mounts it — the dashboard puts it in the
	// project card, where a button in the map's corner would sit under the card.
	let {
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false,
		// The map is sized by whoever mounts it — a strip beside a form, or the
		// dashboard hero. `h-52` stays the default so existing callers are unchanged.
		heightClass = 'h-52',
		// The hero keeps the region clear of its card and its fade; the default is
		// even padding on all four sides.
		fitPadding = 24,
		// The camera frames once per key: a new key re-frames with the current
		// padding (the hero changes it when its layout switches).
		fitKey = 'preview',
		attributionPosition = 'bottom-right' as const
	}: {
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
		heightClass?: string;
		fitPadding?: number | PaddingOptions;
		fitKey?: string;
		attributionPosition?: 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right';
	} = $props();
</script>

<section class="relative h-full" aria-label="Study area preview">
	<MapPreview
		{regionGeometry}
		{bufferGeometry}
		{bbox}
		{loading}
		{attributionPosition}
		interactive={false}
		fit={{ padding: fitPadding, maxZoom: 11 }}
		{fitKey}
		class={`min-h-0 ${heightClass}`}
	/>
</section>
