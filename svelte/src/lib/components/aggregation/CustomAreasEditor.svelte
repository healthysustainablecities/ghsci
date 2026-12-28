<script lang="ts">
	// The Custom-areas half of Settings › Aggregation: one uploaded file of polygons
	// (backend CustomAreasConfig; absent = none), the areas on a map as the run would
	// read them, the column that names them, and what the file holds. The page owns
	// the Results-by choice; `reportByAreas` says which is chosen, so a file uploaded
	// while areas are chosen is saved reporting by them.
	import type * as GeoJSON from 'geojson';
	import AdvancedSection from '#lib/components/settings/AdvancedSection.svelte';
	import MapPreview from '#lib/components/widgets/MapPreview.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { FileUploadField } from '#lib/components/ui/file-dropzone/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import {
		customAreasPreviewQuery,
		regionPreviewQuery,
		type CustomAreasPreviewInput,
		type RegionInput
	} from '#lib/api/queries.js';
	import { problemMessage, problemOf } from '#lib/api/submit.js';
	import { regionPreviewable } from '#lib/region/previewable.js';
	import * as m from '#lib/paraglide/messages.js';
	import { offerUndo, withdrawUndo } from '#lib/settings/undo.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	let { reportByAreas }: { reportByAreas: boolean } = $props();
	const uid = $props.id();

	const saved = $derived(projectStore.config.custom_areas);
	const region = $derived(projectStore.config.region as RegionInput | undefined);
	const previewable = $derived(regionPreviewable(region));

	// The upload field keeps its "uploaded" state until it is remounted.
	let removals = $state(0);
	function remove(): void {
		const removed = $state.snapshot(projectStore.config.custom_areas);
		delete projectStore.config.custom_areas;
		removals += 1;
		offerUndo(m.custom_areas_removed(), () => {
			projectStore.config.custom_areas = removed;
			removals += 1;
		});
	}

	// A new file has its own columns and layers: none of the old file's options carry.
	function uploaded({ path, filename }: { path: string; filename: string }): void {
		withdrawUndo();
		projectStore.config.custom_areas = {
			path,
			original_filename: filename,
			name_column: null,
			report_by_areas: reportByAreas
		};
	}

	const regionPreview = regionPreviewQuery(() => (previewable ? (region as RegionInput) : null));
	const input = $derived<CustomAreasPreviewInput | null>(
		previewable && saved
			? {
					region: region as RegionInput,
					defaultSourceCrs: projectStore.config.default_source_crs?.id ?? null,
					metricCrs: projectStore.config.metric_crs?.id ?? null,
					areas: { ...saved, report_by_areas: saved.report_by_areas ?? false }
				}
			: null
	);
	const preview = customAreasPreviewQuery(() => input);
	// The region the areas were clipped to, and their bounds, which take in the parts
	// outside it; the region preview's until they come.
	type Bbox = [number, number, number, number];
	const bbox = $derived(
		(preview.data?.bbox ??
			(regionPreview.data?.bbox as Bbox | null | undefined) ??
			null) as Bbox | null
	);

	const SKIP_REASONS = {
		no_polygon: m.custom_areas_skipped_no_polygon,
		outside_region: m.custom_areas_skipped_outside_region
	} as const;
	// One line per reason, rows counted from 1 as the areas are numbered. The server
	// lists the first rows of a long list only; its count says how many there are. The
	// rows wholly outside the region are drawn on the map only as far as they are listed.
	const skipped = $derived(
		(Object.keys(SKIP_REASONS) as (keyof typeof SKIP_REASONS)[])
			.map((reason) => {
				const count = preview.data?.skipped_counts[reason] ?? 0;
				const listed = (preview.data?.skipped ?? [])
					.filter((s) => s.reason === reason)
					.map((s) => s.row + 1);
				return {
					reason,
					count,
					rows: listed.join(', '),
					all: listed.length === count,
					listedCount: listed.length
				};
			})
			.filter(({ count }) => count > 0)
	);

	// A saved column the file no longer lists (or before it is read) stays on offer,
	// so the choice is never shown as something it is not.
	const columns = $derived.by(() => {
		const listed = preview.data?.columns ?? [];
		const chosen = saved?.name_column;
		return chosen && !listed.includes(chosen) ? [chosen, ...listed] : listed;
	});
	const columnOptions = $derived([
		{ value: '', label: m.custom_areas_number() },
		...columns.map((c) => ({ value: c, label: c }))
	]);

	/** The file options are read when a field is left, not per keystroke: each
	 *  change is a new read of the file. */
	function setOption(key: 'layer' | 'where' | 'source_crs', text: string): void {
		if (saved) saved[key] = text.trim() || null;
	}
