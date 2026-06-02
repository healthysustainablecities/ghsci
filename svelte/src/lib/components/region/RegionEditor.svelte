<script lang="ts">
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Textarea } from '$lib/components/ui/textarea';
	import { cn } from '$lib/utils';

	// The Region editor body. Owns the per-kind inputs and emits an assembled
	// RegionDefinition (matching settings/region.py) via `onpreview`.
	let {
		onpreview,
		busy = false
	}: {
		onpreview: (region: Record<string, unknown>) => void;
		busy?: boolean;
	} = $props();

	type Kind = 'bounds' | 'place' | 'wkt' | 'geojson';
	let kind = $state<Kind>('bounds');

	// bounds (default: Las Palmas-ish)
	let minLon = $state(-15.5);
	let minLat = $state(28.0);
	let maxLon = $state(-15.3);
	let maxLat = $state(28.2);
	// place
	let query = $state('Las Palmas de Gran Canaria, Spain');
	let country = $state('');
	// wkt
	let wkt = $state('POLYGON((-15.5 28.0, -15.3 28.0, -15.3 28.2, -15.5 28.2, -15.5 28.0))');
	let wktCrs = $state('EPSG:4326');
	// geojson
	let geojsonText = $state('');

	let formError = $state<string | null>(null);

	const selectClass = cn(
		'border-input flex h-9 w-full rounded-md border bg-transparent px-3 py-1 text-sm shadow-sm',
		'focus-visible:ring-ring focus-visible:ring-1 focus-visible:outline-none'
	);

	function submit(event: SubmitEvent) {
		event.preventDefault();
		formError = null;
		let region: Record<string, unknown>;
		try {
			if (kind === 'bounds') {
				region = { kind, bbox: [minLon, minLat, maxLon, maxLat] };
			} else if (kind === 'place') {
				region = { kind, query, ...(country ? { country_code: country } : {}) };
			} else if (kind === 'wkt') {
				region = { kind, wkt, crs: wktCrs };
			} else {
				region = { kind, geojson: JSON.parse(geojsonText) };
			}
		} catch {
			formError = 'Invalid GeoJSON — please paste valid JSON.';
			return;
		}
		onpreview(region);
	}
</script>

<form onsubmit={submit} class="space-y-4">
	<div class="space-y-2">
		<Label for="region-kind">Kind</Label>
		<select id="region-kind" bind:value={kind} class={selectClass}>
			<option value="bounds">Bounding box</option>
			<option value="place">Place name</option>
			<option value="wkt">WKT</option>
			<option value="geojson">GeoJSON</option>
		</select>
	</div>

	{#if kind === 'bounds'}
		<div class="grid grid-cols-2 gap-3">
			<div class="space-y-1.5">
				<Label for="min-lon">Min lon</Label>
				<Input id="min-lon" type="number" step="any" bind:value={minLon} />
			</div>
			<div class="space-y-1.5">
				<Label for="min-lat">Min lat</Label>
				<Input id="min-lat" type="number" step="any" bind:value={minLat} />
			</div>
			<div class="space-y-1.5">
				<Label for="max-lon">Max lon</Label>
				<Input id="max-lon" type="number" step="any" bind:value={maxLon} />
			</div>
			<div class="space-y-1.5">
				<Label for="max-lat">Max lat</Label>
				<Input id="max-lat" type="number" step="any" bind:value={maxLat} />
			</div>
		</div>
	{:else if kind === 'place'}
		<div class="space-y-1.5">
			<Label for="place-query">Place</Label>
			<Input id="place-query" placeholder="e.g. Las Palmas, Spain" bind:value={query} />
		</div>
		<div class="space-y-1.5">
			<Label for="place-country"
				>Country code <span class="text-muted-foreground">(optional)</span></Label
			>
			<Input id="place-country" placeholder="ES" bind:value={country} />
		</div>
	{:else if kind === 'wkt'}
		<div class="space-y-1.5">
			<Label for="wkt">WKT</Label>
			<Textarea id="wkt" rows={4} bind:value={wkt} />
		</div>
		<div class="space-y-1.5">
			<Label for="wkt-crs">CRS</Label>
			<Input id="wkt-crs" bind:value={wktCrs} />
		</div>
	{:else}
		<div class="space-y-1.5">
			<Label for="geojson">GeoJSON geometry / Feature</Label>
			<Textarea
				id="geojson"
				rows={6}
				placeholder={'{ "type": "Polygon", "coordinates": [...] }'}
				bind:value={geojsonText}
			/>
		</div>
	{/if}

	{#if formError}
		<p class="text-destructive text-sm">{formError}</p>
	{/if}

	<Button type="submit" disabled={busy}>{busy ? 'Resolving…' : 'Preview'}</Button>
</form>
