import { QueryClient } from '@tanstack/svelte-query';
import { flushSync } from 'svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { render } from 'vitest-browser-svelte';
import type { ProjectWorkspaceManifest } from '#lib/api/workspace.js';
import { walkingScale } from '#lib/choropleth/index.js';
import { areaTally } from '#lib/components/analysis/areaModel.js';
import type { AccessController } from './accessController.svelte.js';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get }, apiFetch: vi.fn() }));

import InClient from '#lib/test/InClient.svelte';
import { createAreasController, type AreasController } from './areasController.svelte.js';

// Two measures: a bar within reach (read at the reader's distance) and walkability,
// the one the server opens the areas on.
const BAR = 'area_pop_pct_access_500m_bar_score';
const WALKABILITY = 'area_pop_all_cities_walkability';
const published = (generation: number, opens = true) =>
	({
		area_indicators: {
			items: [
				{ slug: BAR, access_key: 'bar', opens_areas: false, result_set_id: `bar-${generation}` },
				{ slug: WALKABILITY, access_key: null, opens_areas: opens, result_set_id: 'w' }
			]
		},
		city_indicators: { items: [] }
	}) as unknown as ProjectWorkspaceManifest;
const measure = (slug: string, copy_slug: string, unit: string) => ({
	slug,
	name: slug,
	unit,
	copy_slug,
	region_slug: null
});
const area = (id: string, name: string, bar: number) => ({
	type: 'Feature',
	id,
	geometry: null,
	properties: { name, [BAR]: bar, [WALKABILITY]: 0.5, area_population: 10, analysed_share: 1 }
});
const metric = (key: string, slug: string) => ({
	key,
	label: key,
	summary: '',
	unit_label: '%',
	topic: 'access',
	topic_label: '',
	display: 'shown',
	grains: [{ grain: 'grid_cell', slug, label: '', unit_label: '%', basis_note: '' }]
});
/** GET /area-summary: North's bar figure is `bar`. */
const serve = (bar: number) =>
	get.mockImplementation((path: string) => {
		const data = path.endsWith('/area-summary')
			? {
					type: 'FeatureCollection',
					file_overlaps: false,
					shortfall: null,
					areas_population: 20,
					region_population: 20,
					indicators: [
						measure(BAR, 'pct_access_500m_bar_score', '%'),
						measure(WALKABILITY, 'all_cities_walkability', 'z_score')
					],
					features: [area('a', 'North', bar), area('b', 'South', 3)]
				}
			: path.endsWith('/metrics')
				? {
						items: [
							metric('Bars', 'pct_access_500m_bar_score'),
							metric('Walkability', 'all_cities_walkability')
						]
					}
				: { figures: [] };
		return Promise.resolve({ data, error: undefined, response: { status: 200 } });
	});

const input = $state({
	workspace: published(1),
	opens: false,
	/** The answered distance's figures, by area; null while none is answered. */
	groups: null as { feature_id: string; value: number | null }[] | null,
	mode: 'within' as 'within' | 'distance'
});
const access = {
	get answer() {
		return (
			input.groups && {
				mode: input.mode,
				view: { groups: [{ value: 61 }], horizon_m: 2000 },
				areaGroups: input.groups
			}
		);
	}
} as unknown as AccessController;

async function open(onOpen = () => {}, onSelect = () => {}) {
	let areas!: AreasController;
	await render(InClient, {
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
		setup: () =>
			(areas = createAreasController(
				() => ({ projectId: 'p1', workspace: input.workspace, opens: input.opens, access }),
				onOpen,
				onSelect
			))
	});
	await vi.waitFor(() => expect(areas.measures).toHaveLength(2));
	return areas;
}
const values = (areas: AreasController) =>
	Object.fromEntries(areas.rows.map((row) => [row.name, row.value]));

beforeEach(() => {
	get.mockReset();
	serve(7);
	Object.assign(input, { workspace: published(1), opens: false, groups: null, mode: 'within' });
	flushSync();
});

