<script lang="ts">
	import type * as GeoJSON from 'geojson';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { toast } from 'svelte-sonner';
	import { legacyGrid, projectStore } from '#lib/stores/project.svelte.js';
	import {
		catalogGridsQuery,
		regionGridEstimateQuery,
		regionPreviewQuery,
		fetchRegionPreview,
		resolvePlace,
		type RegionInput
	} from '#lib/api/queries.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import { problemMessage } from '#lib/api/submit.js';
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import MapProjectionField from '#lib/components/region/MapProjectionField.svelte';
	import RegionEditor from '#lib/components/region/RegionEditor.svelte';
	import RegionFacts from '#lib/components/region/RegionFacts.svelte';
	import RegionMap from '#lib/components/region/RegionMap.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { StatusPill } from '#lib/components/ui/status-pill/index.js';
	import { formatNumber } from '#lib/utils.js';
	import { regionPreviewable as previewable } from '#lib/region/previewable.js';
	import { gridEstimateInput, type GridLattice } from '#lib/region/gridEstimate.js';
	import { settingsHref } from '#lib/nav/paths.js';
	import { regionComplete } from '#lib/settings/readiness.js';
	import * as m from '#lib/paraglide/messages.js';

	// `committed` = the last region that previewed successfully. It drives the map
	// and is what's persisted. Gated on the LAX predicate: the question the map
	// asks is "can this be drawn", not "can this be run" — the strict one would
	// blank the map for a saved place that has no pin, which is exactly the state
	// the pill exists to name.
	const initial = projectStore.config.region;
	let committed = $state<RegionInput | null>(previewable(initial) ? { ...initial } : null);

	// The project as it was before the last apply, so one click puts it back. Null
	// until something has been applied in this session — Restore offers to undo a
	// change the user just made, not to revert a project to its own saved state.
	// The country travels with the region: an apply can rewrite `config.country`,
	// and an undo that leaves that behind contradicts the toast that announced it.
	type RestorePoint = { region: RegionInput; country: string | null };
	let restorePoint = $state<RestorePoint | null>(null);

	const queryClient = useQueryClient();

	let applying = $state(false);
	let applyError = $state<string | null>(null);
	let searchValue = $state(initial?.kind === 'place' && initial.query ? initial.query : '');

	// Candidates are cached per query string, not per project, and the list is kept
	// across a refetch — so without this a project switch leaves the previous
	// project's search sitting in the field.
	let lastProjectId = projectStore.id;
	$effect(() => {
		if (projectStore.id === lastProjectId) return;
		lastProjectId = projectStore.id;
		const region = projectStore.config.region;
		searchValue = region?.kind === 'place' && region.query ? region.query : '';
		restorePoint = null;
	});

	// Monotonic token (plain, non-reactive): each apply claims one, so a stale or
	// out-of-order resolve can tell it's been superseded. With the Update button
	// gone this now also guards two rapid candidate picks — the button being
	// disabled mid-validation used to make that race unreachable.
	let applySeq = 0;

	/** Does this region still need the geocoder?
	 *
	 *  A pinned place whose pin and query are unchanged does not: only `buffer_m`
	 *  moved, and re-resolving would spend a trip through the geocoder's
	 *  process-wide 1 req/s lock to be told what we already know. */
	function needsResolve(region: RegionInput, current: RegionInput | null): boolean {
		if (region.kind !== 'place') return false;
		if (!region.osm_type || !region.osm_id) return true;
		if (!current || current.kind !== 'place') return true;
		return (
			current.osm_type !== region.osm_type ||
			current.osm_id !== region.osm_id ||
			current.query !== region.query
		);
	}

	// The kinds `describe()` cannot name from their own contents. Without these the
	// toast and the Restore line read "Previously: wkt".
	const KIND_LABELS: Record<string, () => string> = {
		place: m.region_facts_kind_place,
		file: m.region_facts_kind_file,
		bounds: m.region_facts_kind_bounds,
		wkt: m.region_facts_kind_wkt,
		geojson: m.region_facts_kind_geojson
	};

	function describe(region: RegionInput): string {
		if (region.kind === 'place' && region.query) return region.query;
		if (region.kind === 'file') {
			return region.original_filename ?? (region.path ?? '').split('/').filter(Boolean).pop() ?? '';
		}
		if (region.kind === 'bounds' && region.bbox) {
			return region.bbox.map((n) => formatNumber(n, { maximumFractionDigits: 3 })).join(', ');
		}
		return KIND_LABELS[region.kind]?.() ?? region.kind;
	}

	/** Same region, field for field. Key order differs between a region this page
	 *  assembled and one that came back from the draft, so compare sorted. */
	function sameRegion(a: RegionInput, b: RegionInput): boolean {
		const norm = (r: RegionInput) =>
			JSON.stringify(Object.fromEntries(Object.entries(r).sort(([x], [y]) => x.localeCompare(y))));
		return norm(a) === norm(b);
	}

	async function applyRegion(region: RegionInput): Promise<void> {
		// Capture identity BEFORE the await: a superseding apply bumps `applySeq`; a
		// project switch changes `projectStore.id`; an external config reassignment
		// (hydrate()/open()/create()/forget()) replaces the `config` proxy object —
		// whereas our own `config.region = …` mutation keeps it.
		const mine = ++applySeq;
		const projectId = projectStore.id;
		const configRef = projectStore.config;
		const stillCurrent = () =>
			mine === applySeq && projectStore.id === projectId && projectStore.config === configRef;

		const previous = { ...projectStore.config.region } as RegionInput;
		const previousCountry = projectStore.config.country?.code ?? null;
		applying = true;
		applyError = null;
		try {
			let toPersist: RegionInput = region;
			let resolvedCountry: string | null = null;

			if (needsResolve(region, committed)) {
				const resolved = await resolvePlace({
					query: region.query ?? '',
					country_code: region.country_code ?? null,
					osm_type: region.osm_type ?? null,
					osm_id: region.osm_id ?? null,
					buffer_m: region.buffer_m ?? 1600
				});
				if (!stillCurrent()) return;
				// A pinned request goes to the geocoder's /lookup path, which answers
				// with that exact boundary. If it somehow came back as a different one,
				// persisting it would silently swap the user's study area.
				if (region.osm_id && resolved.osm_id != null && resolved.osm_id !== region.osm_id) {
					throw new Error(m.region_apply_failed());
				}
				resolvedCountry =
					typeof resolved.region.country_code === 'string'
						? resolved.region.country_code.toUpperCase()
						: null;
				// `resolved.region` is persist-ready and carries the buffer it was
				// computed at, but it is typed as an open bag by the generated client,
				// so the region is assembled field by field rather than spread.
				toPersist = {
					kind: 'place',
					query: region.query ?? '',
					...(resolvedCountry ? { country_code: resolvedCountry } : {}),
					osm_type: (resolved.osm_type ?? undefined) as 'node' | 'way' | 'relation' | undefined,
					osm_id: resolved.osm_id ?? undefined,
					buffer_m: region.buffer_m ?? 1600
				};
				// The resolve response IS a region summary computed at this buffer, so
				// seeding it here is the difference between one round trip per pick and
				// two. Only valid because the buffers match — nothing later corrects a
				// seeded mismatch.
				const echoedBuffer = resolved.region?.buffer_m;
				if (typeof echoedBuffer === 'number' && echoedBuffer === toPersist.buffer_m) {
					queryClient.setQueryData(queryKeys.regionPreview(toPersist), resolved);
				}
			} else {
				// staleTime:0 forces a real backend validation even for a region
				// previewed earlier — a file's bytes at the same path can change between
				// applies, and the preview hash folds them in.
				const preview = await queryClient.fetchQuery({
					queryKey: queryKeys.regionPreview(region),
					queryFn: () => fetchRegionPreview(region, { deriveCountryCode: true }),
					staleTime: 0
				});
				if (!stillCurrent()) return;
				const derived = preview.provenance?.country_code;
				if (typeof derived === 'string' && derived.length === 2) {
					resolvedCountry = derived.toUpperCase();
				}
			}

			if (resolvedCountry && projectStore.config.country?.code !== resolvedCountry) {
				projectStore.config.country = { code: resolvedCountry };
			} else {
				resolvedCountry = null; // nothing changed, so say nothing about it
			}

			committed = { ...toPersist };
			projectStore.config.region = toPersist;
			// Only a real change is undoable. Re-check re-applies the region that is
			// already current, and arming there offers to restore what is already
			// there — a banner that undoes nothing and re-arms itself on every click.
			restorePoint =
				previewable(previous) && !sameRegion(previous, toPersist)
					? { region: previous, country: previousCountry }
					: null;
			// Always, not only for a place: restoring a `bounds` region while the
			// field still shows the place name it replaced is a field describing
			// something that is no longer the study area.
			searchValue = toPersist.kind === 'place' ? (toPersist.query ?? '') : '';

			const name = describe(toPersist);
			toast.success(
				resolvedCountry
					? m.region_applied_toast_country({ name, country: resolvedCountry })
					: m.region_applied_toast({ name })
			);
		} catch (e) {
			if (mine !== applySeq) return; // a newer apply owns the UI now
			applyError = problemMessage(e, m.region_apply_failed());
		} finally {
			if (mine === applySeq) applying = false;
		}
	}

	/** Put back the region as it was before the last apply. A region that was never
	 *  previewable (a fresh project's bare `{kind:'place'}`) is assigned straight
	 *  back rather than sent to the API, which would only reject an empty query. */
	async function restore(): Promise<void> {
		const target = restorePoint;
		if (!target) return;
		if (!previewable(target.region)) {
			restorePoint = null;
			projectStore.config.region = target.region;
			projectStore.config.country = target.country ? { code: target.country } : null;
			committed = null;
			searchValue = '';
			return;
		}
		// The offer is NOT cleared up front: a transient geocoder failure would
		// otherwise be the thing that destroys the only way back. A successful apply
		// replaces it — with the region just undone, which is a redo and correct.
		await applyRegion(target.region);
		// After the apply, not before: `applyRegion` derives a country from the
		// region it restores and would otherwise overwrite this.
		if (applyError === null) {
			projectStore.config.country = target.country ? { code: target.country } : null;
		}
	}

	// The grain the run will actually use. The plain preview cannot answer this:
	// `grid_cell_warning` is only computed when the request carries a `grid_size_m`,
	// and the preview call never sends one — so it would always describe the 100 m
	// default rather than this project's grid.
	const grids = catalogGridsQuery();
	const lattices = $derived(
		((grids.data as { items?: GridLattice[] } | undefined)?.items ?? []) as GridLattice[]
	);
	// The backend's own defaults, applied here rather than inside the shared rule:
	// the aggregation editor passes a DEBOUNCED grain that is legitimately null
	// mid-edit, and defaulting that to 100 would make it quote the wrong ceiling
	// for a project configured at 1000 m. Here a missing value means the draft
	// never said, and the run will use the backend default — legacy GHSCI's grid,
	// which streams the raster's pixels and has no ceiling to quote.
	// `defaultProjectDraft()` does not seed the section, so a draft created outside
	// `create()` reaches this page without one.
	const aggregation = $derived(projectStore.config.aggregation ?? null);
	const effectiveAggregation = $derived({
		method: (aggregation ?? legacyGrid()).method,
		grid_size_m: aggregation?.grid_size_m ?? 100,
		active_grid_name: aggregation?.active_grid_name ?? 'g1_mollweide_100m'
	});
	const selectedLattice = $derived(
		lattices.find((g) => g.name === effectiveAggregation.active_grid_name) ?? null
	);
	const estimate = regionGridEstimateQuery(() =>
		gridEstimateInput(
			committed,
			effectiveAggregation,
			effectiveAggregation.grid_size_m,
			selectedLattice
		)
	);
	const gridWarning = $derived(estimate.data?.grid_cell_warning ?? null);
	// An estimate that never answered is not an all-clear. Silence here would read
	// as "your grid is fine" for a region the run may well refuse.
	const gridCheckFailed = $derived(
		estimate.isError || (effectiveAggregation.method === 'canonical' && grids.isError)
	);

	const query = regionPreviewQuery(() => committed);
	const data = $derived(query.data);
	const geometry = $derived((data?.geometry_geojson as GeoJSON.Geometry | null) ?? null);
	const bufferGeometry = $derived((data?.buffer_geojson as GeoJSON.Geometry | null) ?? null);
	const bbox = $derived((data?.bbox as [number, number, number, number] | null) ?? null);
	const loading = $derived(applying || query.isFetching);
	const error = $derived(
		applyError ?? (query.error ? problemMessage(query.error, m.region_preview_failed()) : null)
	);
	const showMap = $derived(loading || geometry != null);

	// The saved region, which is what readiness judges — `committed` is only what
	// the map is drawing.
	const savedRegion = $derived(projectStore.config.region as RegionInput | null);
	const pinned = $derived(regionComplete(savedRegion));

	// Four states, because "previewable but not pinned" is a real one: the map
	// shows a boundary while the sidebar calls the section missing, and without a
	// name for that the page would read "no study area" over a drawn region.
	const status = $derived.by(() => {
		if (loading) return { variant: 'working', label: m.region_status_working() } as const;
		if (!committed) return { variant: 'idle', label: m.region_status_idle() } as const;
		if (!pinned) return { variant: 'pending', label: m.region_status_unpinned() } as const;
		return { variant: 'saved', label: m.region_status_applied() } as const;
	});

	// One control, two labels: re-run the preview for a region that failed, or
	// re-open the search for a place that never got pinned.
	const retryLabel = $derived(
		committed && !pinned && committed.kind === 'place'
			? m.region_action_reselect()
			: m.region_action_recheck()
	);
	const canRetry = $derived(committed != null && !loading);

	function retry(): void {
		if (!committed) return;
		if (!pinned && committed.kind === 'place') {
			searchValue = committed.query ?? '';
			document.getElementById('region-search')?.focus();
			return;
		}
		void applyRegion(committed);
	}
