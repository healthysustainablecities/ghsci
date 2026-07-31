import { test, expect, collectConsoleErrors, waitForMapReady } from './fixtures';

// Every assertion here corresponds to a defect that shipped past svelte-check,
// eslint, `npm run build` and 383 component tests, and was found only by opening
// the app. The component tier stubs the map and never produces real CSS, so it is
// structurally blind to all of them.
//
// NOT yet covered, and worth adding: driving the rail's collapsible sections
// (toggling a layer to prove the result/input surfaces coexist, selecting a metric
// to prove the painted surface follows the list). Those interactions were written
// and did not run green — the layer toggle and catalog rows are inside capped,
// scrollable `<details>`, so they need scroll-into-view handling this tier does not
// have yet. Left out rather than committed red: a suite people ignore guards
// nothing.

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
});
