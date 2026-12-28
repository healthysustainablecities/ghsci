// The user's own areas on the Analysis page: the measures they can be read by, the one
// chosen, and what the map and the list draw for it. An access measure is read as the
// access controller has it: within a walking distance, or as that distance.
import type { AccessController } from '#lib/analysis/accessController.svelte.js';
import { areaSummaryQuery, type AreaSummary } from '#lib/api/areaSummary.js';
import { citySummaryQuery } from '#lib/api/citySummary.js';
import { projectMetricsQuery, savedDisplay } from '#lib/api/metrics.js';
import {
	resultVersion,
	type ProjectWorkspaceManifest,
	type WorkspaceIndicatorDescriptor
} from '#lib/api/workspace.js';
import {
	areaCsv,
	areaMeasures,
	areaRows,
	areaScale,
	type AreaFrame,
	type AreaMeasure,
	type AreaRow
} from '#lib/components/analysis/areaModel.js';
import { walkingScale, walkReading } from '#lib/choropleth/index.js';
import { rangeOfMetric, scaleColours, scaleOfMetric } from '#lib/colours/index.js';
import * as msg from '#lib/paraglide/messages.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { formatHeadline } from '#lib/utils.js';

export interface AreasController {
	/** The measures an area can be read by, in catalog order. */
	readonly measures: AreaMeasure[];
	/** The measure chosen, or null: the map then shows the grid. */
	readonly measure: AreaMeasure | null;
	/** Its published result, for what the server says of it. */
	readonly published: WorkspaceIndicatorDescriptor | null;
	/** How far the walks were searched, when the areas are read by walking distance: their
	 *  values are then metres. Else null. */
	readonly horizon: number | null;
	/** One row per area for that measure, best first; in file order without one.
	 *  Empty for a project without areas. */
	readonly rows: AreaRow[];
	/** What the map draws; null while the grid is on it. */
	readonly frame: AreaFrame | null;
	/** The legend's whole-city line, or null. */
	readonly reference: string | null;
	/** The areas' polygons overlap, so the map draws outlines. */
	readonly overlap: boolean;
	/** Why the areas' residents do not add up to the city's, null when they do (the
	 *  server's `shortfall`); the two head counts, null where not recorded. Null for a
	 *  project without areas. */
	readonly addUp: {
		shortfall: AreaSummary['shortfall'];
		areas: number | null;
		city: number | null;
	} | null;
	select(slug: string | null): void;
	/** Every figure of every area, one row each. */
	csv(): string;
}

/** `onOpen`: the areas have just been opened, once, as `opens` asked. `onSelect`: the
 *  reader has chosen a measure, or the grid.
 *  Call during component init. */
export function createAreasController(
	input: () => {
		projectId: string;
		workspace: ProjectWorkspaceManifest | undefined;
		/** The page is to open on the areas. */
		opens: boolean;
		access: AccessController;
	},
	onOpen: () => void,
	onSelect: () => void
): AreasController {
	const projectId = () => input().projectId;
	const items = $derived(input().workspace?.area_indicators.items ?? []);
	const version = $derived(resultVersion(items));
	const summaryQuery = areaSummaryQuery(projectId, () => version);
	const citySummary = citySummaryQuery(projectId, () =>
		version ? resultVersion(input().workspace?.city_indicators.items) : null
	);
	const catalog = projectMetricsQuery(() => ({
		projectId: projectId(),
		savedDisplay: savedDisplay(projectStore.lastSavedJson),
		enabled: version !== null
	}));
	// The areas keep a hidden metric (their own surface), not an off one.
	const measures = $derived(
		areaMeasures(
			summaryQuery.data,
			(catalog.data?.items ?? []).filter((metric) => metric.display !== 'off'),
			citySummary.data?.figures ?? []
		)
	);
	let slug = $state<string | null>(null);

	let opened = false; // not reactive: once per visit
	$effect(() => {
		if (opened || !input().opens) return;
		if (!summaryQuery.data?.features.length || !measures.length) return;
		opened = true;
		const first = items.find((item) => item.opens_areas)?.slug;
		slug = (measures.find((item) => item.slug === first) ?? measures[0]).slug;
		onOpen();
	});

	const published = $derived(items.find((item) => item.slug === slug) ?? null);
	/** The access figures at the distance on screen, for an access measure. */
	const answer = $derived(published?.access_key ? input().access.answer : null);
	const horizon = $derived(answer?.mode === 'distance' ? answer.view.horizon_m : null);
	const measure = $derived.by(() => {
		const chosen = measures.find((item) => item.slug === slug) ?? null;
		if (!chosen || !answer) return chosen;
		if (horizon !== null) return { ...chosen, unitLabel: 'm', cityValue: null };
		// The areas of an access metric read against the city at the answered distance.
		return { ...chosen, cityValue: answer.view.groups[0]?.value ?? null };
	});
	const summary = $derived.by(() => {
		const stored = summaryQuery.data;
		const groups = answer?.areaGroups;
		const shown = slug;
		if (!stored || !groups || !shown) return stored;
		// A walk past the search has no value: one just past it puts it in the last class.
		const past = horizon === null ? null : horizon + 1;
		const values = Object.fromEntries(
			groups.map((group) => [group.feature_id, group.value ?? past])
		);
		return {
			...stored,
			features: stored.features.map((feature) => {
				// No value in this view: absent, as the summary has it.
				const properties = { ...(feature.properties as Record<string, unknown>) };
				const value = values[String(feature.id)];
				if (value == null) delete properties[shown];
				else properties[shown] = value;
				return { ...feature, properties };
			})
		};
	});
	const rows = $derived(areaRows(summary, measure?.slug ?? null, horizon));
	const frame = $derived.by<AreaFrame | null>(() => {
		if (!summary || !measure) return null;
		if (horizon !== null)
			return { summary, measure, scale: walkingScale(horizon), format: walkReading(horizon) };
		const { key, topic, unit } = measure;
		const ramp = (classes: number) => scaleColours(scaleOfMetric(key, topic), classes);
		return { summary, measure, scale: areaScale(rows, unit, ramp, rangeOfMetric(key)) };
	});

	return {
		get measures() {
			return measures;
		},
		get measure() {
			return measure;
		},
		get published() {
			return published;
		},
		get horizon() {
			return horizon;
		},
		get rows() {
			return rows;
		},
		get frame() {
			return frame;
		},
		get reference() {
			if (measure?.cityValue == null) return null;
			const value = formatHeadline(measure.cityValue, measure.unitLabel);
			return msg.legend_city_reference({ value: `${value} ${measure.unitLabel}` });
		},
		get overlap() {
			return summaryQuery.data?.file_overlaps ?? false;
		},
		get addUp() {
			const stored = summaryQuery.data;
			if (!stored?.features.length) return null;
			return {
				shortfall: stored.shortfall,
				areas: stored.areas_population,
				city: stored.region_population
			};
		},
		select(next) {
			slug = next;
			onSelect();
		},
		csv: () => (summaryQuery.data ? areaCsv(summaryQuery.data) : '')
	};
}
