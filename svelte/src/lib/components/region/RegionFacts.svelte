<script lang="ts">
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import AdvancedSection from '#lib/components/settings/AdvancedSection.svelte';
	import { formatNumber } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';

	export type RegionSummaryLike = {
		kind: string;
		area_sqkm: number;
		boundary_area_sqkm?: number | null;
		bbox: number[];
		centroid: number[];
		provenance?: Record<string, unknown>;
	};

	let {
		summary,
		gridWarning = null,
		gridCheckFailed = false,
		aggregationHref
	}: {
		summary: RegionSummaryLike;
		/** The ceiling message from the region×grain estimate, when there is one. */
		gridWarning?: string | null;
		/** The estimate never answered. Distinct from `gridWarning == null`, which
		 *  means it answered and the pairing is fine — silence in the failure case
		 *  would read as an all-clear for a region the run may well refuse. */
		gridCheckFailed?: boolean;
		aggregationHref: string;
	} = $props();

	// `area_sqkm` is whatever the map has to frame — the buffered acquisition
	// footprint when a buffer is set, which for Las Palmas is 377 km² against a
	// 63 km² city. Reporting that one number as "area" is the defect this panel
	// exists to close, so the two are named apart and only shown apart when they
	// actually differ.
	const boundaryArea = $derived(summary.boundary_area_sqkm ?? null);
	const buffered = $derived(
		boundaryArea != null && summary.area_sqkm > boundaryArea + 0.05 ? summary.area_sqkm : null
	);
	const studyArea = $derived(boundaryArea ?? summary.area_sqkm);

	const displayName = $derived(
		typeof summary.provenance?.display_name === 'string'
			? (summary.provenance.display_name as string)
			: null
	);
	const osmType = $derived(
		typeof summary.provenance?.osm_type === 'string'
			? (summary.provenance.osm_type as string)
			: null
	);
	const osmId = $derived(summary.provenance?.osm_id ?? null);

	const fmt = (n: number, digits = 3) => formatNumber(n, { maximumFractionDigits: digits });
	// One decimal turns a 0.04 km² campus boundary into a flat "0 km²", which reads
	// as a failed measurement rather than a small one. Below the threshold the
	// number is not the point — the magnitude is.
	const area = (n: number) => (n > 0 && n < 0.1 ? m.region_facts_area_tiny() : `${fmt(n, 1)} km²`);

	const KIND_LABELS: Record<string, () => string> = {
		place: m.region_facts_kind_place,
		file: m.region_facts_kind_file,
		bounds: m.region_facts_kind_bounds,
		wkt: m.region_facts_kind_wkt,
		geojson: m.region_facts_kind_geojson
	};
	// Falls back to the raw discriminator rather than an empty cell: a kind added
	// to the backend union before this map catches up should still say something.
	const kindLabel = $derived(KIND_LABELS[summary.kind]?.() ?? summary.kind);
</script>

<div class="space-y-3">
	<div class="grid gap-3 sm:grid-cols-2">
		<!-- Plain elements, not dt/dd: those are only valid inside a <dl>, and these
			 are two independent figures rather than one description list. The list
			 below IS one. -->
		<div class="bg-muted/30 rounded-lg border p-3">
			<p class="text-muted-foreground text-xs">{m.region_facts_study_area()}</p>
			<p class="text-xl font-medium">{area(studyArea)}</p>
			<p class="text-muted-foreground mt-1 text-xs">{m.region_facts_study_area_hint()}</p>
		</div>
		{#if buffered != null}
			<div class="bg-muted/30 rounded-lg border p-3">
				<p class="text-muted-foreground text-xs">{m.region_facts_acquired()}</p>
				<p class="text-xl font-medium">{area(buffered)}</p>
				<p class="text-muted-foreground mt-1 text-xs">{m.region_facts_acquired_hint()}</p>
			</div>
		{/if}
	</div>

	{#if gridWarning}
		<!-- The NUMBER lives on Aggregation, which owns the grain and already renders
			 it; repeating it here would be a second copy to keep in step. This says
			 the current pairing breaks the ceiling, and where to change it. -->
		<InlineMessage
			variant="warning"
			title={m.region_grid_warning_title()}
			description={gridWarning}
			actionHref={aggregationHref}
			actionLabel={m.region_grid_warning_action()}
		/>
	{:else if gridCheckFailed}
		<InlineMessage
			variant="info"
			title={m.region_grid_check_failed_title()}
			description={m.region_grid_check_failed_desc()}
			actionHref={aggregationHref}
			actionLabel={m.region_grid_warning_action()}
		/>
	{/if}

	<AdvancedSection title={m.region_facts_details()}>
		<dl class="grid grid-cols-2 gap-x-4 gap-y-2 pt-2 text-sm">
			{#if displayName}
				<dt class="text-muted-foreground col-span-2">{m.region_facts_resolved()}</dt>
				<dd class="col-span-2 -mt-1 font-medium">{displayName}</dd>
			{/if}
			{#if osmType && osmId != null}
				<dt class="text-muted-foreground col-span-2">{m.region_facts_pin()}</dt>
				<dd class="col-span-2 -mt-1 font-mono text-xs">OSM {osmType}/{osmId}</dd>
			{/if}
			<dt class="text-muted-foreground">{m.region_facts_kind()}</dt>
			<dd>{kindLabel}</dd>
			<dt class="text-muted-foreground">{m.region_facts_centroid()}</dt>
			<dd class="tabular-nums">{fmt(summary.centroid[0], 4)}, {fmt(summary.centroid[1], 4)}</dd>
			<dt class="text-muted-foreground">{m.region_facts_bbox()}</dt>
			<dd class="tabular-nums">
				{fmt(summary.bbox[0])}, {fmt(summary.bbox[1])} → {fmt(summary.bbox[2])}, {fmt(
					summary.bbox[3]
				)}
			</dd>
		</dl>
	</AdvancedSection>
</div>
