<script lang="ts">
	import { untrack } from 'svelte';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Textarea } from '$lib/components/ui/textarea';
	import { cn } from '$lib/utils';
	import { projectStore } from '$lib/stores/project.svelte';
	import { FileUploadField } from '$lib/components/ui/file-dropzone';
	import type { RegionInput } from '$lib/api/queries';

	// Transient editor: it assembles a region and hands it to `onupdate` (the
	// page validates + commits). It does NOT write to the draft on every edit —
	// that previously clobbered a valid saved region when you switched kind.
	let {
		onupdate,
		onedit,
		busy = false
	}: {
		onupdate: (region: RegionInput) => void;
		onedit?: () => void;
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
	// fileName/fileSize are provenance carried alongside the opaque server path so
	// the upload field re-shows which file is set after a tab switch.
	let filePath = $state<string | null>(null);
	let fileName = $state<string | null>(null);
	let fileSize = $state<number | null>(null);

	let formError = $state<string | null>(null);

	// JSON of the region we last emitted (Update / upload). The seed $effect reads
	// it via `untrack` to skip re-seeding when a store change is merely the echo of
	// our own commit — which would otherwise reformat the user's in-progress text.
	// `untrack` keeps it OUT of the effect's dependency set, so setting it can't
	// re-fire the effect mid-commit.
	let lastEmittedJson = $state<string | null>(null);

	const selectClass = cn(
		'dark:bg-input/30 border-input focus-visible:border-ring focus-visible:ring-ring/50',
		'h-8 rounded-lg border bg-transparent px-2.5 py-1 text-base transition-colors focus-visible:ring-3',
		'md:text-sm w-full min-w-0 outline-none cursor-pointer'
	);

	// Seed the fields from the store — on mount, and on external changes (the async
	// draft hydrate / a project switch). Skip the echo of our OWN commit (the store
	// now equals what we just emitted) so an Update never reformats in-progress text.
	$effect(() => {
		const reg = projectStore.config.region;
		if (reg && JSON.stringify(reg) === untrack(() => lastEmittedJson)) return;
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
				fileName = reg.original_filename ?? null;
				fileSize = reg.size_bytes ?? null;
			}
		}
	});

	// Build the typed region from the current fields (only when Update / upload
	// fires). Every branch returns a well-formed `RegionInput`; incomplete input
	// yields just `{ kind }`, which the page treats as not-yet-previewable.
	function assembleRegion(): RegionInput {
		if (kind === 'bounds') {
			return minLon != null && minLat != null && maxLon != null && maxLat != null
				? { kind, bbox: [minLon, minLat, maxLon, maxLat] }
				: { kind };
		}
		if (kind === 'place') {
			return { kind, ...(query ? { query } : {}), ...(country ? { country_code: country } : {}) };
		}
		if (kind === 'wkt') {
			return wkt ? { kind, wkt, crs: wktCrs } : { kind };
		}
		if (kind === 'geojson') {
			return geojsonText ? { kind, geojson: JSON.parse(geojsonText) } : { kind };
		}
		return filePath
			? {
					kind,
					path: filePath,
					...(fileName ? { original_filename: fileName } : {}),
					...(fileSize != null ? { size_bytes: fileSize } : {})
				}
			: { kind };
	}

	// Record what we emit so the seed effect can skip its echo, then hand it to the
	// page to validate + commit. Both Update and a file upload go through here.
	function emit(region: RegionInput): void {
		lastEmittedJson = JSON.stringify(region);
		onupdate(region);
	}

	function submit(event: SubmitEvent) {
		event.preventDefault();
		formError = null;
		if (kind === 'geojson') {
			try {
				JSON.parse(geojsonText);
			} catch {
				formError = 'Invalid GeoJSON — please paste valid JSON.';
				return;
			}
		}
		emit(assembleRegion());
	}
</script>

<!-- Form-level `oninput` fires only on user edits (typing, changing the kind
	select) — not on the mount sync-from-store $effect — so it's a reliable
	"the user has unsaved changes" signal. -->
<form onsubmit={submit} oninput={() => onedit?.()} class="space-y-4">
	<div class="space-y-2">
		<Label for="region-kind">Kind</Label>
		<select id="region-kind" bind:value={kind} class={selectClass}>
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
				initialFilename={fileName}
				initialSize={fileSize}
				onuploaded={({ path, filename, sizeBytes }) => {
					filePath = path;
					fileName = filename;
					fileSize = sizeBytes;
					emit({ kind: 'file', path, original_filename: filename, size_bytes: sizeBytes });
				}}
			/>
		</div>
	{/if}

	{#if formError}
		<p class="text-destructive text-sm">{formError}</p>
	{/if}

	<Button type="submit" disabled={busy}>{busy ? 'Updating…' : 'Update'}</Button>
</form>
