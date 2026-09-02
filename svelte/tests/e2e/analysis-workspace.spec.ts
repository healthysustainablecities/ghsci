import {
	test,
	expect,
	collectConsoleErrors,
	suppressOnboarding,
	waitForMapReady
} from './fixtures';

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

// `driver-active-element` is NOT a reliable "the current step is here" marker:
// the steps that wait for the rail to re-render take a code path that never
// clears it from the previous target, so two elements can carry it indefinitely.
// The step's own progress counter is the honest signal, and it is also the one
// that catches a step being SKIPPED — which is the defect class this guards.
const ACTIVE_ELEMENT = '.driver-active-element';
// driver falls back to this when a step names no element it can resolve.
const DUMMY_ELEMENT = '#driver-dummy-element';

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
		if (!label) throw new Error(`No primary-action contract for overall_status='${state}'`);

		const action = page.getByRole('button', { name: label });
		await expect(action).toBeVisible();
		await expect(action).toBeEnabled();
	});

	test('the page tour highlights a real element at every step', async ({ page, project }) => {
		// THE regression this tier exists for here. The tour's third step targeted
		// `[data-tour="analysis-run"]`, and the run control moved into the workflow
		// bar and took that anchor with it. The tour's own "skip what is missing"
		// filter then turned a broken step into an invisible one: it advertised
		// three steps and silently walked two, for a day, past svelte-check, eslint,
		// the build and the whole component suite. Nothing that stubs the DOM can
		// see it, because the defect IS the DOM.
		await suppressOnboarding(page);
		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);

		await page.getByRole('button', { name: 'Help' }).click();
		await page.getByRole('menuitem', { name: /tour/i }).click();

		const popover = page.locator('.driver-popover');
		await expect(popover).toBeVisible();
		// driver renders the count itself, so this reads the tour's own claim about
		// its length rather than a number this test hardcodes.
		const progress = await page.locator('.driver-popover-progress-text').textContent();
		const total = Number(progress?.match(/of (\d+)/)?.[1]);
		// A project with results gets the full reading tour. Bounded rather than
		// pinned to an exact number so adding a step is not a test failure, but a
		// tour that has quietly collapsed to one or two steps is.
		expect(total, 'the reading tour should have several steps').toBeGreaterThanOrEqual(4);

		const titles: string[] = [];

		for (let step = 1; step <= total; step++) {
			// Wait on the tour's OWN idea of where it is, rather than counting clicks.
			// Steps transition through a requestAnimationFrame and two of them wait on
			// the rail re-rendering, so a blind click loop outruns the popover and
			// lands on a button that has already been re-rendered underneath it.
			await expect(page.locator('.driver-popover-progress-text')).toHaveText(`${step} of ${total}`);

			// A step whose anchor no longer resolves gets a dummy element and a
			// popover floating in the middle of the screen, attached to nothing.
			await expect(page.locator(DUMMY_ELEMENT), `step ${step} resolves a real anchor`).toHaveCount(
				0
			);

			// The whole point: what is lit up is actually on screen and laid out.
			const highlighted = page.locator(ACTIVE_ELEMENT).first();
			await expect(highlighted, `step ${step} highlights an element`).toBeVisible();
			const box = await highlighted.boundingBox();
			expect(box, `step ${step} highlights a laid-out element`).not.toBeNull();
			expect(box!.width * box!.height, `step ${step} highlights a visible box`).toBeGreaterThan(0);

			// `disableActiveInteraction` is what stops a click reaching the control
			// under the spotlight — which on the run step would be the Run button, in
			// a tour whose copy promises nothing runs until you ask.
			await expect(highlighted, `step ${step} is not interactive`).toHaveClass(
				/driver-no-interaction/
			);

			// The Input layers step drives the rail through `analysisPanels.reveal`.
			// If that id ever stops matching the registry the rail silently stays on
			// whichever panel was already open, and the copy describes the wrong one.
			const title = await popover.locator('.driver-popover-title').textContent();
			titles.push(title ?? '');
			if (title?.match(/input layers/i)) {
				await expect(page.getByRole('tabpanel')).toHaveAttribute('aria-label', 'Input layers');
			}

			await page.locator('.driver-popover-next-btn').click();
		}

		// Every step was actually visited and said something of its own — the loop
		// ran `total` times rather than falling through, and no two steps repeat.
		expect(titles).toHaveLength(total);
		expect(titles.filter((t) => t.trim() !== '')).toHaveLength(total);
		expect(new Set(titles).size, 'each step has its own heading').toBe(total);

		// Done on the last step tears the whole thing down — no orphaned overlay
		// left painting over the workspace.
		await expect(popover).toHaveCount(0);
		await expect(page.locator('.driver-overlay')).toHaveCount(0);
	});

	test('the tour starts no work and hands the rail back as it found it', async ({
		page,
		project
	}) => {
		// The tour drives the rail — it opens panels to explain them, via the same
		// `analysisPanels.reveal` a click on a tool icon uses, which PERSISTS. So an
		// explanation of the Input layers panel would quietly become the user's new
		// default panel, on a workspace they had left showing something else.
		//
		// Escape rather than walking to Done: abandoning a tour halfway is the case
		// where forgetting to restore is easiest, and Done is already covered above.
		const mutations: string[] = [];
		await page.route('**/api/v1/**', async (route, request) => {
			if (request.method() !== 'GET') mutations.push(`${request.method()} ${request.url()}`);
			await route.continue();
		});

		await suppressOnboarding(page);
		await page.goto(`/projects/${project.id}/analysis`);
		await waitForMapReady(page);

		// Put the rail somewhere non-default first, so "restored" means something
		// more than "happens to match the defaults".
		await page.getByRole('tab', { name: 'City summary' }).click();
		await expect(page.getByRole('tabpanel')).toHaveAttribute('aria-label', 'City summary');
		const railBefore = await page.evaluate(() => localStorage.getItem('ghsci_analysis_panels'));

		await page.getByRole('button', { name: 'Help' }).click();
		await page.getByRole('menuitem', { name: /tour/i }).click();
		await expect(page.locator('.driver-popover')).toBeVisible();

		// Far enough in to have driven the rail onto a different panel.
		await page.locator('.driver-popover-next-btn').click();
		await page.locator('.driver-popover-next-btn').click();
		await expect(page.locator('.driver-popover-progress-text')).toHaveText(/^3 of /);

		await page.keyboard.press('Escape');
		await expect(page.locator('.driver-popover')).toHaveCount(0);
		await expect(page.locator('.driver-overlay')).toHaveCount(0);

		await expect
			.poll(() => page.evaluate(() => localStorage.getItem('ghsci_analysis_panels')))
			.toBe(railBefore);
		await expect(page.getByRole('tabpanel')).toHaveAttribute('aria-label', 'City summary');

		const runs = mutations.filter((m) => /\/(apply|analysis\/run|indicators\/run)/.test(m));
		expect(runs, 'a tour must never launch a run').toEqual([]);
	});

	test('the workflow inspector closes from both of its buttons', async ({ page, project }) => {
		// Regression, and it survived one wrong fix: closing wrote the panel-less URL
		// with shallow routing's `replaceState`, which updates the address bar and
		// `page.state` but NOT `page.url` — the value the open/closed derivation reads.
		// The bar said the panel was gone and the panel stayed put, so Hide details,
		// the ✕ and Escape (one handler between them) all read as dead. Only a real
		// browser shows it: the component tier stubs `$app/navigation` and its
		// `page.url` is a stand-in that no navigation drives.
		const inspector = page.getByTestId('workflow-inspector');

		// A DEEP-LINKED panel — what the project overview's "Inspect the failure"
		// link opens. No history entry of our own, so closing cannot lean on Back.
		await page.goto(`/projects/${project.id}/analysis?panel=workflow`);
		await expect(inspector).toBeVisible();
		await page.getByRole('button', { name: 'Close workflow details' }).click();
		await expect(inspector).toBeHidden();
		await expect(page).toHaveURL(/analysis(?!.*panel=workflow)/);

		// And a LOCALLY opened one, closed from the bar that opened it.
		await page.getByRole('button', { name: 'Details' }).click();
		await expect(inspector).toBeVisible();
		await page.getByRole('button', { name: 'Hide details' }).click();
		await expect(inspector).toBeHidden();
	});
});
