import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	GRID_FIXTURE,
	GRID_RASTER_URLS,
	gridPoint,
	installArtifactFixture,
	STUDY_AREA
} from './artifact-fixtures';
import type { Page } from '@playwright/test';
import { MAP_FIT } from '../../../src/lib/components/map/mapCamera';
import { expect, expectNoViolations, test } from './fixtures';

for (const [name, scenario] of Object.entries(ARTIFACT_SCENARIOS)) {
	test(`${name}: renders a stable project state`, async ({ page }) => {
		await installArtifactFixture(page, scenario);
		await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);

		await expect(page.getByRole('heading', { name: 'Deterministic City' })).toBeVisible();
		await expect(page.locator('[data-role="next-action"]')).toHaveCount(1);
		// Whole-city results are read on the Overview, as the city's profile; while a run
		// replaces results, the page keeps the profile's place and says so above it. Every
		// other state is the project card, which names it.
		const city = scenario.hasComputedResults === true && !scenario.hasRenderableResults;
		await expect(page.getByTestId('statement')).toHaveCount(city ? 1 : 0);
		if (!city) {
			const card = page.getByRole('article', { name: 'Deterministic City' });
			const replacing = scenario.overall === 'running' && scenario.hasRenderableResults;
			await expect(card).toHaveCount(replacing ? 0 : 1);
			// The banner is what holds the way forward.
			const banner = page.locator('div:has(> [data-role="next-action"])');
			await expect((replacing ? banner : card).getByText(scenario.expectedState)).toBeVisible();
		}

		await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
		// Zero-capability states have only negative locator assertions, which resolve
		// immediately. Wait for route settlement explicitly before the fixture runs
		// its post-test accessibility audit.
		await expect(page).toHaveTitle('GHSCI — Analysis');
		// Whole-city results alone paint nothing, so the list offers none of them.
		const options = page.getByRole('complementary', { name: 'Indicators' }).getByRole('option');
		if (scenario.hasRenderableResults) await expect(options.first()).toBeVisible();
		else await expect(options).toHaveCount(0);
		await expect(page.getByRole('button', { name: 'Input layers' })).toHaveCount(
			scenario.hasLayers ? 1 : 0
		);
		await expect(page.getByRole('button', { name: 'Downloads' })).toHaveCount(
			scenario.hasLayers || scenario.hasRenderableResults ? 1 : 0
		);
	});
}

test('the comparison shows the city with others, side by side', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_without_map_results);
	await page.goto(`/compare?projects=${FIXTURE_PROJECT_ID}`);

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

/** A value tile of a grid raster. */
const GRID_TILE = /\/rasters\/[0-9a-f]{64}\/\d+\/\d+\/\d+\.png$/;