</script>

{#snippet option(key: 'layer' | 'where' | 'source_crs', label: string, hint: string)}
	<div class="space-y-1.5">
		<Label for="{uid}-{key}">{label}</Label>
		<Input
			id="{uid}-{key}"
			aria-describedby="{uid}-{key}-hint"
			value={saved?.[key] ?? ''}
			onchange={(e) => setOption(key, e.currentTarget.value)}
		/>
		<p id="{uid}-{key}-hint" class="text-muted-foreground text-xs">{hint}</p>
	</div>
{/snippet}

<div class="max-w-2xl space-y-4">
	<p class="text-muted-foreground text-sm">{m.custom_areas_file_hint()}</p>
	{#key removals}
		<FileUploadField
			kind="region_boundary"
			initialFilename={saved?.original_filename ?? null}
			onuploaded={uploaded}
		/>
	{/key}
	{#if saved}
		{#if !previewable}
			<p class="text-muted-foreground text-sm">{m.custom_areas_region_first()}</p>
		{:else}
			<MapPreview
				regionGeometry={((preview.data?.region ?? regionPreview.data?.geometry_geojson) as
					GeoJSON.Geometry | null | undefined) ?? null}
				{bbox}
				loading={preview.isFetching}
				interactive={false}
				areas={preview.data
					? {
							areas: preview.data.areas as unknown as GeoJSON.FeatureCollection,
							outside: preview.data.outside as unknown as GeoJSON.FeatureCollection
						}
					: null}
				class="h-[420px] min-h-0"
			/>
			{#if preview.isError}
				<InlineMessage
					variant="error"
					title={problemMessage(problemOf(preview.error), m.custom_areas_preview_failed())}
				/>
			{:else if preview.data}
				{@const data = preview.data}
				<div class="text-muted-foreground space-y-1 text-sm">
					<p>
						{m.custom_areas_summary({
							count: (data.areas as unknown as GeoJSON.FeatureCollection).features.length
						})}
					</p>
					{#each skipped as { reason, count, rows, all, listedCount } (reason)}
						<p>
							{(all ? m.custom_areas_skipped : m.custom_areas_skipped_first)({
								count,
								reason: SKIP_REASONS[reason](),
								rows
							})}
							{#if !all && reason === 'outside_region'}
								{m.custom_areas_skipped_map_first({ count: listedCount })}
							{/if}
						</p>
					{/each}
					{#if data.file_overlaps}
						<p>{m.custom_areas_overlap_note()}</p>
					{/if}
				</div>
			{/if}
		{/if}
		<SelectField
			label={m.custom_areas_name_column()}
			value={saved.name_column ?? ''}
			onvalue={(column: string) => (saved.name_column = column || null)}
			options={columnOptions}
		/>
		<AdvancedSection>
			{@render option('layer', m.custom_areas_layer(), m.custom_areas_layer_hint())}
			{@render option('where', m.custom_areas_where(), m.custom_areas_where_hint())}
			{@render option('source_crs', m.custom_areas_source_crs(), m.custom_areas_source_crs_hint())}
		</AdvancedSection>
		<Button variant="ghost" size="sm" onclick={remove}>{m.custom_areas_remove()}</Button>
	{/if}
</div>
