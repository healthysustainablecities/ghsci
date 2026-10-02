<script lang="ts">
	import { Label } from '#lib/components/ui/label/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import { FileUploadField } from '#lib/components/ui/file-dropzone/index.js';
	import { sourceMode } from '#lib/components/config/sourceMode.svelte.js';
	import {
		projectStore,
		OSM_METADATA,
		type OsmExtractSource,
		type OsmMetadata,
		type OsmSource
	} from '#lib/stores/project.svelte.js';

	// OSM source editor. OSM is mandatory, so there's no enable/disable — the
	// section always configures a source. It needs no preview/commit dance
	// (nothing to validate until apply), so it writes the draft directly via
	// `projectStore.config.sources.osm`; the store's autosave persists it.
	// `params` carries ONLY OsmLoaderParams fields (the loader is extra="forbid");
	// `aoi_bbox` is derived from the region at apply, so it is never written here.

	const LOADER = 'osm_loader';
	const DEFAULT_PROVIDER: OsmExtractSource = 'Geofabrik';

	const osm = $derived(projectStore.config.sources.osm ?? null);
	const provider = $derived<OsmExtractSource>(osm?.params?.osm_extract_source ?? DEFAULT_PROVIDER);
	// The original uploaded filename, persisted in the source metadata — so the
	// upload field re-shows which file is configured after a reload.
	const uploadedName = $derived(osm?.metadata?.short_name ?? null);

	// OSM is mandatory: ensure a source exists (default = download/Geofabrik) the
	// moment the section opens for a real project, including after the user clears
	// the source while switching modes.
	$effect(() => {
		if (projectStore.id && !projectStore.config.sources.osm) {
			setOsmParams({ osm_extract_source: DEFAULT_PROVIDER });
		}
	});

	// The user's chosen input method, reconciled from the draft only on a definite signal
	// (a stored file ⇒ upload; a stored provider and no file ⇒ download); a pending upload
	// (empty params) never overrides the choice. See `sourceMode` for the shared subtlety.
	const mode = sourceMode<'download' | 'upload'>('download', () => {
		const o = projectStore.config.sources.osm;
		if (!o) return undefined;
		if (o.params?.source_path) return 'upload';
		if (o.params?.osm_extract_source) return 'download';
		return undefined;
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
		if (next === mode.current) return;
		mode.current = next;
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

	const MODES = [
		{ value: 'download', label: 'Download for the selected region' },
		{ value: 'upload', label: 'Upload a .pbf file' }
	] as const;

	const PROVIDERS = [
		{ value: 'Geofabrik', label: 'Geofabrik (recommended)' },
		{ value: 'BBBike', label: 'BBBike' },
		{ value: 'OSMfr', label: 'OpenStreetMap France' },
		{ value: 'any', label: 'Any (auto-pick)' }
	] as const satisfies readonly { value: OsmExtractSource; label: string }[];

	function onUploaded(result: { path: string; filename: string }): void {
		// Persist the filename in metadata so it survives a reload.
		setOsmParams({ source_path: result.path }, { ...OSM_METADATA, short_name: result.filename });
	}
</script>

<div class="space-y-6">
	<SelectField label="Source" value={mode.current} options={MODES} onvalue={setMode} />

	<!-- Exactly one of these renders, keyed on the chosen mode — the extract
		provider is shown only for Download, the dropzone only for Upload. -->
	{#if mode.current === 'download'}
		<SelectField
			label="Extract provider"
			value={provider}
			options={PROVIDERS}
			onvalue={setProvider}
			description="The smallest extract covering the region defined in the Region section is fetched
				automatically at apply. Geofabrik publishes verifiable daily snapshots — the most
				reproducible choice."
		/>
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
