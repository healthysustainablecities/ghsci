import { test, expect, collectConsoleErrors, waitForMapReady } from './fixtures';

// Every assertion here corresponds to a defect that shipped past svelte-check,
// eslint, `npm run build` and 383 component tests, and was found only by opening
// the app. The component tier stubs the map and never produces real CSS, so it is
// structurally blind to all of them.
//
// STILL MISSING, and known: driving the rail's controls — toggling a layer to
// prove the result and input surfaces coexist, clicking a catalog row to prove
// the readout follows the selection. Both were written and neither runs green.
// The workspace polls run state, so the rail re-renders on a timer and
// Playwright's actionability check never settles; `force` gets the click through
// but the assertions then read stale state. The fix is a test seam that exposes
// selection without depending on a quiet DOM — not more waiting. Left out rather
// than committed red.

test.describe('Analysis workspace', () => {
	test('the map is the dominant surface, and it paints', async ({ page, project }) => {
		// THE regression: Tailwind v4's automatic source detection treats `[` and `]`
		// as glob syntax and silently skipped `routes/projects/[project_id]/**`, so
		// no class used only there was ever emitted. The rail lost its width, was
		// sized by its content instead, and squeezed the map to ZERO pixels.
		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);

		const rail = page.getByRole('complementary', { name: 'Analysis panel' });
		const palette = page.getByRole('tablist', { name: 'Analysis tools' });
		const railBox = await rail.boundingBox();
		const paletteBox = await palette.boundingBox();
		const mapBox = await page.locator('.maplibregl-map').boundingBox();
		expect(railBox, 'the analysis rail should be laid out').not.toBeNull();
		expect(paletteBox, 'the tool palette should be laid out').not.toBeNull();
		expect(mapBox, 'the map should be laid out').not.toBeNull();

		// The rail is now TWO fixed columns — a `sm:w-12` tool palette beside a
		// `sm:w-80` panel — so its total is ~369px, not the single 320px column this
		// test was written against. Both parts are asserted rather than one looser
		// bound: the defect is a width utility going missing, and then the offending
		// column is sized by its content (~30 indicator names). A single "≤ 380"
		// would still pass if the palette collapsed and the panel doubled.
		expect(paletteBox!.width, 'the tool palette is a fixed narrow strip').toBeLessThanOrEqual(60);
		expect(
			railBox!.width - paletteBox!.width,
			'the panel column is a fixed 320px, not sized by its content'
		).toBeLessThanOrEqual(330);
		// The map takes the rest — the whole point of folding the right column in.
		expect(mapBox!.width).toBeGreaterThan(railBox!.width * 2);
	});

	test('opening the workspace starts no work', async ({ page, project }) => {
		// Opening /explore used to fire POST /apply from a mount effect, so "show me
		// the map" silently began a ~15-minute job. Per RFC 9110 §9.2.1 a navigation
		// is a safe, read-only request. The component tier asserts this against a
		// mocked client; this asserts it against the wire.
		const mutations: string[] = [];
		await page.route('**/api/v1/**', async (route, request) => {
			if (request.method() !== 'GET') mutations.push(`${request.method()} ${request.url()}`);
			await route.continue();
		});

		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);
		await page.waitForTimeout(2000);

		// PUT /draft is the config autosave and may fire from the store; a RUN must not.
		const runs = mutations.filter((m) => /\/(apply|analysis\/run|indicators\/run)/.test(m));
		expect(runs, 'navigating must never launch a run').toEqual([]);
	});

	test('the page loads with no console errors or CSP violations', async ({ page, project }) => {
		// svelte-maplibre-gl fetched maplibre's stylesheet from unpkg on every load
		// because its "is it already linked?" guard cannot see a bundled import; the
		// CSP then blocked it. Nothing in the other tiers looks at the console.
		const errors = collectConsoleErrors(page);
		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);
		expect(errors).toEqual([]);
	});

	test('navigating from the project map does not register the region source twice', async ({
		page,
		project
	}) => {
		// A fixed-id GeoJSON source could survive a rapid route teardown while its
		// replacement mounted. The old wrapper then ran both queued registrations and
		// MapLibre threw `Source "region" already exists`.
		// It happened again, differently, and this caught it: the draft-region preview
		// fallback in AoiLayer resolves from a warm cache on the FIRST frame, so it
		// raced ManifestLayers' own AoiLayer for the same fixed `region` id. The
		// fallback now uses `region-preview`.
		//
		// Located by HREF, not by role+name: the project map's link into the workspace
		// is labelled from the analysis state ("Open analysis" / "Explore results" /
		// "Inspect workflow" / …), so any single accessible name only matches a project
		// in one state. This test previously clicked a `Sections` navigation that no
		// longer exists, and timed out instead of guarding anything.
		const errors = collectConsoleErrors(page);
		await page.goto(`/projects/${project.id}`);
		await expect(page.locator('.maplibregl-canvas')).toBeAttached();
		await page.locator(`a[href="/projects/${project.id}/analysis"]`).first().click();
		await waitForMapReady(page);
		await page.waitForTimeout(500);

		expect(errors.filter((error) => /Source "region" already exists/i.test(error))).toEqual([]);
	});

	test('all three rail tools are reachable without scrolling', async ({ page, project }) => {
		// The tool palette shows one contextual panel at a time, so no tool can be
		// pushed below a stack of expanded fixed sections.
		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);

		for (const name of ['Map values', 'City summary', 'Input layers']) {
			await expect(page.getByRole('tab', { name })).toBeInViewport();
		}
	});

	test('an input layer overlays the indicator surface in one map', async ({ page, project }) => {
		// The result surface and the manifest layer both claimed `grid_cell:fill` —
		// grid_cell is both an input layer and the usual result grain — so MapLibre
		// threw "Layer already exists" and one of the two silently failed to render.
		// Switching an input on while a result is painted is that collision.
		const errors = collectConsoleErrors(page);
		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);

		await page.getByRole('tab', { name: 'Input layers' }).click();
		const toggle = page.getByRole('checkbox').first();
		await expect(toggle).toBeVisible();
		await toggle.check();
		await expect(toggle).toBeChecked();
		// Give MapLibre a beat to add the layer and throw if the ids clash.
		await page.waitForTimeout(1500);

		expect(
			errors.filter((e) => /already exists|Cannot remove non-existing/i.test(e)),
			'result and input layers must not collide on MapLibre ids'
		).toEqual([]);
	});

	test('selecting an indicator from the compact selector drives the map', async ({
		page,
		project
	}) => {
		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);

		await page.getByRole('button', { name: 'Select indicator' }).click();
		await page.getByTestId('indicator-search').fill('density');
		const row = page.getByRole('option').first();
		await expect(row).toBeVisible();
		await row.click();

		await expect(page.getByRole('button', { name: 'Select indicator' })).not.toHaveText(
			/No indicators/
		);
		// Wait on the panel's OWN busy flag, not on a fixed timeout. The chart renders
		// from the values response, and a sample_point metric can carry a quarter of a
		// million of them — whether that lands inside an arbitrary wait depends on the
		// fixture project, so this raced and failed on whichever project happened to be
		// first in the list.
		await expect(page.getByTestId('distribution-panel')).toHaveAttribute('aria-busy', 'false', {
			timeout: 60000
		});
		await expect(page.getByRole('img', { name: 'Value distribution' })).toBeVisible();
	});

	test('the map reveals during a rebuild, with nothing built yet', async ({ page, project }) => {
		// THE deadlock. Once the map stopped being one branch of an `{#if}` and became
		// the page's shell, it mounts during data preparation too — when the manifest
		// carries no layers and the region query is disabled. MapCamera lifts its
		// curtain on a successful fit OR on `!loading` with no bounds, and on NEITHER
		// when loading is true with nothing to frame. Reading `loading` off a disabled
		// query's `isPending` (true for ever) therefore left an opaque spinner over the
		// map for the whole rebuild — trading one full-surface progress screen for
		// another.
		//
		// Only this tier can see it: the component tests stub the map, so they have no
		// curtain and no MapCamera at all.
		await page.route(
			(url) => /\/api\/v1\/projects\/[^/]+\/layers$/.test(url.pathname),
			async (route) => {
				const response = await route.fetch();
				const body = await response.json();
				await route.fulfill({
					json: {
						...body,
						layers: [],
						has_data: false,
						pipeline_running: true,
						data_state: 'running'
					}
				});
			}
		);

		await page.goto(`/projects/${project.id}/analysis`);

		// Reveals — i.e. does not hang. This is the assertion that fails without the
		// `regionLoading` fix, and it fails by TIMING OUT on a spinner.
		await waitForMapReady(page);
		await expect(page.getByText(/building input layers/i)).toHaveCount(0);
	});

	test('a compute in flight withholds the output, never the map', async ({ page, project }) => {
		await page.route(
			(url) => /\/api\/v1\/projects\/[^/]+\/analysis\/state$/.test(url.pathname),
			async (route) => {
				const response = await route.fetch();
				const body = await response.json();
				await route.fulfill({
					json: {
						...body,
						indicators: { ...body.indicators, status: 'running' },
						results: { ...body.results, status: 'running' },
						overall_status: 'running'
					}
				});
			}
		);

		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);

		// The map remains mounted, but its compact selector cannot expose an
		// in-flight mixed generation. Progress is already visible in the workflow bar.
		await expect(page.getByRole('button', { name: 'Select indicator' })).toBeDisabled();
	});

	test('the primary action is never a dead button', async ({ page, project }) => {
		// It was. `current` offered "Re-run analysis" while the reconciler declines to
		// launch anything in that state (`_NO_LAUNCH_STATUS`), and the workspace threw
		// the reply away — so the click did nothing at all, silently.
		//
		// `current` means the CONFIG is unchanged, not that upstream OSM/GTFS/population
		// data is; the complete re-run therefore performs a forced re-fetch. Assert the label
		// matches what the state can actually do. Deliberately NOT clicked — this
		// fixture's project is real, and a refresh is a ~15-minute job.
		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);

		const state = await page.evaluate(async (id) => {
			const r = await fetch(`/api/v1/projects/${id}/analysis/state`);
			return (await r.json()).overall_status as string;
		}, project.id);

		const expected: Record<string, RegExp> = {
			current: /^Re-run workflow$/,
			stale: /^Update analysis$/,
			missing: /^Run analysis$/,
			failed: /^Run again$/
		};
		const label = expected[state];
		test.skip(!label, `no primary-action contract for overall_status='${state}'`);

		const action = page.getByRole('button', { name: label });
		await expect(action).toBeVisible();
		await expect(action).toBeEnabled();
	});
});
