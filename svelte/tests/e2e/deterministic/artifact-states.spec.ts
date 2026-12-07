import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	GRID_FIXTURE,
	installArtifactFixture,
	UNBAKED_METRIC
} from './artifact-fixtures';
import type { Page } from '@playwright/test';
import { expect, expectNoViolations, test } from './fixtures';

for (const [name, scenario] of Object.entries(ARTIFACT_SCENARIOS)) {
	test(`${name}: renders a stable project state`, async ({ page }) => {
		await installArtifactFixture(page, scenario);
		await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);

		const card = page.getByRole('article', { name: 'Deterministic City' });
		await expect(card.getByText(scenario.expectedState)).toBeVisible();
		await expect(page.getByRole('heading', { name: 'Deterministic City' })).toBeVisible();
		await expect(page.locator('[data-role="next-action"]')).toHaveCount(1);
		// Whole-city results alone are read on the Overview, not the map.
		const city = scenario.hasComputedResults === true && !scenario.hasRenderableResults;
		await expect(page.getByRole('heading', { name: 'City summary' })).toHaveCount(city ? 1 : 0);

		await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
		// Zero-capability states have only negative locator assertions, which resolve
		// immediately. Wait for route settlement explicitly before the fixture runs
		// its post-test accessibility audit.
		await expect(page).toHaveTitle('GHSCI — Analysis');
		// Whole-city results alone paint nothing, so they offer no Indicators tool.
		await expect(page.getByRole('button', { name: 'Indicators' })).toHaveCount(
			scenario.hasRenderableResults ? 1 : 0
		);
		await expect(page.getByRole('button', { name: 'Input layers' })).toHaveCount(
			scenario.hasLayers ? 1 : 0
		);
		await expect(page.getByRole('button', { name: 'Download' })).toHaveCount(
			scenario.hasLayers || scenario.hasRenderableResults ? 1 : 0
		);
	});
}

test('the Overview compares the city with others, side by side', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_without_map_results);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);
	await page.getByRole('link', { name: 'Compare' }).click();

	await expect(page).toHaveURL(`/compare?projects=${FIXTURE_PROJECT_ID}`);
	const table = page.getByTestId('city-comparison');
	await expect(table.getByRole('columnheader', { name: /Deterministic City/ })).toBeVisible();
	await expect(table.getByRole('rowheader', { name: /Access to fresh food/ })).toBeVisible();
	await expect(table.getByText('72.5%')).toBeVisible();
	// One project in the fixture, and it is already in the comparison.
	await expect(page.getByRole('button', { name: 'Add city' })).toBeDisabled();
});

test('the projects page lists the project; its menu and New project pass the audit', async ({
	page
}) => {
	// Ends on the open dialog, so the end-of-test audit covers it as well. With the
	// example offered, as on a real deployment: its row sits above the cards, and the
	// end-of-test layout-shift check holds that it does not push them down late.
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.route('**/api/v1/templates', (route) =>
		route.fulfill({
			json: [
				{
					id: 'las-palmas',
					version: '7',
					name: 'Las Palmas de Gran Canaria',
					description: 'A complete worked example.',
					config_hash: 'h',
					country_code: 'ES',
					target_year: 2026
				}
			]
		})
	);
	await page.route('**/api/v1/templates/las-palmas/preview.svg', (route) =>
		route.fulfill({
			contentType: 'image/svg+xml',
			body: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><path d="M1 1H9V9Z"/></svg>'
		})
	);
	await page.goto('/?projects');
	await expect(page.getByRole('button', { name: 'Use the example' })).toBeVisible();

	await expect(page.getByRole('heading', { name: 'Projects', level: 1 })).toBeVisible();
	await expect(page.getByRole('link', { name: 'Deterministic City' })).toHaveAttribute(
		'href',
		`/projects/${FIXTURE_PROJECT_ID}`
	);
	await page.getByRole('button', { name: 'Actions for Deterministic City' }).click();
	await expect(page.getByRole('menuitem', { name: 'Duplicate' })).toBeVisible();
	await expectNoViolations(page, 'project card menu');
	await page.keyboard.press('Escape');

	await page.getByRole('button', { name: 'New project' }).click();
	await expect(
		page
			.getByRole('dialog', { name: 'New project' })
			.getByRole('combobox', { name: 'City or area' })
	).toBeVisible();
});

test('with no projects, the page is the create form', async ({ page }) => {
	// Ends on the draw-instead path, so the audit covers the country trigger: a
	// button, on which `aria-required` fails aria-allowed-attr.
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.route('**/api/v1/projects/cards', (route) => route.fulfill({ json: [] }));
	await page.goto('/?projects');

	await expect(page.getByRole('heading', { name: 'Start your first project' })).toBeVisible();
	await page.getByRole('button', { name: 'Draw or upload a boundary instead' }).click();
	await expect(page.getByRole('button', { name: 'Country' })).toBeVisible();
});

/** A values read of a fixed size: the distribution that classes the map, or the
 *  legend's count per class. Never the per-cell values, which ride the tiles. */
const isBoundedValueRead = (request: string) =>
	request.includes('format=summary') || request.includes('format=classes');

