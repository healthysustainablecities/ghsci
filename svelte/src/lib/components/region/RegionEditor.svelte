<script lang="ts">
	import { untrack } from 'svelte';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Textarea } from '$lib/components/ui/textarea';
	import { cn } from '$lib/utils';
	import { projectStore, type ProjectConfig } from '$lib/stores/project.svelte';
	import { FileUploadField } from '$lib/components/ui/file-dropzone';

	let {
		onpreview,
		onkindchange,
		busy = false
	}: {
		onpreview: (region: Record<string, unknown>) => void;
		onkindchange?: () => void;
		busy?: boolean;
	} = $props();

	type Kind = 'bounds' | 'place' | 'wkt' | 'geojson' | 'file';
	let kind = $state<Kind>('bounds');

	// No pre-filled values — the user fills these in. (`null` number inputs
	// render empty.)
	// bounds
	let minLon = $state<number | null>(null);
	let minLat = $state<number | null>(null);
	let maxLon = $state<number | null>(null);
	let maxLat = $state<number | null>(null);
	// place
	let query = $state('');
	let country = $state('');
	// wkt (EPSG:4326 is a sensible CRS default, not a Las-Palmas value)
	let wkt = $state('');
	let wktCrs = $state('EPSG:4326');
	// geojson
	let geojsonText = $state('');
	// file (path is the server path returned by the upload endpoint). The CRS
	// is NOT set here: the accepted formats carry it (GeoJSON is EPSG:4326;
	// GPKG/FGB embed it), and the project handles any fallback — see project CRS.
	let filePath = $state<string | null>(null);

	let formError = $state<string | null>(null);

	const selectClass = cn(
		'dark:bg-input/30 border-input focus-visible:border-ring focus-visible:ring-ring/50',
		'h-8 rounded-lg border bg-transparent px-2.5 py-1 text-base transition-colors focus-visible:ring-3',
		'md:text-sm w-full min-w-0 outline-none cursor-pointer'
	);

	// Sync from store on mount / store change
	$effect(() => {
		const reg = projectStore.config.region;
		if (reg) {
			kind = reg.kind;
			if (reg.kind === 'bounds' && reg.bbox) {
				minLon = reg.bbox[0];
				minLat = reg.bbox[1];
				maxLon = reg.bbox[2];
				maxLat = reg.bbox[3];
			} else if (reg.kind === 'place') {
				query = reg.query || '';
				country = reg.country_code || '';
			} else if (reg.kind === 'wkt') {
				wkt = reg.wkt || '';
				wktCrs = reg.crs || 'EPSG:4326';
			} else if (reg.kind === 'geojson') {
				geojsonText = reg.geojson ? JSON.stringify(reg.geojson, null, 2) : '';
			} else if (reg.kind === 'file') {
				filePath = reg.path ?? null;
			}
		}
	});

	// Sync back to store on local changes (autosaving / updating state instantly)
	$effect(() => {
		const currentKind = kind;
		const updated: ProjectConfig['region'] = { kind: currentKind };
		try {
			if (currentKind === 'bounds') {
				if (minLon != null && minLat != null && maxLon != null && maxLat != null) {
					updated.bbox = [minLon, minLat, maxLon, maxLat];
				}
			} else if (currentKind === 'place') {
				if (query) updated.query = query;
				if (country) updated.country_code = country;
			} else if (currentKind === 'wkt') {
				if (wkt) {
					updated.wkt = wkt;
					updated.crs = wktCrs;
				}
			} else if (currentKind === 'geojson') {
				if (geojsonText) {
					updated.geojson = JSON.parse(geojsonText);
					formError = null;
				}
			} else if (currentKind === 'file') {
				if (filePath) updated.path = filePath;
			}

			const oldJson = untrack(() => JSON.stringify(projectStore.config.region));
			const newJson = JSON.stringify(updated);
			if (oldJson !== newJson) {
				projectStore.config.region = updated;
			}
		} catch {
			// Don't throw parsing errors while typing JSON
			formError = 'Invalid GeoJSON — please paste valid JSON.';
		}
	});

	function submit(event: SubmitEvent) {
		event.preventDefault();
		if (kind === 'geojson') {
			try {
				JSON.parse(geojsonText);
				formError = null;
			} catch {
				formError = 'Invalid GeoJSON — please paste valid JSON.';
				return;
			}
		}
		if (formError) return;
		onpreview(projectStore.config.region as Record<string, unknown>);
	}
</script>

<form onsubmit={submit} class="space-y-4">
	<div class="space-y-2">
		<Label for="region-kind">Kind</Label>
		<select
			id="region-kind"
			bind:value={kind}
			onchange={() => onkindchange?.()}
			class={selectClass}
		>
			<option value="bounds">Bounding box</option>
			<option value="place">Place name</option>
			<option value="wkt">WKT</option>
			<option value="geojson">GeoJSON</option>
			<option value="file">Boundary file</option>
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
	{:else if kind === 'geojson'}
		<div class="space-y-1.5">
			<Label for="geojson">GeoJSON geometry / Feature</Label>
			<Textarea
				id="geojson"
				rows={6}
				placeholder={'{ "type": "Polygon", "coordinates": [...] }'}
				bind:value={geojsonText}
			/>
		</div>
	{:else}
		<div class="space-y-1.5">
			<Label>Boundary file</Label>
			<FileUploadField
				kind="region_boundary"
				onuploaded={(path) => {
					filePath = path;
					onpreview({ kind: 'file', path });
				}}
			/>
			{#if filePath}
				<p class="text-muted-foreground text-xs">
					A boundary file is set — upload a new file to replace it.
				</p>
			{/if}
		</div>
	{/if}

	{#if formError}
		<p class="text-destructive text-sm">{formError}</p>
	{/if}

	<Button type="submit" disabled={busy}>{busy ? 'Resolving…' : 'Preview'}</Button>
</form>
