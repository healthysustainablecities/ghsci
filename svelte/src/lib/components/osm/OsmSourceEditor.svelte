<script lang="ts">
	import { Label } from '$lib/components/ui/label';
	import { FileUploadField } from '$lib/components/ui/file-dropzone';
	import {
		projectStore,
		OSM_METADATA,
		type OsmExtractSource,
		type OsmMetadata,
		type OsmSource
	} from '$lib/stores/project.svelte';
	import { cn } from '$lib/utils';

	// OSM source editor. OSM is mandatory, so there's no enable/disable — the
	// section always configures a source. It needs no preview/commit dance
	// (nothing to validate until apply), so it writes the draft directly via
	// `projectStore.config.sources.osm`; the store's autosave persists it.
	// `params` carries ONLY OsmLoaderParams fields (the loader is extra="forbid");
	// `aoi_bbox` is derived from the region at apply, so it is never written here.

	const LOADER = 'osm_loader';
	const DEFAULT_PROVIDER: OsmExtractSource = 'Geofabrik';

	const selectClass = cn(
		'dark:bg-input/30 border-input focus-visible:border-ring focus-visible:ring-ring/50',
		'h-8 rounded-lg border bg-transparent px-2.5 py-1 text-base transition-colors focus-visible:ring-3',
		'md:text-sm w-full min-w-0 outline-none cursor-pointer'
	);

	const osm = $derived(projectStore.config.sources.osm ?? null);
	const provider = $derived<OsmExtractSource>(osm?.params?.osm_extract_source ?? DEFAULT_PROVIDER);
	// The original uploaded filename, persisted in the source metadata — so the
	// upload field re-shows which file is configured after a reload.
	const uploadedName = $derived(osm?.metadata?.short_name ?? null);

	// OSM is mandatory: ensure a source exists (default = download/Geofabrik) the
	// moment the section opens for a real project. Seeds legacy drafts that
	// predate OSM and guarantees the project never goes without it.
	$effect(() => {
		if (projectStore.id && !projectStore.config.sources.osm) {
			setOsmParams({ osm_extract_source: DEFAULT_PROVIDER });
		}
	});

	// `mode` is the user's chosen input method. It CANNOT be derived purely from
	// `source_path` — that would snap back to 'download' the instant you pick
	// Upload (before a file exists), re-showing the provider and hiding the
	// dropzone. So it's explicit state, reconciled from the draft only on a
	// definite signal (a stored file ⇒ upload; a stored provider and no file ⇒
	// download). A pending upload (empty params) never overrides the choice.
	let mode = $state<'download' | 'upload'>('download');
	$effect(() => {
		const o = projectStore.config.sources.osm;
		if (!o) return;
		if (o.params?.source_path) mode = 'upload';
		else if (o.params?.osm_extract_source) mode = 'download';
	});

	// Single writer: always attaches loader + (no preset) + OSM provenance
	// metadata, so a UI-authored OSM source always satisfies the
	// `SourceSelection` validator (preset-less ⇒ metadata required) at apply.
	// `metadata` defaults to the fixed constant; the upload path passes a copy
	// carrying the original filename in `short_name`.
	function setOsmParams(params: OsmSource['params'], metadata: OsmMetadata = OSM_METADATA): void {
		projectStore.config.sources.osm = { loader: LOADER, preset: null, params, metadata };
	}

	function setMode(next: 'download' | 'upload'): void {
		if (next === mode) return;
		mode = next;
		if (next === 'download') {
			setOsmParams({ osm_extract_source: provider });
		} else {
			// Switching to upload: drop the download provider. The file
			// (source_path) lands once the dropzone reports a successful upload.
			setOsmParams({});
		}
	}

	function setProvider(next: OsmExtractSource): void {
		setOsmParams({ osm_extract_source: next });
	}

	function onUploaded(result: { path: string; filename: string }): void {
		// Persist the filename in metadata so it survives a reload.
		setOsmParams({ source_path: result.path }, { ...OSM_METADATA, short_name: result.filename });
	}
</script>

<div class="space-y-6">
	<div class="space-y-2">
		<Label for="osm-mode">Source</Label>
		<select
			id="osm-mode"
			class={selectClass}
			value={mode}
			onchange={(e) => setMode(e.currentTarget.value as 'download' | 'upload')}
		>
			<option value="download">Download for the selected region</option>
			<option value="upload">Upload a .pbf file</option>
		</select>
	</div>

	<!-- Exactly one of these renders, keyed on the chosen mode — the extract
		provider is shown only for Download, the dropzone only for Upload. -->
	{#if mode === 'download'}
		<div class="space-y-2">
			<Label for="osm-provider">Extract provider</Label>
			<select
				id="osm-provider"
				class={selectClass}
				value={provider}
				onchange={(e) => setProvider(e.currentTarget.value as OsmExtractSource)}
			>
				<option value="Geofabrik">Geofabrik (recommended)</option>
				<option value="BBBike">BBBike</option>
				<option value="OSMfr">OpenStreetMap France</option>
				<option value="any">Any (auto-pick)</option>
			</select>
			<p class="text-muted-foreground text-xs">
				The smallest extract covering the region defined in the Region section is fetched
				automatically at apply. Geofabrik publishes verifiable daily snapshots — the most
				reproducible choice.
			</p>
		</div>
	{:else}
		<div class="space-y-1.5">
			<Label>OSM extract (.pbf)</Label>
			<!-- `initialFilename` re-shows the configured file (from persisted
				metadata) after a reload, mirroring the Region boundary upload. -->
			<FileUploadField kind="osm_pbf" initialFilename={uploadedName} onuploaded={onUploaded} />
			<p class="text-muted-foreground text-xs">
				Upload a region or country .pbf extract (e.g. from Geofabrik). It will be parsed once and
				clipped to your region.
			</p>
		</div>
	{/if}
</div>