test('a tile-baked result fetches its summary and no dynamic tiles', async ({ page }) => {
	const requests: string[] = [];
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current, requests);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	// The legend mounts only once a frame is painted, which is what proves the
	// values round-trip finished: the summary has arrived and the scale is built.
	await expect(page.getByTestId('results-legend')).toBeVisible();

	const valueRequests = requests.filter((request) => request.includes('/indicator-results/'));
	expect(valueRequests.length).toBeGreaterThan(0);
	expect(valueRequests.every(isBoundedValueRead)).toBe(true);
	expect(requests.some((request) => request.includes('/tiles/grid_cell/'))).toBe(false);
});

test('the results map renders on a MapLibre canvas', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	// The legend sits outside the map's error boundary, so it renders even when the
	// map does not. Assert the map itself: a canvas exists (WebGL2 is available and
	// MapLibre constructed) and no boundary tripped.
	await expect(page.locator('canvas.maplibregl-canvas')).toBeVisible();
	await expect(page.getByText('The map failed to render')).toHaveCount(0);
});

// Both transports: a grid drawn from GeoJSON as an input layer still has tiles,
// and the results surface reads them, overview blocks included.
for (const scenario of ['current', 'current_tiles'] as const) {
	test(`a baked grid paints from a real PMTiles archive (${scenario})`, async ({ page }) => {
		const requests: string[] = [];
		const ranges = new Set<string>();
		await installArtifactFixture(page, ARTIFACT_SCENARIOS[scenario], requests);
		page.on('request', (request) => {
			if (request.url().includes('/tile-archives/')) ranges.add(request.headers()['range'] ?? '');
		});
		await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
		await expect(page.getByTestId('results-legend')).toBeVisible();

		// The header and directory, then tile data: distinct byte ranges of ONE archive.
		await expect.poll(() => ranges.size).toBeGreaterThanOrEqual(2);
		expect(requests.some((request) => request.includes('/tiles/grid_cell/'))).toBe(false);

		// At the native zoom the cells are the real ones, and each reports the value
		// the archive bakes into it.
		await zoomToNativeCells(page);
		const points = await probes(page);
		const cells = await hoverAt(page, 'Access to fresh food', points);
		expect(distinct(cells)).toEqual([10, 20, 30, 40]);
		await expect(await tooltipAt(page, points, cells)).not.toContainText(AREA_AVERAGE);

		// Below it the grid is overview blocks. Each reports its own average of the
		// cells under it, the value it is painted with, and says it is one.
		await zoomBy(page, 'Minus');
		await zoomBy(page, 'Minus');
		const blocks = await hoverAt(page, 'Access to fresh food', points);
		expect(distinct(blocks).length).toBeGreaterThan(0);
		expect(distinct(blocks).every((value) => value >= 10 && value <= 40)).toBe(true);
		await expect(await tooltipAt(page, points, blocks)).toContainText(AREA_AVERAGE);
	});
}

/** How many times the map has gone idle: every tile loaded, the frame drawn. */
const mapIdles = (page: Page) =>
	page.locator('.maplibregl-map').getAttribute('data-idle-count').then(Number);

test('with Population on, a zoom fetches each archive range once', async ({ page }) => {
	const ranges: string[] = [];
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_tiles);
	page.on('request', (request) => {
		if (request.url().includes('/tile-archives/')) ranges.push(request.headers()['range'] ?? '');
	});
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await expect(page.getByTestId('results-legend')).toBeVisible();

	// The input grid reads the same archive through a source of its own.
	const idles = await mapIdles(page);
	const tool = page.getByRole('button', { name: 'Input layers' });
	if ((await tool.getAttribute('aria-expanded')) !== 'true') await tool.click();
	await page.getByRole('checkbox', { name: 'Show Population' }).check();
	await expect.poll(() => mapIdles(page)).toBeGreaterThan(idles);

	// A zoom step: both sources ask for the new tiles in the same frame. A map
	// that is moving or loading tiles fires no idle, so a count read while one of
	// the zoom's requests is held back is one the zoom's idle must pass, and not
	// one left over from the layer turning on. A count read after the requests
	// arrive can already include that idle, and then the wait never ends.
	let zoomed = false;
	let idlesWhileLoading: number | undefined;
	await page.route('**/tile-archives/**', async (route) => {
		if (zoomed) idlesWhileLoading ??= await mapIdles(page);
		await route.fallback();
	});
	ranges.length = 0;
	// Focus, not a click: a click pins the card of the feature under it.
	await page.locator('canvas.maplibregl-canvas').focus();
	await page.keyboard.press('Equal');
	zoomed = true;
	await expect.poll(() => idlesWhileLoading).toBeDefined();
	await expect.poll(() => mapIdles(page)).toBeGreaterThan(idlesWhileLoading as number);
	expect(ranges.filter((range, index) => ranges.indexOf(range) !== index)).toEqual([]);
});

async function pickMetric(page: Page, name: string): Promise<void> {
	await page
		.getByTestId('indicators-panel')
		.getByRole('button', { name: new RegExp(name) })
		.click();
}

type Point = { x: number; y: number };

/** Pointer positions in square rings around the map canvas's centre, `step` px
 *  apart, nearest first. The grid sits around the study area's centre, which is
 *  where the map frames it, so no camera math is needed. */
async function probes(page: Page, rings = 6, step = 25): Promise<Point[]> {
	const box = await page.locator('canvas.maplibregl-canvas').boundingBox();
	if (!box) throw new Error('no map canvas');
	const points: Point[] = [];
	for (let ring = 0; ring <= rings; ring += 1) {
		for (let dx = -ring; dx <= ring; dx += 1) {
			for (let dy = -ring; dy <= ring; dy += 1) {
				if (Math.max(Math.abs(dx), Math.abs(dy)) !== ring) continue;
				points.push({
					x: box.x + box.width / 2 + dx * step,
					y: box.y + box.height / 2 + dy * step
				});
			}
		}
	}
	return points;
}

