<script lang="ts">
	import type * as GeoJSON from 'geojson';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { projectStore } from '$lib/stores/project.svelte';
	import {
		catalogEnumsQuery,
		regionPreviewQuery,
		fetchRegionPreview,
		resolvePlace,
		type RegionInput
	} from '$lib/api/queries';
	import { queryKeys } from '$lib/api/queryKeys';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import RegionEditor from '$lib/components/region/RegionEditor.svelte';
	import MapPreview from '$lib/components/widgets/MapPreview.svelte';
	import { StatusPill } from '$lib/components/ui/status-pill';
	import { cn } from '$lib/utils';
	import * as m from '$lib/paraglide/messages';

	// A region is complete enough to preview only once it has the data its kind
	// needs — so a fresh (empty) project doesn't auto-fire a failing preview.
	function previewable(r: RegionInput | null): boolean {
		if (!r) return false;
		if (r.kind === 'bounds') return Array.isArray(r.bbox) && r.bbox.length === 4;
		if (r.kind === 'place') return !!r.query;
		if (r.kind === 'wkt') return !!r.wkt;
		if (r.kind === 'geojson') return !!r.geojson;
		if (r.kind === 'file') return !!r.path;
		return false;
	}

	// `committed` = the last region that previewed successfully. It drives the
	// map AND is what's persisted to the draft. It's replaced ONLY by a NEW
	// successful preview — switching kind or a failed preview never touch it, so
	// you never lose the last valid region (the user's "valid area" rule).
	const initial = projectStore.config.region;
	let committed = $state<RegionInput | null>(previewable(initial) ? { ...initial } : null);

	// The OSM identity a `kind="place"` region resolves to. Apply REQUIRES this
	// pin (osm_type + osm_id) so the boundary is reproducible; we capture it on
	// Update and persist it into the config. Seeded from an already-pinned config.
	let pinnedOsm = $state<{ osm_type: string; osm_id: number } | null>(
		initial && initial.kind === 'place' && initial.osm_type && initial.osm_id
			? { osm_type: initial.osm_type, osm_id: initial.osm_id }
			: null
	);

	const queryClient = useQueryClient();
	const enumsQuery = catalogEnumsQuery();
	const countries = $derived(
		((enumsQuery.data as { countries?: { code: string; name: string }[] } | undefined)?.countries ??
			[]) as { code: string; name: string }[]
	);
	const projectCountryCode = $derived(projectStore.config.country?.code ?? '');
	let validating = $state(false);
	let attemptError = $state<string | null>(null);
	// `dirty` = the editor has user edits not yet applied. Set on every edit,
	// cleared once an Update commits — drives the "Unsaved changes" status.
	let dirty = $state(false);
	// Monotonic token (plain, non-reactive): each Update claims one, so a stale or
	// out-of-order resolve can tell it's been superseded.
	let commitSeq = 0;

	// Update = validate (the backend resolves the area) THEN commit. The query is
	// the TanStack Query we already use; fetchQuery throws on an invalid area.
	// staleTime:0 forces a real backend validation even for a region previewed
	// earlier — the cached display query must not stand in for re-validation
	// (a file's bytes at the same path can change between preview and Update).
	async function commitRegion(region: RegionInput): Promise<void> {
		// Capture identity BEFORE the await: a superseding Update bumps `commitSeq`;
		// a project switch changes `projectStore.id`; an external config reassignment
		// (hydrate()/open()/create()/forget()) replaces the `config` proxy object —
		// whereas our own `config.region = …` mutation keeps it. So `=== configRef`
		// distinguishes "nothing external changed" from "the store moved under us".
		const mine = ++commitSeq;
		const projectId = projectStore.id;
		const configRef = projectStore.config;
		const stillCurrent = () =>
			mine === commitSeq && projectStore.id === projectId && projectStore.config === configRef;

		validating = true;
		attemptError = null;
		try {
			let toPersist: RegionInput = region;
			if (region.kind === 'place') {
				// Resolve the exact OSM boundary: this both VALIDATES the place
				// (it geocodes) and returns osm_type/osm_id. Persist the pin so the
				// apply has a reproducible region (a bare name is rejected at apply).
				const resolved = await resolvePlace({
					query: region.query ?? '',
					country_code: region.country_code ?? null,
					which_result: region.which_result ?? null
				});
				if (!stillCurrent()) return;
				const resolvedCountry =
					typeof resolved.region.country_code === 'string'
						? resolved.region.country_code.toUpperCase()
						: null;
				toPersist = {
					...region,
					...(resolvedCountry ? { country_code: resolvedCountry } : {}),
					// The geocoder only returns node/way/relation; cast the API's
					// broader `string | null` to the config's literal union.
					osm_type: (resolved.osm_type ?? undefined) as 'node' | 'way' | 'relation' | undefined,
					osm_id: resolved.osm_id ?? undefined
				};
				pinnedOsm =
					resolved.osm_type && resolved.osm_id
						? { osm_type: resolved.osm_type, osm_id: resolved.osm_id }
						: null;
				if (resolvedCountry) {
					projectStore.config.country = { code: resolvedCountry };
				}
			} else {
				// SAME key as the display `regionPreviewQuery` (no suffix): this
				// staleTime:0 fetch both re-validates AND refreshes the display
				// query's cache entry, so the map render below is a cache hit —
				// one POST per Update, not two. The derive-country response is a
				// superset of the display payload, so sharing the entry is safe.
				const preview = await queryClient.fetchQuery({
					queryKey: queryKeys.regionPreview(region),
					queryFn: () => fetchRegionPreview(region, { deriveCountryCode: true }),
					staleTime: 0
				});
				if (!stillCurrent()) return; // a newer commit / project / config won
				const derivedCountry = preview.provenance?.country_code;
				if (typeof derivedCountry === 'string' && derivedCountry.length === 2) {
					projectStore.config.country = { code: derivedCountry.toUpperCase() };
				}
				pinnedOsm = null; // non-place kinds need no pin
			}
			committed = { ...toPersist }; // valid → becomes the good region (drives map)
			projectStore.config.region = toPersist; // persist (incl. the OSM pin)
			dirty = false; // applied — no pending edits
		} catch (e) {
			if (mine !== commitSeq) return; // a newer commit owns the UI now
			attemptError = e instanceof Error ? e.message : 'Preview failed';
		} finally {
			if (mine === commitSeq) validating = false;
		}
	}

	// The map shows the committed (last-known-good) region — a cache hit once
	// commitRegion has validated it.
	const query = regionPreviewQuery(() => committed);
	const data = $derived(query.data);
	const geometry = $derived((data?.geometry_geojson as GeoJSON.Geometry | null) ?? null);
	const bufferGeometry = $derived((data?.buffer_geojson as GeoJSON.Geometry | null) ?? null);
	const bbox = $derived(data?.bbox ?? null);
	const provenance = $derived((data?.provenance ?? {}) as Record<string, unknown>);
	const displayName = $derived(
		typeof provenance.display_name === 'string' ? provenance.display_name : undefined
	);
	const loading = $derived(validating || query.isFetching);
	const error = $derived(attemptError ?? (query.error ? (query.error as Error).message : null));
	const showMap = $derived(loading || geometry != null);
	// The map column appears only once there's a region to show — a fresh project
	// gets a full-width editor (no empty placeholder). First validation counts too,
	// so the map fades in with the loading curtain rather than popping in after.
	const showMapColumn = $derived(committed != null || validating);

	// One status line speaking the same visual language as the shell sync pill.
	const status = $derived.by(() => {
		if (validating) return { variant: 'working', label: 'Updating…' } as const;
		if (error) return { variant: 'error', label: error } as const;
		if (!committed) return { variant: 'idle', label: 'No region defined yet' } as const;
		if (dirty)
			return { variant: 'pending', label: 'Unsaved changes — press Update to apply' } as const;
		return { variant: 'saved', label: 'Region up to date' } as const;
	});

	const fmt = (n: number, d = 4) => n.toFixed(d);
