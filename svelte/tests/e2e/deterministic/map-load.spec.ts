import type { Page, Route } from '@playwright/test';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	GEOJSON_MAX_FEATURES,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';

// What the map costs a page that shows none, and what loading a layer costs the
// main thread (docs/architecture/26_FRONTEND_PERFORMANCE.md).

const ANALYSIS = `/projects/${FIXTURE_PROJECT_ID}/analysis`;
const OPEN_SPACE_GEOJSON = '**/layers/open_space/geojson**';

/** The CSS rules on the page that style MapLibre's own elements. */
function mapStyleRules(page: Page): Promise<number> {
	return page.evaluate(() => {
		const count = (rules: CSSRuleList): number =>
			[...rules].reduce(
				(total, rule) =>
					total +
					(rule instanceof CSSGroupingRule
						? count(rule.cssRules)
						: rule instanceof CSSStyleRule && rule.selectorText.includes('.maplibregl-')
							? 1
							: 0),
				0
			);
		return [...document.styleSheets].reduce((total, sheet) => total + count(sheet.cssRules), 0);
	});
}

/** How many times the map has gone idle: every tile loaded, the frame drawn. */
const mapIdles = (page: Page) =>
	page.locator('.maplibregl-map').getAttribute('data-idle-count').then(Number);

type LongTask = { startTime: number; duration: number };

/** Every main-thread task over 50 ms from the page's start, as the browser reports
 *  them (`longtask`): how a test waits for a settled page. */
async function recordLongTasks(page: Page): Promise<void> {
	await page.addInitScript(() => {
		const tasks: { startTime: number; duration: number }[] = [];
		(window as unknown as { __ghsciLongTasks: typeof tasks }).__ghsciLongTasks = tasks;
		new PerformanceObserver((list) => {
			for (const { startTime, duration } of list.getEntries()) tasks.push({ startTime, duration });
		}).observe({ type: 'longtask', buffered: true });
	});
}

/** Milliseconds since the last long task ended, or since the page started. */
const quietFor = (page: Page) =>
	page.evaluate(() => {
		const last = (window as unknown as { __ghsciLongTasks: LongTask[] }).__ghsciLongTasks.at(-1);
		return performance.now() - (last ? last.startTime + last.duration : 0);
	});

type FrameScript = { sourceURL: string; invoker: string; startTime: number; duration: number };

/** Every script that ran in a Long Animation Frame from the page's start, with the
 *  file it came from (`long-animation-frame`, `scripts`). */
async function recordFrameScripts(page: Page): Promise<void> {
	await page.addInitScript(() => {
		const scripts: FrameScript[] = [];
		(window as unknown as { __ghsciFrameScripts: typeof scripts }).__ghsciFrameScripts = scripts;
		new PerformanceObserver((list) => {
			for (const frame of list.getEntries() as (PerformanceEntry & { scripts: FrameScript[] })[]) {
				for (const { sourceURL, invoker, startTime, duration } of frame.scripts) {
					scripts.push({ sourceURL, invoker, startTime, duration });
				}
			}
		}).observe({ type: 'long-animation-frame', buffered: true });
	});
}

const frameScripts = (page: Page) =>
	page.evaluate(
		() => (window as unknown as { __ghsciFrameScripts: FrameScript[] }).__ghsciFrameScripts
	);

/** MapLibre's chunk in the build under test: the one that names its worker. Read
 *  when the test runs, after the web server has built the app. Exactly one, or the
 *  line this test draws between MapLibre's scripts and the app's has moved. */
function maplibreChunks(): string[] {
	const chunks = fileURLToPath(new URL('../../../build/_app/immutable/chunks/', import.meta.url));
	const found = readdirSync(chunks).filter((file) =>
		readFileSync(join(chunks, file), 'utf8').includes('maplibre-gl-worker')
	);
	expect(found, "MapLibre's chunk").toHaveLength(1);
	return found;
}

/** The Input layers tool open, with the open-space layer still off. */
async function openInputLayers(page: Page) {
	const tool = page.getByRole('button', { name: 'Input layers' });
	if ((await tool.getAttribute('aria-expanded')) !== 'true') await tool.click();
	const toggle = page.getByRole('option', { name: /^Open spaces/ });
	await expect(toggle).toHaveAttribute('aria-checked', 'false');
	return toggle;
}

test('the sign-in page ships no map styles, and a map brings its own', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto('/login');
	await expect(page).toHaveTitle('GHSCI — Sign in');
	expect(await mapStyleRules(page)).toBe(0);

	await page.goto(ANALYSIS);
	await expect(page).toHaveTitle('GHSCI — Analysis');
	await expect(page.locator('canvas.maplibregl-canvas')).toBeVisible();
	expect(await mapStyleRules(page)).toBeGreaterThan(0);
	// MapLibre's stylesheet is what places its controls in the map's corners.
	await expect(page.locator('.maplibregl-ctrl-bottom-right')).toHaveCSS('position', 'absolute');
});