/** The value the `metric` tooltip reports at each point, null where none shows.
 *  Two frames per point: MapLibre handles the move, then the popup renders. */
async function hoverAt(page: Page, metric: string, points: Point[]): Promise<(number | null)[]> {
	const tooltip = page.getByTestId('feature-tooltip').filter({ hasText: metric });
	const values: (number | null)[] = [];
	for (const { x, y } of points) {
		await page.mouse.move(x, y);
		await page.evaluate(
			() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))
		);
		const text = (await tooltip.count()) ? await tooltip.locator('dd').first().textContent() : '';
		const value = Number.parseFloat(text ?? '');
		values.push(Number.isFinite(value) ? value : null);
	}
	return values;
}

/** The caption a tooltip on an overview block carries. */
const AREA_AVERAGE = 'Average of the cells in this area';

/** The tooltip with the pointer back on the first point that showed a value. */
async function tooltipAt(page: Page, points: Point[], values: (number | null)[]) {
	const at = points[values.findIndex((value) => value !== null)];
	await page.mouse.move(at.x, at.y);
	const tooltip = page.getByTestId('feature-tooltip');
	await expect(tooltip).toBeVisible();
	return tooltip;
}

const distinct = (values: (number | null)[]) =>
	[...new Set(values.filter((value) => value !== null))].sort((a, b) => a - b);

/** One zoom key, then the map's next idle: the camera has landed and its tiles are
 *  drawn. A settled map fires no idle, so the next one is this zoom's. */
async function zoomBy(page: Page, key: 'Equal' | 'Minus'): Promise<void> {
	const idles = await mapIdles(page);
	await page.keyboard.press(key);
	await expect.poll(() => mapIdles(page)).toBeGreaterThan(idles);
}

/** One zoom step in from the framed study area reaches native cells. */
async function zoomToNativeCells(page: Page): Promise<void> {
	// Focus, not a click: a click pins the card of the feature under it.
	await page.locator('canvas.maplibregl-canvas').focus();
	await zoomBy(page, 'Equal');
}

/** The dynamic tile requests for a result set, by zoom. */
const dynamicZooms = (requests: string[], resultSetId: string) =>
	requests.flatMap((request) => {
		const match = /\/tiles\/grid_cell\/(\d+)\/\d+\/\d+\.mvt\?.*indicator=([^&]+)/.exec(request);
		return match && match[2] === resultSetId ? [Number(match[1])] : [];
	});

// Both transports: wherever the input grid is drawn from, a metric its archive
// lacks paints from the dynamic route, over native cells and overview blocks alike.
for (const scenario of ['current', 'current_tiles'] as const) {
	test(`an unbaked metric paints at every zoom (${scenario})`, async ({ page }) => {
		const requests: string[] = [];
		await preserveDrawing(page);
		await installArtifactFixture(page, ARTIFACT_SCENARIOS[scenario], requests);
		await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
		await expect(page.getByTestId('results-legend')).toBeVisible();

		await pickMetric(page, UNBAKED_METRIC.name);
		await expect(page.getByTestId('results-legend').getByText(UNBAKED_METRIC.name)).toBeVisible();
		const unbaked = requests.filter((request) => request.includes(UNBAKED_METRIC.resultSetId));
		expect(
			unbaked.filter((request) => request.includes('/indicator-results/')).every(isBoundedValueRead)
		).toBe(true);
		await expect(page.getByTestId('map-blocked')).toHaveCount(0);

		// At native zoom every cell reports the dynamic tile's value for it, which the
		// archive does not carry: 25(i+1).
		await zoomToNativeCells(page);
		const points = await probes(page);
		expect(distinct(await hoverAt(page, UNBAKED_METRIC.name, points))).toEqual([25, 50, 75, 100]);

		// Below it the tiles are overview blocks, read from the same route, and they
		// paint: the cells meet at the canvas centre, where their fill and seams draw.
		await page.mouse.move(0, 0);
		await zoomBy(page, 'Minus');
		await zoomBy(page, 'Minus');
		expect(
			dynamicZooms(requests, UNBAKED_METRIC.resultSetId).some(
				(z) => z < GRID_FIXTURE.native_min_zoom
			)
		).toBe(true);
		expect(await alphaAt(page, await canvasCentre(page))).toBeGreaterThan(0);
		const blocks = await hoverAt(page, UNBAKED_METRIC.name, points);
		expect(distinct(blocks).length).toBeGreaterThan(0);
		expect(distinct(blocks).every((value) => value >= 25 && value <= 100)).toBe(true);
		await expect(await tooltipAt(page, points, blocks)).toContainText(AREA_AVERAGE);
	});
}