test('a grid result reads its summary and its value tiles, never per-cell values', async ({
	page
}) => {
	const requests: string[] = [];
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current, requests);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	// The legend mounts only once a frame is painted, which is what proves the
	// values round-trip finished: the summary has arrived and the scale is built.
	await expect(page.getByTestId('results-legend')).toBeVisible();

	const valueRequests = requests.filter((request) => request.includes('/indicator-results/'));
	expect(valueRequests.length).toBeGreaterThan(0);
	expect(valueRequests.every(isBoundedValueRead)).toBe(true);
	await expect.poll(() => requests.some((request) => GRID_TILE.test(request))).toBe(true);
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

const FRESH_FOOD = 'Access to fresh food';
const TRANSIT = 'Access to public transport';
type Cell = (typeof GRID_FIXTURE.cells)[number];

/** The class a value falls in: the fixture's summary is 0 to 100, so its five
 *  quantile classes break at every 20, and a value at a break is in the class
 *  above it. */
const classOf = (value: number) => [20, 40, 60, 80].filter((stop) => stop <= value).length;

/** Every third cell with a value: 20 of them, across every row of the grid. */
const SAMPLED = GRID_FIXTURE.cells
	.filter((cell) => Number.isFinite(cell.values.access_to_fresh_food))
	.filter((_, index) => index % 3 === 0)
	.slice(0, 20);
/** The cell outside the reporting scope. */
const OUTSIDE = GRID_FIXTURE.cells.find(
	(cell) => !Number.isFinite(cell.values.access_to_fresh_food)
)!;

test('a grid indicator paints its classes and hover shows the cell value', async ({ page }) => {
	// Each cell is painted its value's class colour (`openGrid` waits for that),
	// and the cell outside the reporting scope is not painted at all.
	expect(SAMPLED).toHaveLength(20);
	expect(new Set(SAMPLED.map((cell) => classOf(cell.values.access_to_fresh_food))).size).toBe(5);
	const at = await openGrid(page);
	const centre = (cell: Cell) => at(gridPoint(cell.col + 0.5, cell.row + 0.5));
	const colours = await legendColours(page, FRESH_FOOD);
	expect(await classesAt(page, [centre(OUTSIDE)], colours)).toEqual([null]);

	// Hover reads the cell's own value, and outlines that cell: its north edge turns
	// the hover accent once the pointer is on it.
	const accent = await hoverAccent(page);
	for (const cell of SAMPLED.filter((_, index) => index % 2 === 0)) {
		const edge = at(gridPoint(cell.col + 0.5, cell.row));
		await page.mouse.move(0, 0);
		await expect.poll(() => accentNear(page, edge, accent)).toBe(false);
		const point = centre(cell);
		await page.mouse.move(point.x, point.y);
		await expect.poll(() => tooltipValue(page, FRESH_FOOD)).toBe(cell.values.access_to_fresh_food);
		await expect.poll(() => accentNear(page, edge, accent)).toBe(true);
	}
	const outside = centre(OUTSIDE);
	await page.mouse.move(outside.x, outside.y);
	await expect(page.getByTestId('feature-tooltip')).toHaveCount(0);
});

test("the legend's opacity fades the painted surface", async ({ page }) => {
	// The map has no basemap here, so a cell's alpha is the surface's own opacity.
	const at = await openGrid(page);
	const point = at(gridPoint(SAMPLED[0].col + 0.5, SAMPLED[0].row + 0.5));
	const alpha = async () => (await pixelsAt(page, [point]))[0][3];
	const before = await alpha();
	expect(before).toBeGreaterThan(0);

	await page.getByTestId('results-legend').getByRole('button', { name: 'Layer opacity' }).click();
	const slider = page.getByRole('slider', { name: 'Layer opacity' });
	await slider.focus();
	await page.keyboard.press('Home'); // 10 %, the least
	await expect(page.getByRole('dialog')).toContainText('10%');
	await expect.poll(alpha).toBeLessThan(before / 4);
	expect(await alpha()).toBeGreaterThan(0);
	await page.keyboard.press('End'); // 100 %
	await expect.poll(alpha).toBeGreaterThan(before);
	await page.keyboard.press('Escape');
});

test('a metric left and chosen again paints again (A→B→A)', async ({ page }, testInfo) => {
	// A result set's raster is unmounted when another is chosen and mounted again,
	// under the same source id, when it is chosen back: its tiles must draw again.
	const requests: string[] = [];
	const at = await openGrid(page, requests);
	// A cell whose two metrics are in different classes, so each paints differently.
	const cell = SAMPLED.find(
		(each) =>
			classOf(each.values.access_to_fresh_food) !== classOf(each.values.access_to_public_transport)
	)!;
	const point = at(gridPoint(cell.col + 0.5, cell.row + 0.5));
	const freshKey = /rasters\/([0-9a-f]{64})\.json/.exec(GRID_RASTER_URLS[FRESH_FOOD_SET])![1];
	const freshTiles = () => requests.filter((r) => r.includes(`/rasters/${freshKey}/`)).length;

	const paints = async (metric: string, slug: string) => {
		const colours = await legendColours(page, metric);
		await expect
			.poll(() => classesAt(page, [point], colours))
			.toEqual([classOf(cell.values[slug])]);
	};
	await paints(FRESH_FOOD, 'access_to_fresh_food');
	const first = freshTiles();
	await pickMetric(page, TRANSIT);
	await paints(TRANSIT, 'access_to_public_transport');
	await pickMetric(page, FRESH_FOOD);
	await paints(FRESH_FOOD, 'access_to_fresh_food');
	testInfo.annotations.push({
		type: 'A→B→A',
		description: `fresh-food tiles requested ${first} times on first paint, ${freshTiles() - first} more on its return`
	});
	await page.mouse.move(point.x, point.y);
	await expect.poll(() => tooltipValue(page, FRESH_FOOD)).toBe(cell.values.access_to_fresh_food);
});

test("a metric switch never draws a frame of one metric's tiles in the other's classes", async ({
	page
}) => {
	// Each cell may show its fresh-food class or its transport class: any other colour
	// is one raster's codes under the other's stops, and none is a blank map. Every frame drawn during the switch is read, not just the last.
	const at = await openGrid(page);
	const cells = SAMPLED.filter(
		(cell) =>
			classOf(cell.values.access_to_fresh_food) !== classOf(cell.values.access_to_public_transport)
	);
	expect(cells.length).toBeGreaterThan(3);
	const points = cells.map((cell) => at(gridPoint(cell.col + 0.5, cell.row + 0.5)));
	const fresh = await legendColours(page, FRESH_FOOD);
	await page.evaluate((points) => {
		const canvas = document.querySelector<HTMLCanvasElement>('canvas.maplibregl-canvas')!;
		const gl = canvas.getContext('webgl2')!;
		const rect = canvas.getBoundingClientRect();
		const scale = canvas.width / rect.width;
		const frames: number[][][] = [];
		const record = { frames, on: true };
		Object.assign(window, { __switchFrames: record });
		const pixel = new Uint8Array(4);
		const sample = () => {
			if (!record.on) return;
			frames.push(
				points.map(({ x, y }) => {
					gl.readPixels(
						Math.round((x - rect.left) * scale),
						Math.round(canvas.height - (y - rect.top) * scale),
						1,
						1,
						gl.RGBA,
						gl.UNSIGNED_BYTE,
						pixel
					);
					return [...pixel];
				})
			);
			requestAnimationFrame(sample);
		};
		requestAnimationFrame(sample);
	}, points);
	await pickMetric(page, TRANSIT);
	const transit = await legendColours(page, TRANSIT);
	await expect
		.poll(() => classesAt(page, points, transit))
		.toEqual(cells.map((cell) => classOf(cell.values.access_to_public_transport)));
	const frames = await page.evaluate(() => {
		const record = (window as unknown as { __switchFrames: { frames: number[][][]; on: boolean } })
			.__switchFrames;
		record.on = false;
		return record.frames;
	});
	expect(frames.length).toBeGreaterThan(1);
	const rgb = (swatch: string) => swatch.match(/\d+/g)!.map(Number);
	const near = (colour: number[], swatch: string) =>
		rgb(swatch).every((c, k) => Math.abs(c - colour[k]) <= 3);
	const wrong = frames.flatMap((frame, index) =>
		frame.flatMap(([r, g, b, a], k) => {
			const colour = [r, g, b].map((c) => (c * 255) / a);
			const cell = cells[k].values;
			const own =
				near(colour, fresh[classOf(cell.access_to_fresh_food)]) ||
				near(colour, transit[classOf(cell.access_to_public_transport)]);
			return own ? [] : [{ frame: index, cell: k, colour }];
		})
	);
	expect(wrong).toEqual([]);
});

/** The fresh-food result set, the one the map paints first. */
const FRESH_FOOD_SET = '00000000-0000-4000-8000-000000000002';

/** How many times the map has gone idle: every tile loaded, the frame drawn. */
const mapIdles = (page: Page) =>
	page.locator('.maplibregl-map').getAttribute('data-idle-count').then(Number);

/** The list names a row by its short label; the legend and card use the full one. */
const ROW_LABEL: Record<string, string> = {
	[FRESH_FOOD]: 'Fresh food',
	[TRANSIT]: 'Public transport'
};

async function pickMetric(page: Page, name: string): Promise<void> {
	await page
		.getByTestId('indicators-panel')
		.getByRole('option', { name: ROW_LABEL[name] ?? name })
		.click();
}

type Point = { x: number; y: number };

/** Where the map draws a lng/lat on the page. The map frames the study area as
 *  `BaseMap` fits it (`MAP_FIT`) and stays there, so the camera is known without
 *  reading it: Web Mercator, 512-px world tiles. */
async function projector(page: Page): Promise<(lngLat: [number, number]) => Point> {
	await expect(page.getByTestId('results-legend')).toBeVisible();
	const box = (await page.locator('canvas.maplibregl-canvas').boundingBox())!;
	const mercator = ([lng, lat]: [number, number]) => [
		(lng + 180) / 360,
		0.5 - Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360)) / (2 * Math.PI)
	];
	const ring = STUDY_AREA.coordinates[0] as [number, number][];
	const [west, north] = mercator(ring[3]);
	const [east, south] = mercator(ring[1]);
	const scale = Math.min(
		(box.width - 2 * MAP_FIT.padding) / (east - west),
		(box.height - 2 * MAP_FIT.padding) / (south - north),
		512 * 2 ** MAP_FIT.maxZoom
	);
	return (lngLat) => {
		const [x, y] = mercator(lngLat);
		return {
			x: box.x + box.width / 2 + (x - (west + east) / 2) * scale,
			y: box.y + box.height / 2 + (y - (north + south) / 2) * scale
		};
	};
}