// While the largest layer the manifest draws from GeoJSON loads, no script of the
// app's own runs over 50 ms on the main thread, and the page never fetches or parses
// the layer itself: MapLibre's worker does.
//
// Measured here (4 vCPU at 2.1 GHz, no GPU, Chromium 141), from the toggle to the
// map's next idle:
//   - before, with the layer fetched through TanStack Query: one app script of
//     570–830 ms (`Response.json.then` in the API client's chunk: the parse, then
//     the source built from it), and the page's own request for the layer;
//   - after, with the URL handed to MapLibre: no app script over 50 ms, and no
//     request from the page.
// What remains is MapLibre's, and is not asserted here. Its worker sends the parsed
// collection, and then each tile, back to the main thread: 97–232 ms per message
// for 15,000 polygons. Without a GPU a map frame waits at commit for the GPU
// process: 52–55 ms with no layer drawn at this viewport, 250–800 ms with this
// layer. Holding the whole load to no long task at all is follow-up work
// (18_FRONTEND_ARCHITECTURE.md, Map and charts).
test(`a ${GEOJSON_MAX_FEATURES.toLocaleString('en')}-feature layer loads without a long script of the app's own`, async ({
	page
}) => {
	await recordLongTasks(page);
	await recordFrameScripts(page);
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_open_spaces);
	// The fixture's answer, observed: the map's idle count while the layer is still
	// on its way, which the layer's own idle must pass, and the cookies it carries.
	let idlesWhileLoading: number | undefined;
	let cookie: string | undefined;
	await page.route(OPEN_SPACE_GEOJSON, async (route) => {
		idlesWhileLoading = await mapIdles(page);
		cookie = (await route.request().allHeaders())['cookie'];
		await route.fallback();
	});
	await page
		.context()
		.addCookies([{ name: 'ghsci_fixture_session', value: 'signed-in', url: 'http://127.0.0.1' }]);
	await page.goto(ANALYSIS);
	await expect(page.getByTestId('results-legend')).toBeVisible();
	const toggle = await openInputLayers(page);
	await expect.poll(() => mapIdles(page)).toBeGreaterThan(0);
	await expect.poll(() => quietFor(page)).toBeGreaterThan(500);

	const since = await page.evaluate(() => performance.now());
	await toggle.click();
	await expect.poll(() => idlesWhileLoading).toBeDefined();
	await expect.poll(() => mapIdles(page)).toBeGreaterThan(idlesWhileLoading as number);
	const scripts = (await frameScripts(page)).filter(
		(script) => script.startTime + script.duration > since
	);
	const maplibre = maplibreChunks();
	const ours = scripts.filter(
		({ sourceURL }) =>
			sourceURL.includes('/_app/immutable/') && !maplibre.some((file) => sourceURL.endsWith(file))
	);
	const pageFetched = await page.evaluate(() =>
		performance
			.getEntriesByType('resource')
			.some(({ name }) => name.includes('/open_space/geojson'))
	);

	// Same origin, so the worker's request carries the session like any API call.
	expect(cookie).toContain('ghsci_fixture_session=signed-in');
	// The layers popover covers the west of the map; close it to read the map.
	await page.keyboard.press('Escape');
	// The layer is drawn: a park reads under the pointer, beside the results grid.
	const box = await page.locator('canvas.maplibregl-canvas').boundingBox();
	if (!box) throw new Error('no map canvas');
	const park = page.getByTestId('feature-tooltip').filter({ hasText: /^Park \d+/ });
	await expect(async () => {
		for (let x = box.x + 40; x < box.x + box.width / 3; x += 5) {
			await page.mouse.move(x, box.y + box.height / 2);
			if (await park.count()) return;
		}
		throw new Error('no park under the pointer');
	}).toPass();
	expect(
		ours.filter(({ duration }) => duration > 50),
		"the app's own scripts over 50 ms while the layer loaded"
	).toEqual([]);
	expect(pageFetched, 'the page fetched the layer itself').toBe(false);
});

/** Refuse the open-space layer with `status`, as the API's problem responses do. */
const refuse = (status: number) => (route: Route) =>
	route.fulfill({
		status,
		contentType: 'application/problem+json',
		body: JSON.stringify({ title: status === 401 ? 'Not signed in' : 'Forbidden', status })
	});

test('a layer refused for want of a session sends the reader to sign in', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_open_spaces);
	await page.route(OPEN_SPACE_GEOJSON, refuse(401));
	await page.goto(ANALYSIS);
	await expect(page.getByTestId('results-legend')).toBeVisible();
	// A click, not `check()`: the page may already be on its way to sign-in when a
	// check would read the box back.
	await (await openInputLayers(page)).click();
	await expect(page).toHaveURL(`/login?next=${encodeURIComponent(ANALYSIS)}`);
	await expect(page).toHaveTitle('GHSCI — Sign in');
});

test('a layer refused to this reader says so on the map', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_open_spaces);
	await page.route(OPEN_SPACE_GEOJSON, refuse(403));
	await page.goto(ANALYSIS);
	await expect(page.getByTestId('results-legend')).toBeVisible();
	await (await openInputLayers(page)).click();
	await expect(
		page.getByRole('status').filter({ hasText: 'The Open spaces layer could not be loaded.' })
	).toBeVisible();
	await page.keyboard.press('Escape');
});