test('a still pointer reads the metric switched to on the same tiles', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_tiles);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await expect(page.getByTestId('results-legend')).toBeVisible();
	await zoomToNativeCells(page);
	const points = await probes(page);
	const values = await hoverAt(page, 'Access to fresh food', points);
	// The cell baked with 10 for fresh food carries 40 for transit.
	const cell = points[values.indexOf(10)];
	await page.mouse.move(cell.x, cell.y);

	// Chosen from the keyboard, so the pointer never moves: only what is drawn under
	// it changes, and the tooltip follows.
	await page
		.getByTestId('indicators-panel')
		.getByRole('button', { name: /Access to public transport/ })
		.focus();
	await page.keyboard.press('Enter');
	const transit = page
		.getByTestId('feature-tooltip')
		.filter({ hasText: 'Access to public transport' })
		.locator('dd')
		.first();
	await expect.poll(async () => Number.parseFloat((await transit.textContent()) ?? '')).toBe(40);
});

test('a click pins the card: it stays when the pointer leaves, and Escape or Close shuts it', async ({
	page
}) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_tiles);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await expect(page.getByTestId('results-legend')).toBeVisible();
	await zoomToNativeCells(page);
	const points = await probes(page);
	const cell = points[(await hoverAt(page, 'Access to fresh food', points)).indexOf(20)];
	const card = page.getByTestId('feature-tooltip');

	// Off the map, the pinned card stays, reads the cell, and a screen reader hears it.
	await page.mouse.click(cell.x, cell.y);
	await page.mouse.move(0, 0);
	await expect(card).toHaveCount(1);
	await expect(card.locator('dd').first()).toHaveText(/^20/);
	await expect(page.getByTestId('map-card-live')).toContainText('Access to fresh food');
	await expectNoViolations(page, 'a pinned map card');

	await page.keyboard.press('Escape');
	await expect(card).toHaveCount(0);

	await page.mouse.click(cell.x, cell.y);
	await page.mouse.move(0, 0);
	await card.getByRole('button', { name: 'Close' }).click();
	await expect(card).toHaveCount(0);
});

test('tiles the server cannot serve yet are asked for again, and paint once it can', async ({
	page
}) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_tiles);
	// The grid's block pyramid is still being built: the route answers 409 until it
	// lands. Registered after the fixture, so it runs first.
	let pyramid = false;
	await page.route('**/tiles/grid_cell/**', (route) =>
		pyramid
			? route.fallback()
			: route.fulfill({
					status: 409,
					contentType: 'application/problem+json',
					body: JSON.stringify({ code: 'grid_pyramid_unavailable' })
				})
	);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await expect(page.getByTestId('results-legend')).toBeVisible();
	await zoomToNativeCells(page);

	await pickMetric(page, UNBAKED_METRIC.name);
	await expect(page.getByRole('status').filter({ hasText: 'Not on the map yet' })).toBeVisible();

	pyramid = true;
	await expect(page.getByTestId('map-blocked')).toHaveCount(0, { timeout: 15_000 });
	const points = await probes(page);
	expect(distinct(await hoverAt(page, UNBAKED_METRIC.name, points))).toEqual([25, 50, 75, 100]);
});

test('a switch between baked and dynamic tiles never paints a blank frame', async ({ page }) => {
	await preserveDrawing(page);
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_tiles);
	// Hold every dynamic tile, so a swap that showed the new source before its
	// tiles were in would have frames to blank in. Registered after the fixture,
	// so it runs first.
	await page.route('**/tiles/grid_cell/**', async (route) => {
		await new Promise((resolve) => setTimeout(resolve, 400));
		await route.fallback();
	});
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await expect(page.getByTestId('results-legend')).toBeVisible();
	await zoomToNativeCells(page);
	const points = await probes(page);
	const values = await hoverAt(page, 'Access to fresh food', points);
	const cell = points[values.findIndex((value) => value !== null)];
	await page.mouse.move(0, 0);

	for (const metric of [UNBAKED_METRIC.name, 'Access to fresh food', UNBAKED_METRIC.name]) {
		const idles = await mapIdles(page);
		await startSampling(page, cell);
		await pickMetric(page, metric);
		await expect(page.getByTestId('results-legend').getByText(metric)).toBeVisible();
		await expect.poll(() => mapIdles(page)).toBeGreaterThan(idles);
		const alphas = await stopSampling(page);
		expect(alphas.length).toBeGreaterThan(5);
		expect(Math.min(...alphas), `a blank frame switching to ${metric}`).toBeGreaterThan(0);
	}
});

test('hover survives a basemap switch', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_tiles);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await expect(page.getByTestId('results-legend')).toBeVisible();
	await zoomToNativeCells(page);

	const trigger = page.getByRole('button', { name: 'Change basemap style' });
	await trigger.click();
	await page.getByRole('menuitemradio', { name: 'Bright' }).click();
	await trigger.click();
	await expect(page.getByRole('menuitemradio', { name: 'Bright' })).toBeChecked();
	await page.keyboard.press('Escape');

	const points = await probes(page);
	expect(distinct(await hoverAt(page, 'Access to fresh food', points))).toEqual([10, 20, 30, 40]);
});

test('switching metric cancels the request for the metric left behind', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	// Hold the first metric's values so they are still in flight when the reader
	// moves on. Registered after the fixture, so it runs first.
	let release = () => {};
	const held = new Promise<void>((resolve) => (release = resolve));
	await page.route(
		(url) =>
			url.pathname.endsWith('/indicator-results/00000000-0000-4000-8000-000000000002/values'),
		async (route) => {
			await held;
			// The page has aborted it by now; there is nothing left to answer.
			await route.fallback().catch(() => {});
		}
	);
	const abandoned = page.waitForEvent('requestfailed', (request) =>
		request.url().includes('/00000000-0000-4000-8000-000000000002/values')
	);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);

	await page
		.getByTestId('indicators-panel')
		.getByRole('button', { name: /Access to public transport/ })
		.click();

	expect((await abandoned).failure()?.errorText).toBe('net::ERR_ABORTED');
	release();
	// And the metric chosen instead still paints.
	await expect(page.getByTestId('results-legend')).toBeVisible();
});