/** The analysis page on the grid, once the map has framed it and painted fresh
 *  food over it, class by class: where `at` puts each cell is where it is drawn,
 *  and a pointer moved now is not lost to the camera's landing. */
async function openGrid(page: Page, requests?: string[], scenario = ARTIFACT_SCENARIOS.current) {
	await preserveDrawing(page);
	await installArtifactFixture(page, scenario, requests);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	const at = await projector(page);
	const colours = await legendColours(page, FRESH_FOOD);
	await expect
		.poll(() =>
			classesAt(
				page,
				SAMPLED.map((cell) => at(gridPoint(cell.col + 0.5, cell.row + 0.5))),
				colours
			)
		)
		.toEqual(SAMPLED.map((cell) => classOf(cell.values.access_to_fresh_food)));
	// The curtain takes pointer events until the first idle; a move before that never reaches the map.
	await expect(page.getByTestId('map-curtain')).toHaveAttribute('data-revealed', 'true');
	return at;
}

/** The legend's class colours, first class first, once it keys `metric`. */
async function legendColours(page: Page, metric: string): Promise<string[]> {
	const table = page
		.getByTestId('results-legend')
		.getByRole('table', { name: `${metric} by class` });
	await expect(table).toBeAttached();
	return table.evaluate((element) =>
		[...element.querySelectorAll('tbody tr span[style]')].map(
			(swatch) => getComputedStyle(swatch).backgroundColor
		)
	);
}

/** The map's last frame at each point: premultiplied RGBA, as WebGL reads it. */
function pixelsAt(page: Page, points: Point[], radius = 0): Promise<number[][]> {
	return page.evaluate(
		({ points, radius }) => {
			const canvas = document.querySelector<HTMLCanvasElement>('canvas.maplibregl-canvas')!;
			const gl = canvas.getContext('webgl2')!;
			const rect = canvas.getBoundingClientRect();
			const scale = canvas.width / rect.width;
			const pixel = new Uint8Array(4);
			return points.flatMap(({ x, y }) => {
				const out: number[][] = [];
				for (let dx = -radius; dx <= radius; dx += 1)
					for (let dy = -radius; dy <= radius; dy += 1) {
						gl.readPixels(
							Math.round((x - rect.left) * scale) + dx,
							Math.round(canvas.height - (y - rect.top) * scale) + dy,
							1,
							1,
							gl.RGBA,
							gl.UNSIGNED_BYTE,
							pixel
						);
						out.push([...pixel]);
					}
				return out;
			});
		},
		{ points, radius }
	);
}

/** The legend class painted at each point: the swatch the pixel's colour
 *  (un-premultiplied) matches to within the blend's rounding, `null` where
 *  nothing is painted and -1 for a colour no class has. */
async function classesAt(page: Page, points: Point[], swatches: string[]) {
	const rgb = swatches.map((swatch) => swatch.match(/\d+/g)!.map(Number));
	return (await pixelsAt(page, points)).map(([r, g, b, a]) => {
		if (a === 0) return null;
		const colour = [r, g, b].map((c) => (c * 255) / a);
		return rgb.findIndex((swatch) => swatch.every((c, k) => Math.abs(c - colour[k]) <= 3));
	});
}

/** The hover outline's colour in the current theme, as RGB: `HOVER_ACCENT` in
 *  `paint.ts`, copied because Playwright cannot load that module (its `#lib/…js`
 *  imports resolve to files that exist only as `.ts`). */
function hoverAccent(page: Page): Promise<number[]> {
	return page.evaluate(() =>
		document.documentElement.classList.contains('dark') ? [248, 250, 252] : [15, 23, 42]
	);
}

/** Whether the hover outline is drawn within 2 px of `point`. */
async function accentNear(page: Page, point: Point, accent: number[]): Promise<boolean> {
	return (await pixelsAt(page, [point], 2)).some(
		([r, g, b, a]) => a > 200 && Math.hypot(r - accent[0], g - accent[1], b - accent[2]) < 24
	);
}

/** The value the `metric` card shows, `null` while none does. */
async function tooltipValue(page: Page, metric: string): Promise<number | null> {
	const card = page.getByTestId('feature-tooltip').filter({ hasText: metric });
	if (!(await card.count())) return null;
	return Number.parseFloat((await card.locator('dd').first().textContent()) ?? '');
}