test('lists the areas without a measure, and draws them once one is chosen', async () => {
	const areas = await open();
	expect([areas.measure, areas.published, areas.frame, areas.reference]).toEqual([
		null,
		null,
		null,
		null
	]);
	expect(areas.rows).toHaveLength(2);
	areas.select(WALKABILITY);
	expect(areas.frame?.measure.slug).toBe(WALKABILITY);
	areas.select(null);
	expect(areas.frame).toBeNull();
});

test('an access measure shows the figures of the answered distance', async () => {
	const areas = await open();
	areas.select(BAR);
	expect(values(areas)).toEqual({ North: 7, South: 3 });
	input.groups = [
		{ feature_id: 'a', value: 40 },
		{ feature_id: 'b', value: null }
	];
	expect(values(areas)).toEqual({ North: 40, South: null });
	expect(areas.measure?.cityValue).toBe(61);
	expect(areas.reference).toContain('61');
	// Another measure is not read at a distance.
	areas.select(WALKABILITY);
	expect(values(areas)).toEqual({ North: 0.5, South: 0.5 });
});

test('by walking distance the areas read nearest first, those past the search last', async () => {
	const areas = await open();
	areas.select(BAR);
	const published = areas.csv();
	input.mode = 'distance';
	input.groups = [
		{ feature_id: 'a', value: null },
		{ feature_id: 'b', value: 350 }
	];
	expect(areas.rows.map(({ name, value, beyond }) => [name, value, beyond])).toEqual([
		['South', 350, false],
		['North', null, true]
	]);
	expect(areas.horizon).toBe(2000);
	// No figure for the city: it would be a median.
	expect([areas.measure?.cityValue, areas.reference]).toEqual([null, null]);
	const frame = areas.frame!;
	expect(frame.scale).toEqual(walkingScale(2000));
	// The map has no "past the search": its value there falls in the last class.
	expect(frame.summary.features.map((one) => (one.properties as never)[BAR])).toEqual([2001, 350]);
	expect(areaTally(areas.rows, frame.scale)).toMatchObject({
		cells: [0, 1, 0, 0, 0, 1],
		population: [0, 10, 0, 0, 0, 10]
	});
	expect([350, 2001].map(frame.format!)).toEqual(['350 m', 'More than 2 km']);
	expect(areas.csv()).toBe(published);

	// Nobody lives in North: no figure, and no class.
	input.groups = [{ feature_id: 'b', value: 350 }];
	expect(areas.rows.map(({ name, value, beyond }) => [name, value, beyond])).toEqual([
		['South', 350, false],
		['North', null, false]
	]);
	expect(areaTally(areas.rows, areas.frame!.scale).cells).toEqual([0, 1, 0, 0, 0, 0]);

	// A measure without a walk keeps its own figures and classes.
	areas.select(WALKABILITY);
	expect(areas.horizon).toBeNull();
	expect(areas.frame?.format).toBeUndefined();
	expect(values(areas)).toEqual({ North: 0.5, South: 0.5 });
});

test('a new run’s figures replace the last one’s, on the same measure', async () => {
	const areas = await open();
	areas.select(BAR);
	serve(9);
	input.workspace = published(2);
	await vi.waitFor(() => expect(values(areas)).toEqual({ North: 9, South: 3 }));
	expect(areas.measure?.slug).toBe(BAR);
});

test('a project that reports by its areas opens on the server’s measure, once', async () => {
	input.opens = true;
	const onOpen = vi.fn();
	const areas = await open(onOpen);
	await vi.waitFor(() => expect(areas.measure?.slug).toBe(WALKABILITY));
	expect(onOpen).toHaveBeenCalledOnce();
	areas.select(null);
	input.workspace = published(2);
	await vi.waitFor(() => expect(get.mock.calls.length).toBeGreaterThan(2));
	await vi.waitFor(() => expect(areas.measures).toHaveLength(2));
	expect(areas.measure).toBeNull();
	expect(onOpen).toHaveBeenCalledOnce();
});

test('without that measure it opens on the first', async () => {
	input.opens = true;
	input.workspace = published(1, false);
	const areas = await open();
	await vi.waitFor(() => expect(areas.measure).not.toBeNull());
	expect(areas.measure?.slug).toBe(areas.measures[0].slug);
});
