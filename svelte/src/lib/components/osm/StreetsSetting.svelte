<script lang="ts">
	import SourceSetting from '#lib/components/settings/SourceSetting.svelte';
	import type { FileNames } from '#lib/stores/project/types.js';
	import * as m from '#lib/paraglide/messages.js';
	import { namesOf, storedFile } from '#lib/settings/files.js';
	import { OSM_METADATA, projectStore, type OsmSource } from '#lib/stores/project.svelte.js';

	const source = $derived(projectStore.config.sources.osm);
	// The file, while something else is chosen: back on it, it is still there.
	let kept: typeof source | null = null;
	// A file wins over a download, as in the run.
	const from = $derived(
		source?.params.osm_extract_source && !source.params.source_path ? 'download' : 'file'
	);

	function put(params: OsmSource['params'], names?: FileNames): void {
		projectStore.config.sources.osm = {
			loader: 'osm_loader',
			preset: null,
			params,
			metadata: OSM_METADATA,
			...names
		};
	}
</script>

<SourceSetting
	id="streets"
	value={from}
	choices={[
		{ value: 'download', label: m.osm_download() },
		{ value: 'file', label: m.source_own_file() }
	]}
	onchoose={(next) => {
		if (next === from) return;
		if (from === 'file') kept = $state.snapshot(source);
		if (next === 'download') put({ osm_extract_source: 'Geofabrik' });
		else if (kept) projectStore.config.sources.osm = kept;
		else put({});
	}}
	file={from === 'file'
		? {
				label: m.osm_extract(),
				hint: m.osm_extract_hint(),
				kind: 'osm_pbf',
				stored: storedFile(source?.params.source_path, source),
				onfile: (file) => put({ source_path: file.path }, namesOf(file))
			}
		: null}
/>
