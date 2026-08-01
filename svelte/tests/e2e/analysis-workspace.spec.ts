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
		const railBox = await rail.boundingBox();
		const mapBox = await page.locator('.maplibregl-map').boundingBox();
		expect(railBox, 'the analysis rail should be laid out').not.toBeNull();
		expect(mapBox, 'the map should be laid out').not.toBeNull();

		// The rail is a fixed 320px column; if Tailwind drops its width utility it
		// grows to fit ~30 indicator names instead, which is how this broke.
		expect(railBox!.width).toBeLessThanOrEqual(360);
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

	test('all three rail sections are reachable without scrolling past one', async ({
		page,
		project
	}) => {
		// This one earned its place immediately: it FAILED against the layout it was
		// written for. "Summary statistics" was open and uncapped (~520px of KPI,
		// export and distribution), so "Map layers" sat at y=908 in a 672px rail —
		// exactly the "present but only reachable by scrolling the whole catalog"
		// problem the collapsible structure was meant to end. Both open sections cap
		// their body now.
		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);

		// The sections are registry entries rendered as ui/collapsible triggers now,
		// not hand-written <summary> elements. Retargeting to the trigger is the
		// signal the extraction preserved behaviour — the assertion is unchanged.
		for (const name of ['Indicator catalog', 'Summary statistics', 'Map layers']) {
			await expect(
				page.locator('[data-slot="collapsible-trigger"]').filter({ hasText: name })
			).toBeInViewport();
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

		await page
			.locator('[data-slot="collapsible-trigger"]')
			.filter({ hasText: 'Map layers' })
			.click();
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

	test('selecting an indicator from the catalog drives the readout', async ({ page, project }) => {
		// The catalog IS the selector — there is no separate picker any more, so the
		// highlighted row and what the workspace reports must not disagree.
		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);

		await page.getByTestId('indicator-search').fill('density');
		const row = page.getByTestId('indicator-catalog').getByRole('button').first();
		await expect(row).toBeVisible();
		await row.click();

		// Assert the SELECTION state rather than the readout's text: the title is the
		// metric-FAMILY label, which is not always the row's own words. `aria-current`
		// is what the list uses to mark the painted metric, so this cannot pass while
		// the map shows something else.
		await expect(row).toHaveAttribute('aria-current', 'true');
		await expect(page.getByTestId('metric-readout-title')).toBeVisible();
	});

	test('the primary action is never a dead button', async ({ page, project }) => {
		// It was. `current` offered "Re-run analysis" while the reconciler declines to
		// launch anything in that state (`_NO_LAUNCH_STATUS`), and the workspace threw
		// the reply away — so the click did nothing at all, silently.
		//
		// `current` means the CONFIG is unchanged, not that upstream OSM/GTFS/population
		// data is; the honest action there is a forced re-fetch. Assert the label
		// matches what the state can actually do. Deliberately NOT clicked — this
		// fixture's project is real, and a refresh is a ~15-minute job.
		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);

		const state = await page.evaluate(async (id) => {
			const r = await fetch(`/api/v1/projects/${id}/analysis/state`);
			return (await r.json()).overall_status as string;
		}, project.id);

		const expected: Record<string, RegExp> = {
			current: /^Refresh sources$/,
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