test('the analysis rail is a toolbar of disclosure buttons', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);

	const tools = page.getByRole('toolbar', { name: 'Analysis tools' });
	await expect(tools).toMatchAriaSnapshot(`
		- toolbar "Analysis tools":
		  - button "Indicators" [expanded]
		  - button "Input layers" [expanded=false]
		  - button "Download" [expanded=false]
	`);
	// The panel is named by the tool that opened it.
	await expect(page.getByRole('region', { name: 'Indicators' })).toBeVisible();

	// One tab stop: the arrow keys move between the tools, and Enter opens one.
	await page.getByRole('button', { name: 'Indicators' }).focus();
	await page.keyboard.press('ArrowDown');
	await expect(page.getByRole('button', { name: 'Input layers' })).toBeFocused();
	await page.keyboard.press('Enter');
	await expect(tools).toMatchAriaSnapshot(`
		- toolbar "Analysis tools":
		  - button "Indicators" [expanded=false]
		  - button "Input layers" [expanded]
		  - button "Download" [expanded=false]
	`);
	await expect(page.getByRole('region', { name: 'Input layers' })).toBeVisible();
});

const REPORT_ID = '00000000-0000-4000-8000-0000000000aa';
const REPORTS = {
	status: 'available' as const,
	items: [
		{
			report_id: REPORT_ID,
			name: 'Spatial indicators for healthy and sustainable cities',
			language: 'en',
			format: 'pdf',
			download_url: `/api/v1/projects/${FIXTURE_PROJECT_ID}/reports/${REPORT_ID}`,
			view_url: `/api/v1/projects/${FIXTURE_PROJECT_ID}/reports/${REPORT_ID}?view=true`,
			completed_at: '2026-10-10T12:00:00Z'
		}
	]
};

test('the report downloads from the Download tool', async ({ page }) => {
	await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, reports: REPORTS });
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await page.getByRole('button', { name: 'Download' }).click();

	const [download] = await Promise.all([
		page.waitForEvent('download'),
		page.getByRole('link', { name: 'Download the report in English' }).click()
	]);
	// The browser downloads the report's own URL (its name and bytes are the API's,
	// covered by tests/e2e/test_report_phase.py).
	expect(new URL(download.url()).pathname).toBe(
		`/api/v1/projects/${FIXTURE_PROJECT_ID}/reports/${REPORT_ID}`
	);
});

test('the report opens in a new tab to read in the browser', async ({ page }) => {
	await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, reports: REPORTS });
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await page.getByRole('button', { name: 'Download' }).click();

	const [tab] = await Promise.all([
		page.waitForEvent('popup'),
		page.getByRole('link', { name: 'View the report in English' }).click()
	]);
	// inline, so the browser's own PDF viewer shows it (tests/e2e/test_report_phase.py)
	const opened = new URL(tab.url());
	expect(`${opened.pathname}${opened.search}`).toBe(
		`/api/v1/projects/${FIXTURE_PROJECT_ID}/reports/${REPORT_ID}?view=true`
	);
	await tab.close();
});

test('the report downloads from the Overview city summary', async ({ page }) => {
	await installArtifactFixture(page, {
		...ARTIFACT_SCENARIOS.current_without_map_results,
		reports: REPORTS
	});
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);
	await page.getByRole('button', { name: 'Report' }).click();

	const [download] = await Promise.all([
		page.waitForEvent('download'),
		page.getByRole('group', { name: 'Download' }).getByRole('menuitem', { name: 'English' }).click()
	]);
	expect(new URL(download.url()).pathname).toBe(
		`/api/v1/projects/${FIXTURE_PROJECT_ID}/reports/${REPORT_ID}`
	);
});

test('the basemap menu is a keyboard menu of radio items', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	const trigger = page.getByRole('button', { name: 'Change basemap style' });

	await trigger.focus();
	await page.keyboard.press('Enter');
	const menu = page.getByRole('menu');
	await expect(menu).toMatchAriaSnapshot(`
		- menu:
		  - group "Basemap style":
		    - menuitemradio "Dark" [checked=false]
		    - menuitemradio "Positron" [checked]
		    - menuitemradio "Bright" [checked=false]
		    - menuitemradio "Liberty" [checked=false]
		    - menuitemradio "Fiord" [checked=false]
	`);
	// The open menu is a state the end-of-test audit never sees.
	await expectNoViolations(page, 'basemap menu open');

	// Focus enters on the first style; two steps down is Bright.
	await expect(page.getByRole('menuitemradio', { name: 'Dark' })).toBeFocused();
	await page.keyboard.press('ArrowDown');
	await page.keyboard.press('ArrowDown');
	await page.keyboard.press('Enter');
	await expect(menu).toHaveCount(0);
	await expect(trigger).toBeFocused();

	await page.keyboard.press('Enter');
	await expect(page.getByRole('menuitemradio', { name: 'Bright' })).toBeChecked();
	await page.keyboard.press('Escape');
	await expect(menu).toHaveCount(0);
	await expect(trigger).toBeFocused();
});