test('a still pointer reads the metric switched to', async ({ page }) => {
	const at = await openGrid(page);
	const cell = SAMPLED[5];
	const point = at(gridPoint(cell.col + 0.5, cell.row + 0.5));
	await page.mouse.move(point.x, point.y);
	await expect.poll(() => tooltipValue(page, FRESH_FOOD)).toBe(cell.values.access_to_fresh_food);

	// Chosen from the keyboard, so the pointer never moves: only what is drawn under
	// it changes, and the card follows. The list is a combobox: type to the row,
	// Enter picks the highlighted option.
	await page
		.getByTestId('indicators-panel')
		.getByRole('combobox', { name: 'Indicators' })
		.fill('public transport');
	await page.keyboard.press('Enter');
	await expect.poll(() => tooltipValue(page, TRANSIT)).toBe(cell.values.access_to_public_transport);
});

test('a value that could not be loaded is said so, and a still pointer gets it later', async ({
	page
}) => {
	const at = await openGrid(page);
	const down = (url: URL) => GRID_TILE.test(url.pathname);
	await page.route(down, (route) => route.fulfill({ status: 503 }));
	const cell = SAMPLED[5];
	const point = at(gridPoint(cell.col + 0.5, cell.row + 0.5));
	await page.getByRole('region', { name: 'Map' }).focus();
	await page.keyboard.press('Enter');
	await expect(page.getByTestId('map-card-live')).toHaveText(
		'The value here could not be loaded. Try again.'
	);
	await page.mouse.move(point.x, point.y);
	// Asked for again on its own, the server still down: the message is the only card.
	await page.waitForResponse((response) => down(new URL(response.url())));
	const card = page.getByTestId('feature-tooltip');
	await expect(card).toHaveText('The value here could not be loaded. Try again.');
	await expectNoViolations(page, 'the message that a value could not be loaded');
	await card.getByRole('button', { name: 'Close' }).click();
	await expect(card).toHaveCount(0);
	await page.mouse.move(point.x, point.y);

	// The server is back: the card comes with no move.
	await page.unroute(down);
	await expect.poll(() => tooltipValue(page, FRESH_FOOD)).toBe(cell.values.access_to_fresh_food);
});

test('a click is answered while every value tile hangs', async ({ page }) => {
	const at = await openGrid(page);
	await page.route(
		(url) => GRID_TILE.test(url.pathname),
		() => {}
	);
	await pickMetric(page, TRANSIT);
	const point = at(gridPoint(SAMPLED[5].col + 0.5, SAMPLED[5].row + 0.5));
	await page.mouse.click(point.x, point.y);
	// The value's own timeout (10 s) settles it: the map is never idle.
	await expect(page.getByTestId('feature-tooltip')).toHaveText(
		'The value here could not be loaded. Try again.'
	);
	await page.keyboard.press('Escape');
	await expect(page.getByTestId('feature-tooltip')).toHaveCount(0);
});

test('a pinned card says it is being updated while every value tile hangs, then gives up', async ({
	page
}) => {
	// The value's timeout, ten times shorter: the card waits for four of them.
	await page.addInitScript(() => {
		const timeout = AbortSignal.timeout.bind(AbortSignal);
		AbortSignal.timeout = (ms) => timeout(ms / 10);
	});
	const at = await openGrid(page);
	const cell = SAMPLED[5];
	const point = at(gridPoint(cell.col + 0.5, cell.row + 0.5));
	await page.mouse.click(point.x, point.y);
	await page.mouse.move(0, 0);
	const card = page.getByTestId('feature-tooltip');
	const live = page.getByTestId('map-card-live');
	const updating = 'This value is being updated.';
	await expect(card).toContainText(FRESH_FOOD);
	await expect(card).not.toContainText(updating);

	await page.route(
		(url) => GRID_TILE.test(url.pathname),
		() => {}
	);
	await pickMetric(page, TRANSIT);
	await expect(card).toContainText(updating);
	await expect(card).toContainText(FRESH_FOOD);
	await expect(live).toContainText(updating);
	await expectNoViolations(page, 'a pinned card being updated');

	// Four tries of 1 s, 5 s apart.
	await expect(card).toHaveText('The value here could not be loaded. Try again.', {
		timeout: 30_000
	});
	await expect(live).toHaveText('The value here could not be loaded. Try again.');
});

const isTileJson = (url: URL) => /\/rasters\/[0-9a-f]{64}\.json$/.test(url.pathname);

for (const ndvi of [false, true])
	test(`a pinned card waits for the new metric's raster${ndvi ? ', not reading the one under it' : ''}`, async ({
		page
	}) => {
		const at = await openGrid(page, undefined, ARTIFACT_SCENARIOS.current_satellite);
		if (ndvi) {
			await page.getByRole('button', { name: 'Input layers' }).click();
			const idles = await mapIdles(page);
			await page.getByRole('checkbox', { name: 'Show NDVI, year' }).check();
			await expect.poll(() => mapIdles(page)).toBeGreaterThan(idles);
			// Close the layers popover; the list stays in the side panel.
			await page.keyboard.press('Escape');
		}
		const cell = GRID_FIXTURE.cells.find(({ row, col }) => row === 4 && col === 5)!;
		const point = at(gridPoint(cell.col + 0.5, cell.row + 0.5));
		await page.mouse.click(point.x, point.y);
		await page.mouse.move(0, 0);
		const card = page.getByTestId('feature-tooltip');
		await expect(card).toContainText(FRESH_FOOD);

		let release = () => {};
		const held = new Promise<void>((resolve) => (release = resolve));
		await page.route(isTileJson, async (route) => {
			await held;
			await route.fallback();
		});
		await pickMetric(page, TRANSIT);
		// The old raster goes, and the map settles without the new one.
		await expect(card).toContainText('This value is being updated.');
		await page.waitForTimeout(1_000);
		await expect(card).toContainText('This value is being updated.');
		await expect(card).toContainText(FRESH_FOOD);
		release();
		await expect
			.poll(() => tooltipValue(page, TRANSIT))
			.toBe(cell.values.access_to_public_transport);
		await expect(card).not.toContainText('This value is being updated.');
	});

