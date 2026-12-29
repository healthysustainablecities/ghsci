<script lang="ts" module>
	/** The last boundary asked for: an earlier answer is late, also from before the page was
	 *  left. */
	let latest = 0;
</script>

<script lang="ts">
	import { useQueryClient } from '@tanstack/svelte-query';
	import type * as GeoJSON from 'geojson';
	import { toast } from 'svelte-sonner';
	import { debounced } from '#lib/async/debounced.svelte.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import { fetchRegionPreview, regionPreviewQuery, type RegionInput } from '#lib/api/queries.js';
	import { problemMessage } from '#lib/api/submit.js';
	import SourceSetting from '#lib/components/settings/SourceSetting.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { Choice } from '#lib/components/ui/choice-list/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import { FieldError } from '#lib/components/ui/field-error/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { pinPlace, placeRegion } from '#lib/region/place.js';
	import {
		placeQuery,
		regionFileName,
		regionKindLabel,
		regionPreviewable
	} from '#lib/region/previewable.js';
	import { same } from '#lib/settings/draft.svelte.js';
	import { regionComplete } from '#lib/settings/readiness.js';
	import { namesOf, storedFile } from '#lib/settings/files.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { DEFAULT_REGION_BUFFER_M } from '#lib/stores/project/defaults.js';
	import { formatNumber } from '#lib/utils.js';
	import CoordinatesForm from './CoordinatesForm.svelte';
	import PlaceSearch from './PlaceSearch.svelte';
	import RegionFacts from './RegionFacts.svelte';
	import RegionMap from './RegionMap.svelte';

	// The study area: how its boundary is given, and the map of it. A boundary is stored
	// only once the server has read it, so the draft always holds one that can be drawn.
	type From = 'place' | 'file' | 'coordinates' | 'drawing';

	const region = $derived(projectStore.config.region as RegionInput);
	const buffer = $derived({ buffer_m: region.buffer_m ?? DEFAULT_REGION_BUFFER_M });

	const FROM: Record<string, From> = {
		place: 'place',
		file: 'file',
		bounds: 'coordinates',
		wkt: 'coordinates',
		geojson: 'coordinates'
	};
	// What was chosen, until a boundary comes of it.
	let chosen = $state<From | null>(null);
	const from = $derived(chosen ?? FROM[region.kind] ?? 'place');
	const CHOICES: Choice<From>[] = [
		{ value: 'place', label: m.region_from_place() },
		{ value: 'file', label: m.region_from_file() },
		{ value: 'coordinates', label: m.region_from_coordinates() },
		{ value: 'drawing', label: m.region_from_drawing() }
	];

	const queryClient = useQueryClient();
	let search = $state(placeQuery(projectStore.config.region as RegionInput));
	let applying = $state(false);
	let failure = $state<string | null>(null);

	/** The boundary before the last change, and the country that came with it. */
	let previous = $state.raw<{ region: RegionInput; country: string | null } | null>(null);

	function describe(one: RegionInput): string {
		if (one.kind === 'place' && one.query) return one.query;
		if (one.kind === 'file') return regionFileName(one) ?? '';
		if (one.kind === 'bounds' && one.bbox)
			return one.bbox.map((n) => formatNumber(n, { maximumFractionDigits: 3 })).join(', ');
		return regionKindLabel(one.kind);
	}

	/** Reads `next` on the server: with its OpenStreetMap boundary for a place, and the
	 *  country it is in. */
	async function read(next: RegionInput): Promise<{ region: RegionInput; country: string | null }> {
		if (next.kind === 'place') {
			const { region: pinned, countryCode, resolved } = await pinPlace(next);
			// The answer is a preview at its own buffer: no second request for the same one.
			if (resolved.region?.buffer_m === pinned.buffer_m)
				queryClient.setQueryData(queryKeys.regionPreview(pinned), resolved);
			return { region: pinned, country: countryCode };
		}
		const preview = await queryClient.fetchQuery({
			queryKey: queryKeys.regionPreview(next),
			queryFn: () => fetchRegionPreview(next, { deriveCountryCode: true }),
			// A file at the same path can have other bytes.
			staleTime: 0
		});
		const country = preview.provenance?.country_code;
		return {
			region: next,
			country: typeof country === 'string' && country.length === 2 ? country.toUpperCase() : null
		};
	}

	async function change(next: RegionInput): Promise<void> {
		const mine = ++latest;
		const asked = chosen;
		const { config } = projectStore;
		// Overtaken by another choice, or by another project.
		const over = () => mine !== latest || projectStore.config !== config;
		const before = {
			region: $state.snapshot(config.region) as RegionInput,
			country: config.country?.code ?? null
		};
		applying = true;
		failure = null;
		try {
			const { region: found, country } = await read(next);
			if (over()) return;
			const moved = !!country && country !== before.country;
			if (moved) config.country = { code: country };
			// The buffer can have changed since.
			config.region = { ...found, ...buffer } as typeof config.region;
			previous =
				regionPreviewable(before.region) &&
				!same({ ...before.region, buffer_m: null }, { ...found, buffer_m: null })
					? before
					: null;
			// A drawing is stored as coordinates, and can be drawn again. What was chosen since
			// stays, with the file it may be sending.
			if (chosen === asked && chosen !== 'drawing') chosen = null;
			search = placeQuery(found);
			const name = describe(found);
			toast.success(
				moved ? m.region_applied_toast_country({ name, country }) : m.region_applied_toast({ name })
			);
		} catch (problem) {
			if (!over()) failure = problemMessage(problem, m.region_apply_failed());
		} finally {
			if (mine === latest) applying = false;
		}
	}
	// A run, or another project, waits for a boundary on its way.
	function apply(next: RegionInput): void {
		const changed = change(next);
		const settled = projectStore.holdBack(() => changed);
		void changed.finally(settled);
	}

	function restore(): void {
		if (!previous) return;
		const { region: back, country } = previous;
		latest++; // One still being read is not wanted any more.
		applying = false;
		// It was read when it was stored.
		projectStore.config.region = { ...back, ...buffer } as typeof projectStore.config.region;
		projectStore.config.country = country ? { code: country } : null;
		search = placeQuery(back);
		previous = chosen = failure = null;
	}

	// As typed in the buffer's field, settled.
	const drawable = () => (regionPreviewable(region) ? region : null);
	const drawn = debounced(drawable, 300, drawable());
	const preview = regionPreviewQuery(() => drawn.current);
	const geometry = $derived((preview.data?.geometry_geojson as GeoJSON.Geometry | null) ?? null);
	const loading = $derived(applying || preview.isFetching);
	const error = $derived(
		failure ?? (preview.error ? problemMessage(preview.error, m.region_preview_failed()) : null)
	);