test('the application shell exposes locale, landmark, and keyboard bypass contracts', async ({
	page
}) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);

	await expect(page.locator('html')).toHaveAttribute('lang', 'en');
	await expect(page.locator('html')).toHaveAttribute('dir', 'ltr');
	// The shell, not the boot gate: until /auth/me resolves, the root layout
	// renders a spinner in a <main> of its own with nothing to Tab to, so a Tab
	// pressed then lands nowhere. Under CI load that window was wide enough to flake.
	await expect(page.locator('#main-content')).toBeAttached();
	await expect(page.getByRole('main')).toHaveCount(1);
	await page.keyboard.press('Tab');
	const skip = page.getByRole('link', { name: 'Skip to main content' });
	await expect(skip).toBeFocused();
	await expect(skip).toBeVisible();
	await page.keyboard.press('Enter');
	await expect(page.getByRole('main')).toBeFocused();
});

test('the region tab applies a searched place with no save step', async ({ page }) => {
	// The one journey that exercises the picker end to end.
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.ready_to_run);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/region`);

	const search = page.getByPlaceholder(/search for a city/i);
	await expect(search).toBeVisible();

	// The field is the primary control, so the things that point AT it have to
	// resolve. `aria-controls` present but dangling is the defect this asserts
	// against — and an id nothing renders is what made "Re-select the place" inert.
	const controls = await search.getAttribute('aria-controls');
	expect(controls).toBeTruthy();
	await expect(page.locator(`#${controls}`)).toHaveCount(1);
	const labelledBy = await search.getAttribute('id');
	expect(labelledBy).toBeTruthy();
	await expect(page.locator(`label[for="${labelledBy}"]`)).toHaveCount(1);

	// The draft PUT is the proof the pick was PERSISTED. Without it every
	// assertion below still passes for a page that only redrew itself.
	const savedDraft = page.waitForRequest(
		(request) =>
			request.method() === 'PUT' &&
			request.url().includes('/draft') &&
			((request.postDataJSON() as { region?: { osm_id?: number } } | null)?.region?.osm_id ??
				null) === 424242
	);

	await search.fill('deterministic');
	const option = page.getByRole('option', { name: /Deterministic City/ });
	await expect(option).toBeVisible();
	// The only moment the combobox popup is open and populated. The end-of-test
	// audit never sees it, because picking closes it.
	await expectNoViolations(page, 'search results open');
	await option.click();

	// No Update button to press — the pick is the commit, and the pill says so.
	await expect(page.getByRole('button', { name: /^update$/i })).toHaveCount(0);
	await expect(page.getByText(/study area is set/i)).toBeVisible();
	// And the change is undoable without hunting for a toast.
	await expect(page.getByRole('button', { name: /restore/i })).toBeVisible();
	await savedDraft;

	// The toast must have HAPPENED before its absence means anything: waiting for
	// a count of zero is satisfied instantly by a toast that never rendered.
	const toast = page.locator('[data-sonner-toast]');
	await expect(toast).toHaveCount(1);
	await expect(toast).toContainText(/deterministic city/i);
	// Its styles come with the toaster (svelte-sonner injects them when it loads),
	// not in every page's stylesheet: without them it would sit in the page flow.
	await expect(page.locator('[data-sonner-toaster]')).toHaveCSS('position', 'fixed');

	// Let the confirmation toast finish before any later audit runs. Mid
	// animation it is transformed and semi-transparent, so contrast is measured
	// against the page behind it (1.61, 3.55) rather than its own surface — a
	// false positive that would fail this journey at random.
	await expect(toast).toHaveCount(0, { timeout: 15000 });

	// Each disclosure panel, open, is a state the end-of-test audit cannot reach.
	for (const label of [/coordinates/i, /paste wkt or geojson/i, /upload boundary/i]) {
		await page.getByRole('button', { name: label }).click();
		await expectNoViolations(page, `method panel ${label.source}`);
		await page.keyboard.press('Escape');
	}
});

