import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Controllable POST, routed by path (the page talks to three endpoints now).
const { post } = vi.hoisted(() => ({ post: vi.fn() }));
// The grid catalog the page resolves the Standard grid's grain from.
const GRIDS = vi.hoisted(() => ({
	items: [{ name: 'g1_mollweide_100m', cell_size_m: 100, crs: 'ESRI:54009' }]
}));
vi.mock('#lib/api/client.js', () => ({
	api: {
		POST: post,
		// autosave PUT + hydrate GET must never hit the real network.
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		GET: vi.fn().mockImplementation((path: string) =>
			Promise.resolve({
				data: path === '/api/v1/catalog/grids' ? GRIDS : undefined,
				error: undefined,
				response: { status: 200 }
			})
		)
	}
}));
// Stub the map so the page renders without MapLibre/WebGL or terra-draw.
vi.mock('#lib/components/region/RegionMap.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import Harness from './RegionPageTestHarness.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

const CANDIDATE = {
	display_name: 'Las Palmas de Gran Canaria, Canarias, España',
	osm_type: 'relation',
	osm_id: 6543210,
	country_code: 'ES',
	place_type: 'administrative',
	area_sqkm: 63
};

function summary(extra: Record<string, unknown> = {}) {
	return {
		kind: 'place',
		crs: 'EPSG:4326',
		bbox: [-15.5, 28, -15.3, 28.2],
		centroid: [-15.4, 28.1],
		area_sqkm: 63,
		provenance: { display_name: 'Saved boundary' },
		...extra
	};
}

/** Route the shared POST mock by path; `overrides` replaces one route's body. */
function routePost(overrides: Record<string, unknown> = {}) {
	post.mockImplementation((path: string, init?: { body?: Record<string, unknown> }) => {
		if (path === '/api/v1/regions/place/search') {
			return Promise.resolve(
				overrides.search ?? { data: { candidates: [CANDIDATE], filtered_out: 0 }, error: undefined }
			);
		}
		if (path === '/api/v1/regions/place/resolve') {
			return Promise.resolve(
				overrides.resolve ?? {
					data: summary({
						display_name: CANDIDATE.display_name,
						osm_type: 'relation',
						osm_id: 6543210,
						region: {
							kind: 'place',
							query: CANDIDATE.display_name,
							country_code: 'ES',
							osm_type: 'relation',
							osm_id: 6543210,
							buffer_m: init?.body?.buffer_m ?? 1600
						}
					}),
					error: undefined
				}
			);
		}
		return Promise.resolve(overrides.preview ?? { data: summary(), error: undefined });
	});
}

function callsTo(path: string): number {
	return post.mock.calls.filter((call) => call[0] === path).length;
}

async function mount(queries: Record<string, unknown> = {}) {
	return await render(Harness, {
		props: {
			client: new QueryClient({ defaultOptions: { queries: { retry: false, ...queries } } })
		}
	});
}

beforeEach(() => {
	localStorage.clear();
	post.mockReset();
	projectStore.id = 'p-test';
	projectStore.config.country = null;
	projectStore.config.region = { kind: 'place' };
	// The grain drives a second query keyed on its value, so a case that sets it
	// would otherwise decide what the NEXT case's ceiling check asks for.
	projectStore.config.aggregation = undefined;
});

test('picking a candidate applies it — there is no button to press', async () => {
	routePost();
	const screen = await mount();

	await screen.getByPlaceholder(/search for a city/i).fill('las palmas');
	await screen.getByRole('option', { name: /Las Palmas de Gran Canaria/ }).click();

	await expect.poll(() => projectStore.config.region.osm_id).toBe(6543210);
	expect(projectStore.config.region.kind).toBe('place');
	// Resolved through the pinned lookup, and the country comes back with it.
	expect(projectStore.config.country?.code).toBe('ES');
});

test('a buffer change does not go back to the geocoder', async () => {
	routePost();
	projectStore.config.region = {
		kind: 'place',
		query: 'Las Palmas',
		osm_type: 'relation',
		osm_id: 6543210,
		buffer_m: 1600
	};
	const screen = await mount();

	await expect.poll(() => callsTo('/api/v1/regions/preview')).toBeGreaterThan(0);
	const resolvesBefore = callsTo('/api/v1/regions/place/resolve');

	const buffer = screen.getByRole('spinbutton');
	await buffer.fill('800');
	// Typing is not a choice; leaving the field is — the control commits on blur.
	(buffer.element() as HTMLElement).blur();

	await expect.poll(() => projectStore.config.region.buffer_m).toBe(800);
	// The pin and the query are unchanged, so nothing about the boundary needs
	// re-deciding — only the halo around it.
	expect(callsTo('/api/v1/regions/place/resolve')).toBe(resolvesBefore);
});

test('a place still being looked up is waited for before all is said to be saved', async () => {
	let answer: (value: unknown) => void = () => {};
	routePost({ resolve: new Promise((resolve) => (answer = resolve)) });
	const screen = await mount();
	await screen.getByPlaceholder(/search for a city/i).fill('las palmas');
	await screen.getByRole('option', { name: /Las Palmas de Gran Canaria/ }).click();
	await expect.poll(() => callsTo('/api/v1/regions/place/resolve')).toBe(1);

	let done = false;
	const saved = projectStore.saved().then(() => (done = true));
	await new Promise((resolve) => setTimeout(resolve, 50));
	expect(done).toBe(false);
	answer({
		data: summary({ osm_type: 'relation', osm_id: 6543210, region: { kind: 'place' } }),
		error: undefined
	});
	await saved;
	expect(projectStore.config.region.osm_id).toBe(6543210);
});

test('a failed apply leaves the saved region alone', async () => {
	routePost({
		resolve: {
			data: undefined,
			error: { detail: 'Nominatim found no match' },
			response: { status: 400 }
		}
	});
	projectStore.config.region = { kind: 'bounds', bbox: [0, 0, 1, 1] };
	const screen = await mount();

	await screen.getByPlaceholder(/search for a city/i).fill('las palmas');
	await screen.getByRole('option', { name: /Las Palmas de Gran Canaria/ }).click();

	await expect.element(screen.getByText(/nominatim found no match/i)).toBeInTheDocument();
	expect(projectStore.config.region.kind).toBe('bounds');
});

test('Restore puts back the pinned place that was applied before', async () => {
	// The plan's named case, and the one with a trap: restoring a place goes back
	// through the geocoder, so the pin has to survive the round trip. A `bounds`
	// region would never exercise that path.
	const TURIN = {
		display_name: 'Torino, Piemonte, Italia',
		osm_type: 'relation',
		osm_id: 999,
		country_code: 'IT',
		place_type: 'administrative',
		area_sqkm: 130
	};
	post.mockImplementation((path: string, init?: { body?: Record<string, unknown> }) => {
		if (path === '/api/v1/regions/place/search') {
			const q = String(init?.body?.query ?? '');
			return Promise.resolve({
				data: { candidates: q.includes('tor') ? [TURIN] : [CANDIDATE], filtered_out: 0 },
				error: undefined
			});
		}
		if (path === '/api/v1/regions/place/resolve') {
			const osmId = init?.body?.osm_id as number;
			const place = osmId === TURIN.osm_id ? TURIN : CANDIDATE;
			return Promise.resolve({
				data: summary({
					osm_type: 'relation',
					osm_id: osmId,
					region: {
						kind: 'place',
						query: place.display_name,
						country_code: place.country_code,
						osm_type: 'relation',
						osm_id: osmId,
						buffer_m: init?.body?.buffer_m ?? 1600
					}
				}),
				error: undefined
			});
		}
		return Promise.resolve({ data: summary(), error: undefined });
	});
	projectStore.config.region = {
		kind: 'place',
		query: TURIN.display_name,
		country_code: 'IT',
		osm_type: 'relation',
		osm_id: TURIN.osm_id,
		buffer_m: 1600
	};
	projectStore.config.country = { code: 'IT' };
	const screen = await mount();

	await screen.getByPlaceholder(/search for a city/i).fill('las palmas');
	await screen.getByRole('option', { name: /Las Palmas de Gran Canaria/ }).click();
	await expect.poll(() => projectStore.config.region.osm_id).toBe(CANDIDATE.osm_id);
	expect(projectStore.config.country?.code).toBe('ES');

	await screen.getByRole('button', { name: /restore/i }).click();

	await expect.poll(() => projectStore.config.region.osm_id).toBe(TURIN.osm_id);
	expect(projectStore.config.region.kind).toBe('place');
	// The apply announced "Project country is now ES"; undoing it has to undo that
	// too, or the toast stays true after the thing that caused it is gone.
	expect(projectStore.config.country?.code).toBe('IT');
});

test('a fresh project offers nothing to restore, even after its first apply', async () => {
	routePost();
	const screen = await mount();

	// `{kind:'place'}` with no query is what a new project starts with. Applying
	// the FIRST region is what would arm Restore, and replaying that bare region
	// would POST an empty query — so the offer must not appear even then.
	await screen.getByPlaceholder(/search for a city/i).fill('las palmas');
	await screen.getByRole('option', { name: /Las Palmas de Gran Canaria/ }).click();
	await expect.poll(() => projectStore.config.region.osm_id).toBe(6543210);

	await expect.element(screen.getByRole('button', { name: /restore/i })).not.toBeInTheDocument();
});

test('a failed Restore keeps the offer, so the way back is not lost', async () => {
	// Clearing the offer up front made one transient geocoder failure the thing
	// that destroyed the only route back to the previous study area.
	let resolveFails = false;
	post.mockImplementation((path: string, init?: { body?: Record<string, unknown> }) => {
		if (path === '/api/v1/regions/place/search') {
			return Promise.resolve({
				data: { candidates: [CANDIDATE], filtered_out: 0 },
				error: undefined
			});
		}
		if (path === '/api/v1/regions/place/resolve') {
			if (resolveFails) {
				return Promise.resolve({
					data: undefined,
					error: { detail: 'Nominatim unreachable' },
					response: { status: 503 }
				});
			}
			return Promise.resolve({
				data: summary({
					osm_type: 'relation',
					osm_id: init?.body?.osm_id as number,
					region: {
						kind: 'place',
						query: CANDIDATE.display_name,
						country_code: 'ES',
						osm_type: 'relation',
						osm_id: init?.body?.osm_id as number,
						buffer_m: 1600
					}
				}),
				error: undefined
			});
		}
		return Promise.resolve({ data: summary(), error: undefined });
	});
	projectStore.config.region = {
		kind: 'place',
		query: 'Torino, Piemonte, Italia',
		osm_type: 'relation',
		osm_id: 999,
		buffer_m: 1600
	};
	const screen = await mount();

	await screen.getByPlaceholder(/search for a city/i).fill('las palmas');
	await screen.getByRole('option', { name: /Las Palmas de Gran Canaria/ }).click();
	await expect.poll(() => projectStore.config.region.osm_id).toBe(CANDIDATE.osm_id);

	resolveFails = true;
	await screen.getByRole('button', { name: /restore/i }).click();
	await expect.element(screen.getByText(/nominatim unreachable/i)).toBeInTheDocument();

	// Still offered, because the previous region is still the one to go back to.
	await expect.element(screen.getByRole('button', { name: /restore/i })).toBeInTheDocument();
});

test('Re-select the place sends focus to the search field', async () => {
	// The not-pinned state's only affordance. It focuses an id, so the id has to
	// resolve — when it did not, the control was inert and nothing said so.
	routePost();
	projectStore.config.region = { kind: 'place', query: 'Las Palmas' };
	const screen = await mount();

	await expect.poll(() => callsTo('/api/v1/regions/preview')).toBeGreaterThan(0);
	await screen.getByRole('button', { name: /re-select the place/i }).click();

	const field = screen.getByPlaceholder(/search for a city/i);
	await expect.poll(() => document.activeElement).toBe(field.element());
});

test('an apply superseded mid-flight does not overwrite the newer one', async () => {
	// While an apply is in flight every other control disables itself, so the one
	// gesture that stays open is searching again — which is exactly what a user
	// does when a slow geocoder makes them doubt the first pick. The token is what
	// keeps the abandoned resolve from landing on top of the newer one.
	const PROVINCE = {
		display_name: 'Las Palmas, Canarias, España',
		osm_type: 'relation',
		osm_id: 111,
		country_code: 'ES',
		place_type: 'province',
		area_sqkm: 4065
	};
	let releaseFirst: (value: unknown) => void = () => {};
	const held = new Promise((resolve) => (releaseFirst = resolve));
	post.mockImplementation((path: string, init?: { body?: Record<string, unknown> }) => {
		if (path === '/api/v1/regions/place/search') {
			const q = String(init?.body?.query ?? '');
			return Promise.resolve({
				data: {
					candidates: q.includes('gran') ? [CANDIDATE] : [PROVINCE],
					filtered_out: 0
				},
				error: undefined
			});
		}
		if (path === '/api/v1/regions/place/resolve') {
			const osmId = init?.body?.osm_id as number;
			const body = {
				data: summary({
					osm_type: 'relation',
					osm_id: osmId,
					region: {
						kind: 'place',
						query: CANDIDATE.display_name,
						osm_type: 'relation',
						osm_id: osmId,
						buffer_m: 1600
					}
				}),
				error: undefined
			};
			return osmId === PROVINCE.osm_id ? held.then(() => body) : Promise.resolve(body);
		}
		return Promise.resolve({ data: summary(), error: undefined });
	});
	const screen = await mount();

	const field = screen.getByPlaceholder(/search for a city/i);
	await field.fill('las palmas');
	await screen.getByRole('option', { name: /Las Palmas Canarias/ }).click();

	// Its resolve is still hanging; search again and take a different place.
	await field.fill('gran canaria');
	await screen.getByRole('option', { name: /Las Palmas de Gran Canaria/ }).click();
	await expect.poll(() => projectStore.config.region.osm_id).toBe(CANDIDATE.osm_id);

	// The abandoned resolve lands LAST and must be dropped, not written.
	releaseFirst(null);
	await new Promise((r) => setTimeout(r, 80));
	expect(projectStore.config.region.osm_id).toBe(CANDIDATE.osm_id);
});

test('Re-check re-validates the saved region', async () => {
	routePost();
	projectStore.config.region = { kind: 'file', path: '/uploads/boundary.gpkg' };
	// `staleTime: Infinity` by DEFAULT, so only the explicit `staleTime: 0` on the
	// re-check's own fetch can reach the backend. Under the client default of 0
	// this test passes whether that line is there or not.
	const screen = await mount({ staleTime: Infinity });

	await expect.poll(() => callsTo('/api/v1/regions/preview')).toBeGreaterThan(0);
	const before = callsTo('/api/v1/regions/preview');

	await screen.getByRole('button', { name: /re-check/i }).click();

	// A file's bytes can change at the same path, so the check must reach the
	// backend rather than answer from the query cache.
	await expect.poll(() => callsTo('/api/v1/regions/preview')).toBeGreaterThan(before);
	// It re-applies what is already current, so there is nothing to restore.
	await expect.element(screen.getByRole('button', { name: /restore/i })).not.toBeInTheDocument();
});

test('the grid ceiling is checked at the project grain, not the API default', async () => {
	// The plain preview never sends a grid_size_m, so its `grid_cell_warning`
	// always describes the 100 m default. A project on a 30 m fishnet would be
	// told it is fine while data preparation refuses the run.
	post.mockImplementation((path: string, init?: { body?: Record<string, unknown> }) => {
		if (path !== '/api/v1/regions/preview') {
			return Promise.resolve({ data: { candidates: [], filtered_out: 0 }, error: undefined });
		}
		const grain = init?.body?.grid_size_m;
		return Promise.resolve({
			data: summary({
				kind: 'bounds',
				grid_cell_warning:
					grain === 30 ? 'a 30 m aggregation grid on this region would retain too many cells' : null
			}),
			error: undefined
		});
	});
	projectStore.config.aggregation = { method: 'metric_regular', grid_size_m: 30 };
	projectStore.config.region = { kind: 'bounds', bbox: [0, 0, 1, 1] };
	const screen = await mount();

	await expect
		.poll(() =>
			post.mock.calls.some(
				(call) =>
					call[0] === '/api/v1/regions/preview' &&
					(call[1] as { body?: Record<string, unknown> })?.body?.grid_size_m === 30
			)
		)
		.toBe(true);
	await expect.element(screen.getByText(/too many grid cells/i)).toBeInTheDocument();
});

test('an unconfigured grid is the canonical grid, checked at its default cell size', async () => {
	// `defaultProjectDraft()` seeds no aggregation section, so a draft created
	// outside `create()` reaches this page without one. The run uses the backend
	// default, the canonical grid at its default lattice (ADR 0021), so the cell
	// estimate is asked for that grain.
	projectStore.config.region = { kind: 'bounds', bbox: [0, 0, 1, 1] };
	await mount();
	await expect
		.poll(() =>
			post.mock.calls.some(
				(call) =>
					call[0] === '/api/v1/regions/preview' &&
					(call[1] as { body?: Record<string, unknown> })?.body?.grid_size_m === 100
			)
		)
		.toBe(true);
});

test("legacy GHSCI's grid has no cell ceiling to check", async () => {
	// It streams the raster's pixels: the materialisation ceiling does not apply,
	// so no cell estimate is requested.
	projectStore.config.aggregation = { method: 'legacy_grid' };
	projectStore.config.region = { kind: 'bounds', bbox: [0, 0, 1, 1] };
	await mount();
	await new Promise((resolve) => setTimeout(resolve, 400));
	const estimates = post.mock.calls.filter(
		(call) => (call[1] as { body?: Record<string, unknown> } | undefined)?.body?.grid_size_m
	);
	expect(estimates).toEqual([]);
});

test('the ceiling warning links to Aggregation from anywhere in the settings tree', async () => {
	// A bare `settings/aggregation` resolves against the CURRENT directory, so the
	// warning's only affordance 404s at /projects/<id>/settings/settings/aggregation.
	post.mockImplementation((path: string, init?: { body?: Record<string, unknown> }) => {
		if (path !== '/api/v1/regions/preview') {
			return Promise.resolve({ data: { candidates: [], filtered_out: 0 }, error: undefined });
		}
		return Promise.resolve({
			data: summary({
				kind: 'bounds',
				grid_cell_warning: init?.body?.grid_size_m ? 'too many cells' : null
			}),
			error: undefined
		});
	});
	projectStore.config.aggregation = { method: 'canonical' };
	projectStore.config.region = { kind: 'bounds', bbox: [0, 0, 1, 1] };
	const screen = await mount();

	const link = screen.getByRole('link', { name: /open aggregation/i });
	await expect.element(link).toBeInTheDocument();
	expect((link.element() as HTMLAnchorElement).getAttribute('href')).toBe(
		'/projects/p-test/settings/aggregation'
	);
});

test('a failed ceiling check says so rather than reading as an all-clear', async () => {
	post.mockImplementation((path: string, init?: { body?: Record<string, unknown> }) => {
		if (path !== '/api/v1/regions/preview') {
			return Promise.resolve({ data: { candidates: [], filtered_out: 0 }, error: undefined });
		}
		// The geometry-free estimate fails; the plain preview still renders the map.
		return init?.body?.grid_size_m
			? Promise.resolve({ data: undefined, error: { detail: 'boom' } })
			: Promise.resolve({ data: summary({ kind: 'bounds' }), error: undefined });
	});
	projectStore.config.aggregation = { method: 'canonical' };
	projectStore.config.region = { kind: 'bounds', bbox: [0, 0, 1, 1] };
	const screen = await mount();

	await expect.element(screen.getByText(/cell count not checked/i)).toBeInTheDocument();
});

test('the map projection is set here, before any study area exists', async () => {
	// General no longer has it: this page is the only form that sets metric_crs.
	routePost();
	projectStore.config.metric_crs = { id: 'EPSG:5635' };
	const screen = await mount();
	await expect
		.element(screen.getByRole('textbox', { name: 'Map projection' }))
		.toHaveValue('EPSG:5635');
	projectStore.config.metric_crs = null;
});