</script>

<SourceSetting
	id="boundary"
	value={from}
	choices={CHOICES}
	onchoose={(next) => {
		chosen = next;
		failure = null;
	}}
	file={from === 'file'
		? {
				label: m.region_upload_label(),
				kind: 'region_boundary',
				stored: region.kind === 'file' ? storedFile(region.path, region) : null,
				onfile: (file) =>
					apply({ kind: 'file', path: file.path, ...namesOf(file), ...buffer } as RegionInput)
			}
		: null}
>
	{#if from === 'place'}
		<Field id="region-search" label={m.region_search_label()} hint={m.region_search_hint()}>
			{#snippet children(field)}
				<PlaceSearch
					id={field.id}
					aria-describedby={field['aria-describedby']}
					bind:value={search}
					applied={regionComplete(region) ? placeQuery(region) : ''}
					onselect={(candidate) => apply(placeRegion(candidate, buffer.buffer_m))}
				/>
			{/snippet}
		</Field>
	{:else if from === 'coordinates'}
		<CoordinatesForm {region} busy={applying} onregion={(next) => apply({ ...next, ...buffer })} />
	{/if}
	<FieldError message={error} />
	{#if error && !failure}
		<Button variant="outline" size="sm" disabled={loading} onclick={() => preview.refetch()}>
			{m.region_action_recheck()}
		</Button>
	{/if}

	{#if previous}
		<InlineMessage
			variant="info"
			title={m.region_restore_title({ name: describe(previous.region) })}
			actionLabel={m.region_restore_action()}
			onAction={restore}
		/>
	{/if}

	{#if geometry || loading || from === 'drawing'}
		<div class="h-[420px]">
			<RegionMap
				regionGeometry={geometry}
				bufferGeometry={(preview.data?.buffer_geojson as GeoJSON.Geometry | null) ?? null}
				bbox={(preview.data?.bbox as [number, number, number, number] | null) ?? null}
				{loading}
				bufferM={buffer.buffer_m}
				ondrawn={from === 'drawing' ? apply : undefined}
			/>
		</div>
	{/if}
	{#if preview.data}<RegionFacts summary={preview.data} />{/if}
</SourceSetting>