test('a pinned card closes when the new metric has no value there, over an input too', async ({
	page
}) => {
	const at = await openGrid(page, undefined, ARTIFACT_SCENARIOS.current_satellite);
	await page.getByRole('button', { name: 'Input layers' }).click();
	const idles = await mapIdles(page);
	await page.getByRole('checkbox', { name: 'Show NDVI, year' }).check();
	await expect.poll(() => mapIdles(page)).toBeGreaterThan(idles);
	// Close the layers popover; the list stays in the side panel.
	await page.keyboard.press('Escape');
	const point = at(gridPoint(5.5, 4.5));
	await page.mouse.click(point.x, point.y);
	await page.mouse.move(0, 0);
	const card = page.getByTestId('feature-tooltip');
	await expect(card).toContainText(FRESH_FOOD);

	// The next metric has no value anywhere: an empty tile.
	await page.route(
		(url) => GRID_TILE.test(url.pathname),
		(route) => route.fulfill({ status: 204 })
	);
	await pickMetric(page, TRANSIT);
	await expect(card).toHaveCount(0);
	await page.waitForTimeout(500);
	await expect(card).toHaveCount(0);
	await expect(page.getByTestId('map-card-live')).toBeEmpty();

	// Asked again, the place reads what is drawn there.
	await page.mouse.click(point.x, point.y);
	await expect(card).toContainText('NDVI, year');
});

test("a pinned card being updated keeps its own unit, not the new metric's", async ({ page }) => {
	const at = await openGrid(page, undefined, {
		...ARTIFACT_SCENARIOS.current,
		transitUnit: '% with access'
	});
	const cell = SAMPLED[5];
	const point = at(gridPoint(cell.col + 0.5, cell.row + 0.5));
	await page.mouse.click(point.x, point.y);
	await page.mouse.move(0, 0);
	const card = page.getByTestId('feature-tooltip');
	const live = page.getByTestId('map-card-live');
	await expect(card).toContainText(FRESH_FOOD);
	const value = await card.locator('dd').textContent();
	expect(value).toMatch(/^[\d.]+ access score \(0–100\)$/);

	let release = () => {};
	const held = new Promise<void>((resolve) => (release = resolve));
	await page.route(isTileJson, async (route) => {
		await held;
		await route.fallback();
	});
	await pickMetric(page, TRANSIT);
	const updating = 'This value is being updated.';
	await expect(card).toContainText(updating);
	expect((await card.innerText()).split(/\s*\n\s*/)).toEqual([
		FRESH_FOOD,
		'Value',
		value,
		updating
	]);
	await expect(live).toHaveText(`${FRESH_FOOD}. Value: ${value}. ${updating}`);
	release();
	await expect(card).toContainText(TRANSIT);
	await expect(card.locator('dd')).toHaveText(/^\d+\.\d % with access$/);
});

test("a pinned card closes when the new metric's raster cannot be had", async ({ page }) => {
	const at = await openGrid(page);
	const point = at(gridPoint(SAMPLED[5].col + 0.5, SAMPLED[5].row + 0.5));
	await page.mouse.click(point.x, point.y);
	await page.mouse.move(0, 0);
	const card = page.getByTestId('feature-tooltip');
	await expect(card).toContainText(FRESH_FOOD);
	let release = () => {};
	const held = new Promise<void>((resolve) => (release = resolve));
	await page.route(isTileJson, async (route) => {
		await held;
		await route.fulfill({ status: 404, json: { detail: 'No such raster.' } });
	});
	await pickMetric(page, TRANSIT);
	await page.waitForTimeout(1_000);
	await expect(card).toContainText('This value is being updated.');
	release();
	await expect(card).toHaveCount(0);
});

test('hiding the result closes its card, though its tiles hang', async ({ page }) => {
	const at = await openGrid(page);
	const point = at(gridPoint(SAMPLED[5].col + 0.5, SAMPLED[5].row + 0.5));
	await page.mouse.click(point.x, point.y);
	await page.mouse.move(0, 0);
	const card = page.getByTestId('feature-tooltip');
	await expect(card).toContainText(FRESH_FOOD);
	await page.route(
		(url) => GRID_TILE.test(url.pathname),
		() => {}
	);
	await pickMetric(page, TRANSIT);
	await expect(card).toContainText('This value is being updated.');
	await page
		.getByTestId('results-legend')
		.getByRole('button', { name: 'Hide indicator layer' })
		.click();
	await expect(card).toHaveCount(0);
	// Shown again for the page's accessibility audit: a hidden legend is dimmed.
	await page
		.getByTestId('results-legend')
		.getByRole('button', { name: 'Show indicator layer' })
		.click();
});

/** The grid with the open spaces drawn under the result, and a point on one. */
async function openGridOverParks(page: Page): Promise<Point> {
	const at = await openGrid(page, undefined, {
		...ARTIFACT_SCENARIOS.current,
		openSpaces: 4
	});
	await page.getByRole('button', { name: 'Input layers' }).click();
	await page.getByRole('checkbox', { name: 'Show Open spaces' }).check();
	// Switched on later it is drawn on top; after a reload it is under the result.
	await page.reload();
	await expect(page.getByTestId('results-legend')).toBeVisible();
	await expect(page.getByTestId('map-curtain')).toHaveAttribute('data-revealed', 'true');
	return at(gridPoint(1.5, 2.5));
}