test('settings keeps both directions on screen without scrolling', async ({ page }) => {
	// The defect this replaced: ONE bar at the end of the content carried both
	// directions, so the only exit from settings and the primary forward action
	// were both below the fold — 316px down on Region, 1314px on Indicators — and
	// the sidebar's progress meter had scrolled away by the time you reached them.
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.ready_to_run);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/indicators`);

	const back = page.getByTestId('settings-breadcrumb-back');
	const forward = page.getByTestId('settings-next-step');
	const sidebar = page.getByRole('navigation', { name: 'Settings sections' });

	// Without touching the scroll position. `toBeInViewport` is the whole claim:
	// asserting visibility alone passes for an element a page-and-a-half down.
	await expect(back).toBeInViewport();
	await expect(forward).toBeInViewport();
	await expect(sidebar).toBeInViewport();

	// And they stay put once the pane is scrolled to its end.
	await page.locator('main').evaluate((el) => el.scrollTo(0, el.scrollHeight));
	await expect(back).toBeInViewport();
	await expect(forward).toBeInViewport();
	await expect(sidebar).toBeInViewport();

	// Back belongs to the breadcrumb now; a back link in the bottom bar would put
	// both directions in one strip again.
	await expect(forward.getByRole('link', { name: /project overview/i })).toHaveCount(0);
});

test.describe('the app language', () => {
	const apiRequest = (page: Page) =>
		page.waitForRequest((request) => request.url().includes('/api/v1/projects/'));

	test('every API request says which language the app is in', async ({ page }) => {
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
		const request = apiRequest(page);
		await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);
		expect((await request).headers()['accept-language']).toBe('en');
		await expect(page.locator('html')).toHaveAttribute('lang', 'en');
	});

	test.describe('a Spanish browser', () => {
		test.use({ locale: 'es-ES' });

		test('stays in English while Spanish is a preview', async ({ page }) => {
			await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
			const request = apiRequest(page);
			await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);
			expect((await request).headers()['accept-language']).toBe('en');
			await expect(page.locator('html')).toHaveAttribute('lang', 'en');
		});
	});

	test('choosing Español in Preferences reloads the app in Spanish', async ({ page }) => {
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
		await page.goto('/preferences/language');
		// By role alone, not by name: the label is in the chosen language after the
		// reload, and it is the page's only select.
		const picker = page.getByRole('combobox');
		await expect(picker).toHaveValue('');

		await picker.selectOption('es');
		await expect(page.locator('html')).toHaveAttribute('lang', 'es');
		await expect(picker).toHaveValue('es');
		// The picker itself now reads Spanish.
		await expect(picker.locator('option:checked')).toHaveText('Español · Vista previa');

		// Back to following the browser, which is English here.
		await picker.selectOption('');
		await expect(page.locator('html')).toHaveAttribute('lang', 'en');
		await expect(picker).toHaveValue('');
	});

	test('in Spanish the pilot slice reads Spanish, and the rest stays English', async ({ page }) => {
		const spanish = async (
			scenario: (typeof ARTIFACT_SCENARIOS)[keyof typeof ARTIFACT_SCENARIOS]
		) => {
			await installArtifactFixture(page, scenario);
			await page.addInitScript(() => localStorage.setItem('ghsci_ui_language', 'es'));
		};
		// The Overview: the city summary and the project card's actions.
		const city = ARTIFACT_SCENARIOS.current_without_map_results;
		await spanish(city);
		await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);
		await expect(page.getByRole('heading', { name: 'Resumen de la ciudad' })).toBeVisible();
		await expect(page.getByRole('link', { name: 'Comparar' })).toBeVisible();
		await expect(
			page.getByRole('article', { name: 'Deterministic City' }).getByText(city.expectedState)
		).toBeVisible();

		// Analysis: the tools' names, while the page's own text is not migrated yet.
		await page.unrouteAll({ behavior: 'ignoreErrors' });
		await spanish(ARTIFACT_SCENARIOS.current);
		await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
		const tools = page.getByRole('toolbar', { name: 'Analysis tools' });
		await expect(tools.getByRole('button', { name: 'Indicadores' })).toBeVisible();
		await expect(tools.getByRole('button', { name: 'Capas de entrada' })).toBeVisible();
		await expect(tools.getByRole('button', { name: 'Descargar' })).toBeVisible();
		await expect(page).toHaveTitle('GHSCI — Analysis');

		await page.goto('/preferences');
		await expect(page.getByRole('heading', { level: 1, name: 'Mapas' })).toBeVisible();
		await expect(page.getByRole('link', { name: 'Apariencia' })).toBeVisible();
	});

	test('a saved choice wins, even for a preview language', async ({ page }) => {
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
		// After the fixture's own init script, which clears storage.
		await page.addInitScript(() => localStorage.setItem('ghsci_ui_language', 'es'));
		const request = apiRequest(page);
		await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);
		expect((await request).headers()['accept-language']).toBe('es');
		await expect(page.locator('html')).toHaveAttribute('lang', 'es');
	});
});

/** Keep the map's last frame readable: WebGL clears its drawing buffer once a frame
 *  is composited unless asked to preserve it. Test-only; the app never reads pixels. */
async function preserveDrawing(page: Page): Promise<void> {
	await page.addInitScript(() => {
		const getContext = HTMLCanvasElement.prototype.getContext;
		HTMLCanvasElement.prototype.getContext = function (
			this: HTMLCanvasElement,
			type: string,
			attributes?: Record<string, unknown>
		) {
			const preserve = type === 'webgl' || type === 'webgl2';
			return getContext.call(
				this,
				type,
				preserve ? { ...attributes, preserveDrawingBuffer: true } : attributes
			);
		} as typeof getContext;
	});
}

async function canvasCentre(page: Page): Promise<Point> {
	const box = await page.locator('canvas.maplibregl-canvas').boundingBox();
	if (!box) throw new Error('no map canvas');
	return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
}

/** The alpha of the map's last frame at a viewport point. The test basemap draws
 *  nothing and the region only a line, so inside the grid 0 means unpainted. */
function alphaAt(page: Page, point: Point): Promise<number> {
	return page.evaluate(({ x, y }) => {
		const canvas = document.querySelector<HTMLCanvasElement>('canvas.maplibregl-canvas')!;
		const gl = canvas.getContext('webgl2')!;
		const rect = canvas.getBoundingClientRect();
		const scale = canvas.width / rect.width;
		const pixel = new Uint8Array(4);
		gl.readPixels(
			Math.round((x - rect.left) * scale),
			Math.round(canvas.height - (y - rect.top) * scale),
			1,
			1,
			gl.RGBA,
			gl.UNSIGNED_BYTE,
			pixel
		);
		return pixel[3];
	}, point);
}

type Sampler = { alphas: number[]; on: boolean };

/** Read the alpha at `point` on every animation frame until `stopSampling`. */
async function startSampling(page: Page, point: Point): Promise<void> {
	await page.evaluate(({ x, y }) => {
		const canvas = document.querySelector<HTMLCanvasElement>('canvas.maplibregl-canvas')!;
		const gl = canvas.getContext('webgl2')!;
		const sampler: Sampler = { alphas: [], on: true };
		(window as unknown as { __sampler: Sampler }).__sampler = sampler;
		const pixel = new Uint8Array(4);
		const tick = () => {
			if (!sampler.on) return;
			const rect = canvas.getBoundingClientRect();
			const scale = canvas.width / rect.width;
			gl.readPixels(
				Math.round((x - rect.left) * scale),
				Math.round(canvas.height - (y - rect.top) * scale),
				1,
				1,
				gl.RGBA,
				gl.UNSIGNED_BYTE,
				pixel
			);
			sampler.alphas.push(pixel[3]);
			requestAnimationFrame(tick);
		};
		requestAnimationFrame(tick);
	}, point);
}

function stopSampling(page: Page): Promise<number[]> {
	return page.evaluate(() => {
		const sampler = (window as unknown as { __sampler: Sampler }).__sampler;
		sampler.on = false;
		return sampler.alphas;
	});
}

test('the Data page lists a satellite dataset as a source, with what was read', async ({
	page
}) => {
	// Ends on the open card, so the end-of-test audit covers it as well.
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	const read = (layer: string, dataset: string, found: number) => ({
		layer,
		dataset,
		provider: `${dataset} publisher`,
		attribution: `${dataset} attribution`,
		license: `${dataset} terms`,
		source_url: 'https://example.org/dataset',
		period_from: '2025-05-01',
		period_to: '2025-08-31',
		scenes_found: found,
		ingest: null
	});
	await page.route('**/api/v1/projects/*/assets*', (route) =>
		route.fulfill({
			json: {
				items: [],
				reads: [
					read('ndvi_year', 'Sentinel-2 L2A', 279),
					read('landsat_hot_season', 'Landsat Collection 2 Level-2', 54),
					read('s2_hot_season', 'Sentinel-2 L2A', 120)
				]
			}
		})
	);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/data`);

	await expect(page.getByText('2 of 2 sources')).toBeVisible();
	await page.getByRole('button', { name: /Sentinel-2 L2A/ }).click();
	await expect(page.getByText('NDVI, year')).toBeVisible();
	await expect(page.getByText('120 scenes')).toBeVisible();
	await expect(page.getByText(/no file is kept/)).toBeVisible();
});