</script>

<svelte:head>
	<title>{m.region_page_title()}</title>
</svelte:head>

<ConfigSection
	title={m.region_section_title()}
	description={m.region_section_description()}
	hint={m.hint_region()}
	error={error ?? undefined}
>
	<div class="grid gap-6 lg:grid-cols-2">
		<!-- Map first in source order so it sits ABOVE the methods row when the
			 columns stack; a panel whose result is off-screen is a panel you cannot
			 judge. `lg:order-last` puts it back on the right at full width. -->
		<div class="relative min-h-[320px] lg:order-last lg:min-h-[420px]">
			{#if showMap}
				<RegionMap
					regionGeometry={geometry}
					{bufferGeometry}
					{bbox}
					{loading}
					bufferM={savedRegion?.buffer_m ?? 1600}
					ondrawn={(region) => void applyRegion(region)}
				/>
			{:else}
				<div
					class="border-border bg-card text-muted-foreground flex h-full min-h-[320px] items-center justify-center rounded-lg border p-6 text-center text-sm"
				>
					{m.region_map_empty_prompt()}
				</div>
			{/if}
		</div>

		<div class="space-y-6">
			<RegionEditor
				region={savedRegion}
				busy={loading}
				bind:searchValue
				onregion={(region) => void applyRegion(region)}
			/>

			<MapProjectionField />

			<div class="flex flex-wrap items-center gap-3">
				<StatusPill variant={status.variant} label={status.label} />
				{#if committed}
					<!-- Disabled, never unmounted: activating it sets `loading`, and a
						 button that vanishes under the pointer drops keyboard focus to
						 <body> for the whole re-check. -->
					<Button type="button" variant="outline" size="sm" disabled={!canRetry} onclick={retry}>
						{retryLabel}
					</Button>
				{/if}
			</div>

			{#if restorePoint}
				<InlineMessage
					variant="info"
					title={m.region_restore_title({ name: describe(restorePoint.region) })}
					description={m.region_restore_description()}
					actionLabel={m.region_restore_action()}
					onAction={() => void restore()}
				/>
			{/if}

			{#if data}
				<RegionFacts
					summary={data}
					{gridWarning}
					{gridCheckFailed}
					aggregationHref={settingsHref(projectStore.id, 'aggregation')}
				/>
			{/if}
		</div>
	</div>
</ConfigSection>