test('a pinned card being updated is the only card, over a park too', async ({ page }) => {
	const point = await openGridOverParks(page);
	const card = page.getByTestId('feature-tooltip');
	await page.mouse.click(point.x, point.y);
	await expect(card).toContainText(FRESH_FOOD);
	let release = () => {};
	const held = new Promise<void>((resolve) => (release = resolve));
	await page.route(isTileJson, async (route) => {
		await held;
		await route.fallback();
	});
	await pickMetric(page, TRANSIT);
	await expect(card).toContainText('This value is being updated.');
	// Back over the same park, beside the pin.
	await page.mouse.move(point.x + 4, point.y + 4);
	await page.waitForTimeout(300);
	await expect(card).toHaveCount(1);
	await expect(card).toContainText(FRESH_FOOD);
	release();
	await expect(card).toContainText(TRANSIT);
});

test('the message that a value could not be loaded is the only card, over a park too', async ({
	page
}) => {
	const point = await openGridOverParks(page);
	const card = page.getByTestId('feature-tooltip');

	await page.route(
		(url) => GRID_TILE.test(url.pathname),
		(route) => route.fulfill({ status: 503 })
	);
	await page.mouse.click(point.x, point.y);
	const message = 'The value here could not be loaded. Try again.';
	await expect(card.filter({ hasText: message })).toHaveCount(1);
	await expect(card).toHaveCount(1);
	// Still over the same park.
	await page.mouse.move(point.x + 4, point.y + 4);
	await page.waitForTimeout(300);
	await expect(card).toHaveText(message);
});

test('a pointer that slides onto its own hover card reads the cell under it', async ({ page }) => {
	const at = await openGrid(page);
	// The card stands above its cell, over the next one up.
	const [from, to] = [5, 4].map((row) =>
		GRID_FIXTURE.cells.find((cell) => cell.row === row && cell.col === 3)!
	);
	const [start, end] = [from, to].map((cell) => at(gridPoint(cell.col + 0.5, cell.row + 0.5)));
	await page.mouse.move(start.x, start.y);
	await expect.poll(() => tooltipValue(page, FRESH_FOOD)).toBe(from.values.access_to_fresh_food);
	const card = (await page.getByTestId('feature-tooltip').boundingBox())!;
	expect(end.x > card.x && end.x < card.x + card.width).toBe(true);
	expect(end.y > card.y && end.y < card.y + card.height).toBe(true);

	// One move, then at rest.
	await page.mouse.move(end.x, end.y);
	await expect.poll(() => tooltipValue(page, FRESH_FOOD)).toBe(to.values.access_to_fresh_food);
});

test('a click pins the card: it stays when the pointer leaves, and Escape or Close shuts it', async ({
	page
}) => {
	const at = await openGrid(page);
	const cell = SAMPLED[5];
	const point = at(gridPoint(cell.col + 0.5, cell.row + 0.5));
	await page.mouse.move(point.x, point.y);
	await expect.poll(() => tooltipValue(page, FRESH_FOOD)).toBe(cell.values.access_to_fresh_food);
	const card = page.getByTestId('feature-tooltip');

	// Off the map, the pinned card stays, reads the cell, and a screen reader hears it.
	await page.mouse.click(point.x, point.y);
	await page.mouse.move(0, 0);
	await expect(card).toHaveCount(1);
	await expect(card.locator('dd').first()).toHaveText(
		new RegExp(`^${cell.values.access_to_fresh_food}`)
	);
	await expect(page.getByTestId('map-card-live')).toContainText(FRESH_FOOD);
	await expectNoViolations(page, 'a pinned map card');

	await page.keyboard.press('Escape');
	await expect(card).toHaveCount(0);

	await page.mouse.click(point.x, point.y);
	await page.mouse.move(0, 0);
	await card.getByRole('button', { name: 'Close' }).click();
	await expect(card).toHaveCount(0);
});

test('hover survives a basemap switch', async ({ page }) => {
	const at = await openGrid(page);

	const trigger = page.getByRole('button', { name: 'Map display' });
	await trigger.click();
	await page.getByRole('menuitemradio', { name: 'Bright' }).click();
	await trigger.click();
	await expect(page.getByRole('menuitemradio', { name: 'Bright' })).toBeChecked();
	await page.keyboard.press('Escape');
	// Gone, not closing: a pointer moved over a closing menu never reaches the map.
	await expect(page.getByRole('menu')).toHaveCount(0);

	const cell = SAMPLED[5];
	const point = at(gridPoint(cell.col + 0.5, cell.row + 0.5));
	await page.mouse.move(point.x, point.y);
	await expect.poll(() => tooltipValue(page, FRESH_FOOD)).toBe(cell.values.access_to_fresh_food);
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
		.getByRole('option', { name: /Public transport/ })
		.click();

	expect((await abandoned).failure()?.errorText).toBe('net::ERR_ABORTED');
	release();
	// And the metric chosen instead still paints.
	await expect(page.getByTestId('results-legend')).toBeVisible();
});

test('the side panel drills into Downloads and back; the layers open from the map', async ({
	page
}) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);

	const side = page.getByRole('complementary', { name: 'Indicators' });
	await expect(side.getByRole('combobox', { name: 'Indicators' })).toBeVisible();
	await side.getByRole('button', { name: 'Downloads' }).click();
	await expect(side.getByRole('heading', { name: 'Downloads' })).toBeVisible();
	await side.getByRole('button', { name: 'Indicators' }).click();
	await expect(side.getByRole('combobox', { name: 'Indicators' })).toBeVisible();

	await page.getByRole('button', { name: 'Input layers' }).click();
	await expect(
		page.getByRole('dialog').getByRole('searchbox', { name: 'Map layers' })
	).toBeVisible();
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
	await page.getByRole('button', { name: 'Downloads' }).click();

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
	await page.getByRole('button', { name: 'Downloads' }).click();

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

