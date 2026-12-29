<script lang="ts">
	import SourceSetting from '#lib/components/settings/SourceSetting.svelte';
	import type { Choice } from '#lib/components/ui/choice-list/index.js';
	import type { FileNames } from '#lib/stores/project/types.js';
	import * as m from '#lib/paraglide/messages.js';
	import { namesOf, storedFile } from '#lib/settings/files.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { canonicalGrid } from '#lib/stores/project/defaults.js';

	type From = 'worldpop' | 'ghsl' | 'file';
	const PRESETS: Record<From, string> = {
		worldpop: 'worldpop_r2025a',
		ghsl: 'ghsl_ghs_pop_r2023a',
		file: 'ghs_pop_2023a'
	};
	const CHOICES: Choice<From>[] = [
		{ value: 'worldpop', label: 'WorldPop', description: m.population_worldpop_hint() },
		{ value: 'ghsl', label: 'GHS-POP', description: m.population_ghsl_hint() },
		{ value: 'file', label: m.source_own_file() }
	];

	const source = $derived(projectStore.config.sources.population);
	// The file, while something else is chosen: back on it, it is still there.
	let kept: typeof source | null = null;
	const path = $derived(source.params.source_path as string | undefined);
	const provider = $derived((source.params.fetch as { provider?: From } | undefined)?.provider);
	// A file wins over a download, as in the run.
	const from = $derived(path ? 'file' : (provider ?? 'file'));
	const worldwide = $derived(
		(projectStore.config.aggregation ?? canonicalGrid()).method === 'canonical'
	);

	function put(next: From, params: Record<string, unknown>, names?: FileNames): void {
		projectStore.config.sources.population = {
			loader: 'raster_grid_loader',
			preset: PRESETS[next],
			params,
			...names
		};
	}
</script>

<SourceSetting
	id="population"
	value={from}
	choices={CHOICES}
	onchoose={(next) => {
		if (next === from) return;
		if (from === 'file') kept = $state.snapshot(source);
		if (next !== 'file') put(next, { fetch: { provider: next } });
		else if (kept) projectStore.config.sources.population = kept;
		else put('file', {});
	}}
	file={from === 'file'
		? {
				label: m.population_file(),
				hint: worldwide
					? `${m.population_file_hint()} ${m.population_file_worldwide()}`
					: m.population_file_hint(),
				kind: 'population_raster',
				stored: storedFile(path, source),
				check: (result) =>
					worldwide && result.fits_worldwide_grid === false ? m.population_file_worldwide() : null,
				onfile: (file) => put('file', { source_path: file.path }, namesOf(file))
			}
		: null}
/>