</script>

<ConfigSection
	title="Region"
	description="Define the study area and preview it on the map."
	hint={m.hint_region()}
>
	<div class={cn('grid gap-6', showMapColumn && 'lg:grid-cols-2')}>
		<div class="space-y-6">
			<RegionEditor
				onupdate={(region) => commitRegion(region)}
				onedit={() => (dirty = true)}
				busy={loading}
				{countries}
				defaultCountryCode={projectCountryCode}
			/>

			<StatusPill variant={status.variant} label={status.label} />

			{#if data}
				<dl class="bg-muted/30 grid grid-cols-2 gap-x-4 gap-y-2 rounded-lg border p-4 text-sm">
					{#if displayName}
						<dt class="text-muted-foreground col-span-2">Resolved</dt>
						<dd class="col-span-2 -mt-1 font-medium">{displayName}</dd>
					{/if}
					{#if pinnedOsm}
						<dt class="text-muted-foreground col-span-2">Pinned boundary (reproducible)</dt>
						<dd class="col-span-2 -mt-1 font-mono text-xs">
							OSM {pinnedOsm.osm_type}/{pinnedOsm.osm_id}
						</dd>
					{/if}
					<dt class="text-muted-foreground">Kind</dt>
					<dd>{data.kind}</dd>
					<dt class="text-muted-foreground">Area</dt>
					<dd>{data.area_sqkm.toLocaleString(undefined, { maximumFractionDigits: 1 })} km²</dd>
					<dt class="text-muted-foreground">Centroid</dt>
					<dd>{fmt(data.centroid[0])}, {fmt(data.centroid[1])}</dd>
					<dt class="text-muted-foreground">BBox</dt>
					<dd class="tabular-nums">
						{fmt(data.bbox[0], 3)}, {fmt(data.bbox[1], 3)} →
						{fmt(data.bbox[2], 3)}, {fmt(data.bbox[3], 3)}
					</dd>
				</dl>
			{/if}
		</div>

		{#if showMapColumn}
			<div class="relative min-h-[420px]">
				{#if showMap}
					<MapPreview regionGeometry={geometry} {bufferGeometry} {bbox} {loading} />
				{/if}
				<!-- Labels the map as the SAVED region — so when you edit a different
					kind, it's clear the map isn't your in-progress edit. -->
				<span
					class="bg-background/85 text-muted-foreground absolute top-3 left-3 z-10 rounded-md border px-2 py-1 text-xs font-medium backdrop-blur"
				>
					Current region
				</span>
			</div>
		{/if}
	</div>
</ConfigSection>