test('the report downloads from the city profile', async ({ page }) => {
	await installArtifactFixture(page, {
		...ARTIFACT_SCENARIOS.current_without_map_results,
		reports: REPORTS
	});
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);
	await page.getByRole('button', { name: 'Full spatial report (PDF)' }).click();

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
	const trigger = page.getByRole('button', { name: 'Map display' });

	await trigger.focus();
	await page.keyboard.press('Enter');
	const menu = page.getByRole('menu');
	// Two named groups: the view, then the basemap.
	await expect(menu.getByRole('group', { name: 'View', exact: true }).first()).toBeVisible();
	await expect(menu.getByRole('group', { name: 'Basemap', exact: true }).first()).toBeVisible();
	await expect(menu.getByRole('menuitemradio')).toHaveText([
		'2D',
		'Tilted',
		'3D buildings',
		'Dark',
		'Positron',
		'Bright',
		'Liberty',
		'Fiord'
	]);
	await expect(page.getByRole('menuitemradio', { name: 'Positron' })).toBeChecked();
	// The open menu is a state the end-of-test audit never sees.
	await expectNoViolations(page, 'basemap menu open');

	// Focus enters on the first view; five steps down is Bright.
	await expect(page.getByRole('menuitemradio', { name: '2D' })).toBeFocused();
	await page.keyboard.press('ArrowDown');
	for (let i = 0; i < 4; i++) await page.keyboard.press('ArrowDown');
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
	// The settled page: a list that scrolls its first row into view as it loads
	// makes the browser start Tab from that row, past the link and the top bar.
	await expect(page.getByRole('option').first()).toHaveAttribute('data-selected');
	await page.waitForTimeout(100); // that scroll follows the selection by a tick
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

	test('in Spanish the pilot slice reads Spanish', async ({ page }) => {
		const spanish = async (
			scenario: (typeof ARTIFACT_SCENARIOS)[keyof typeof ARTIFACT_SCENARIOS]
		) => {
			await installArtifactFixture(page, scenario);
			await page.addInitScript(() => localStorage.setItem('ghsci_ui_language', 'es'));
		};
		// The Overview: the city profile and its actions.
		await spanish(ARTIFACT_SCENARIOS.current_without_map_results);
		await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);
		await expect(page.getByRole('button', { name: 'Sobre estas cifras' })).toBeVisible();
		await expect(page.getByRole('link', { name: 'Explorar en Análisis' }).first()).toBeVisible();

		// Analysis: the tools' names and the page's title.
		// The newer routes win; the older stay for the tiles the Overview still asks for.
		await spanish(ARTIFACT_SCENARIOS.current);
		await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
		const side = page.getByRole('complementary', { name: 'Indicadores' });
		await expect(side.getByRole('button', { name: 'Descargas' })).toBeVisible();
		await expect(page.getByRole('button', { name: 'Capas de entrada' })).toBeVisible();
		await expect(page).toHaveTitle('GHSCI — Análisis');

		await page.goto('/preferences');
		await expect(page.getByRole('heading', { level: 1, name: 'Idioma' })).toBeVisible();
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

test('the Data page lists the sources of the results, and opens each on how to cite it', async ({
	page
}) => {
	// Ends on open rows, so the end-of-test audit covers them as well.
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	const snapshot = {
		id: '01a1110f-0000-7000-8000-000000000001',
		label: 'City in 2026',
		saved_at: '2026-12-22T10:00:00Z',
		results_at: '2026-12-20T10:00:00Z',
		size_bytes: 38_000_000
	};
	await page.route('**/api/v1/projects/*/city-snapshots', (route) =>
		route.fulfill({ json: [snapshot] })
	);
	await page.route(`**/api/v1/projects/*/city-snapshots/${snapshot.id}`, (route) =>
		route.fulfill({
			json: {
				...snapshot,
				...{
					target_year: 2026,
					code_versions: ['6566f17/0.1.0'],
					inputs: [
						{
							role: 'osm',
							title: 'OpenStreetMap',
							describes: '2026-12-16',
							projection: false,
							release: 'Geofabrik_nord-ovest',
							retrieved_at: '2026-12-17T09:52:25.245299Z',
							url: 'https://download.geofabrik.de/europe/italy/nord-ovest-latest.osm.pbf',
							sha256: 'ecd04790656e3312b986dbbe92edf2a9a894a6b8d460b98b577e75a41a21bb22',
							scene_ids: []
						},
						{
							role: 'raster_grid',
							title: 'GHSL GHS-POP R2023A (100 m)',
							describes: '2025',
							projection: true,
							release: 'R2023A',
							retrieved_at: '2026-12-17T09:52:41.373031Z',
							url: 'https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A/GHS_POP_E2025_GLOBE_R2023A_54009_100/V1-0/tiles/GHS_POP_E2025_GLOBE_R2023A_54009_100_V1_0_R4_C19.zip',
							sha256: '336b9c4422d19507014a3f4862949ed964036380e1e50623c8c9db349e9c802f',
							scene_ids: []
						},
						{
							role: 'landsat_hot_season',
							title: 'Landsat 8 Collection 2 Tier 1 (Level-2 and top of atmosphere)',
							describes: '2026-05-01/2026-08-31',
							projection: false,
							release: null,
							retrieved_at: '2026-12-17T11:43:45.333534Z',
							url: null,
							sha256: null,
							scene_ids: ['LC08_194029_20260501', 'LC08_194029_20260517', 'LC08_194029_20260602']
						}
					],
					files: [
						{
							path: 'reports/en.pdf',
							sha256: 'abababababababababababababababababababababababababababababababab',
							size_bytes: 5400000
						}
					],
					not_kept: []
				}
			}
		})
	);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/data`);

	await expect(page.getByText("The 3 sources behind this city's results.")).toBeVisible();
	// The three columns side by side: an ignore rule that matches this folder makes
	// Tailwind skip it, and the classes only this page uses are then never made.
	const tops = await page
		.getByRole('columnheader')
		.evaluateAll((cells) => cells.map((cell) => Math.round(cell.getBoundingClientRect().top)));
	expect(tops).toEqual([tops[0], tops[0], tops[0]]);
	await expect(page.getByText('City in 2026', { exact: true })).toBeVisible();
	await page.getByText('What it was made from').click();
	await expect(page.getByText(/2025 \(projection\) · R2023A · retrieved/)).toBeVisible();
	await page.getByRole('button', { name: /WorldPop/ }).click();
	await expect(page.getByText('worldpop_2025.tif')).toBeVisible();
	// anywhere on the row: the button covers it, so the click is meant to land there
	await page.getByText('Access, green space, urban heat').click({ force: true });
	await expect(page.getByText('399 satellite scenes')).toBeVisible();
	await expect(page.getByText('Contains modified Copernicus Sentinel data')).toBeVisible();
});

test('a project without data has no Data page', async ({ page }) => {
	const scenario = Object.values(ARTIFACT_SCENARIOS).find((s) => s.mapLayers === 'missing')!;
	await installArtifactFixture(page, scenario);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/data`);
	await expect(page).toHaveURL(`/projects/${FIXTURE_PROJECT_ID}`);
	const tabs = page.getByRole('navigation', { name: 'Project pages' }).getByRole('link');
	await expect(tabs).toHaveText(['Overview', 'Analysis']);
});

test('a satellite layer is drawn from its values, keyed, read and covered', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_satellite);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await expect(page.getByTestId('results-legend')).toBeVisible();
	const tool = page.getByRole('button', { name: 'Input layers' });
	if ((await tool.getAttribute('aria-expanded')) !== 'true') await tool.click();

	// by theme: the year's NDVI sits with the open spaces
	await expect(page.getByRole('region', { name: 'Green space' })).toBeVisible();
	const ndvi = page.getByRole('checkbox', { name: 'Show NDVI, year' });
	await expect(ndvi).not.toBeChecked();
	await ndvi.check();
	// the result on the map is above every input layer, so the row has no legend
	const legend = page.getByTestId('raster-legend-ndvi_year');
	await expect(ndvi).toBeChecked();
	await expect(legend).toHaveCount(0);

	// with the result's eye shut the layer shows, with its legend in its row
	await page
		.getByTestId('results-legend')
		.getByRole('button', { name: 'Hide indicator layer' })
		.click();
	await expect(legend.getByRole('listitem')).toHaveCount(5);
	await expect(legend).toContainText('0.20–0.40');
	// the pointer reads the pixel it is on: the east of the study area is green
	const box = (await page.locator('.maplibregl-canvas').boundingBox())!;
	await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.5);
	await page.mouse.move(box.x + box.width * 0.56, box.y + box.height * 0.5);
	await expect(page.getByTestId('feature-tooltip')).toContainText(/NDVI, year.*0\.\d\d/);

	// another basemap keeps the layer: the map takes the new style, and the pixel
	// is still read
	const idles = await mapIdles(page);
	const basemap = page.getByRole('button', { name: 'Map display' });
	await basemap.click();
	await page.getByRole('menuitemradio', { name: 'Bright' }).click();
	await expect.poll(() => mapIdles(page)).toBeGreaterThan(idles);
	await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.5);
	await page.mouse.move(box.x + box.width * 0.56, box.y + box.height * 0.5);
	await expect(page.getByTestId('feature-tooltip')).toContainText(/NDVI, year/);

	// Population on after it covers it; nothing is switched off
	// (the layers list closed when the basemap menu opened)
	if ((await tool.getAttribute('aria-expanded')) !== 'true') await tool.click();
	const population = page.getByRole('checkbox', { name: 'Show Population' });
	await population.check();
	await expect(legend).toHaveCount(0);
	await expect(ndvi).toBeChecked();
	await population.uncheck();
	await expect(legend).toBeVisible();
	// (a hidden result's legend is dimmed below the contrast the audit asks: shown
	// again, as the page was found)
	await page
		.getByTestId('results-legend')
		.getByRole('button', { name: 'Show indicator layer' })
		.click();
	await expect(legend).toHaveCount(0);
	// A value map has nothing to style. Ends with the list open, a layer shown and
	// another's Style menu open, for the end-of-test audit.
	await expect(page.getByRole('button', { name: 'Style NDVI, year' })).toHaveCount(0);
	await page
		.getByRole('button', { name: /^Style / })
		.first()
		.click();
	await expect(page.getByRole('slider')).toBeVisible();
});