test('a satellite layer is drawn from its values, keyed, read and covered', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_satellite);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await expect(page.getByTestId('results-legend')).toBeVisible();
	const tool = page.getByRole('button', { name: 'Input layers' });
	if ((await tool.getAttribute('aria-expanded')) !== 'true') await tool.click();

	// by theme: the year's NDVI sits with the open spaces
	await expect(page.getByRole('heading', { name: 'Green space' })).toBeVisible();
	const ndvi = page.getByRole('checkbox', { name: 'Show NDVI, year' });
	await expect(ndvi).not.toBeChecked();
	await ndvi.check();
	// the result on the map is above every input layer, and the row says so
	await expect(page.getByTestId('layer-cover-ndvi_year')).toContainText('Covered by');

	// with the result's eye shut the layer shows, with its legend in its row
	await page
		.getByTestId('results-legend')
		.getByRole('button', { name: 'Hide indicator layer' })
		.click();
	await expect(page.getByTestId('layer-cover-ndvi_year')).toHaveCount(0);
	const legend = page.getByTestId('raster-legend-ndvi_year');
	await expect(legend.getByRole('listitem')).toHaveCount(5);
	await expect(legend).toContainText('0.20–0.40');
	// the pointer reads the pixel it is on: the east of the study area is green
	const box = (await page.locator('.maplibregl-canvas').boundingBox())!;
	await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.5);
	await page.mouse.move(box.x + box.width * 0.56, box.y + box.height * 0.5);
	await expect(page.getByTestId('raster-value')).toContainText(/NDVI, year\s*0\.\d\d/);

	// another basemap keeps the layer: the map takes the new style, and the pixel
	// is still read
	const idles = await mapIdles(page);
	const basemap = page.getByRole('button', { name: 'Change basemap style' });
	await basemap.click();
	await page.getByRole('menuitemradio', { name: 'Bright' }).click();
	await expect.poll(() => mapIdles(page)).toBeGreaterThan(idles);
	await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.5);
	await page.mouse.move(box.x + box.width * 0.56, box.y + box.height * 0.5);
	await expect(page.getByTestId('raster-value')).toContainText(/NDVI, year/);

	// Population on after it covers it; nothing is switched off
	await page.getByRole('checkbox', { name: 'Show Population' }).check();
	await expect(page.getByTestId('layer-cover-ndvi_year')).toContainText('Covered by Population');
	await expect(ndvi).toBeChecked();
	await page.getByRole('checkbox', { name: 'Show Population' }).uncheck();
	await expect(legend).toBeVisible();
	// (a hidden result's legend is dimmed below the contrast the audit asks: shown
	// again, as the page was found)
	await page
		.getByTestId('results-legend')
		.getByRole('button', { name: 'Show indicator layer' })
		.click();
	await expect(page.getByTestId('layer-cover-ndvi_year')).toContainText('Covered by');
});