/** Map canvases the page has removed and still holds, after a forced collection. */
async function heldMapCanvases(page: Page): Promise<number> {
	const cdp = await page.context().newCDPSession(page);
	await cdp.send('HeapProfiler.enable');
	for (let i = 0; i < 3; i += 1) await cdp.send('HeapProfiler.collectGarbage');
	const { result } = await cdp.send('Runtime.evaluate', {
		expression: 'HTMLCanvasElement.prototype'
	});
	const { objects } = await cdp.send('Runtime.queryObjects', {
		prototypeObjectId: result.objectId!
	});
	const { result: held } = await cdp.send('Runtime.callFunctionOn', {
		objectId: objects.objectId!,
		functionDeclaration: `function () {
			return this.filter((c) => c.classList.contains('maplibregl-canvas') && !c.isConnected).length;
		}`,
		returnByValue: true
	});
	await cdp.detach();
	return held.value as number;
}

test('a map left behind is released: visits to Analysis do not pile maps up', async ({ page }) => {
	test.setTimeout(120_000);
	await openGrid(page);
	await page.getByRole('banner').getByRole('link', { name: 'Settings' }).click();
	await expect(page).toHaveURL(/settings/);
	for (let visit = 0; visit < 5; visit += 1) {
		await page.goBack();
		await expect(page.getByTestId('map-curtain')).toHaveAttribute('data-revealed', 'true');
		await page.goForward();
		await expect(page.getByTestId('results-legend')).toHaveCount(0);
	}
	// Six maps were made and removed. The query cache may still hold the last
	// one or two through a query function; six held is a leak.
	await expect.poll(() => heldMapCanvases(page), { timeout: 20_000 }).toBeLessThanOrEqual(2);
});
