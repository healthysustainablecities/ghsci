import type { Locator, Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';
import { pixelsAt, preserveDrawing } from './painted-map';
import { FOUND } from '../../../src/lib/test/addressLookup';

// On a touch screen every button is at least 44 px each way (ui/button), and the page
// still fits the phone. A link in a sentence keeps the sentence's height.

test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

const PROJECT = `/projects/${FIXTURE_PROJECT_ID}`;

/** The controls under 44 pixels. A box is measured in fractions: 43.9999 is 44. */
const tooSmall = (controls: Locator) =>
	controls.evaluateAll((all) =>
		all
			.map((one) => ({ box: one.getBoundingClientRect(), html: one.outerHTML.slice(-120) }))
			.filter(({ box }) => box.width < 43.9 || box.height < 43.9)
			.map(({ box, html }) => `${box.width} x ${box.height}: ${html}`)
	);

for (const path of [
	'',
	'/analysis',
	'/data',
	'/settings/project',
	'/settings/project/file',
	'/settings/study-area',
	'/settings/data-sources',
	'/settings/pipeline',
	'/settings/indicators',
	'/settings/report',
	'/settings/reset'
])
	test(`buttons are big enough to touch: ${path || '/overview'}`, async ({ page }) => {
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_without_map_results);
		await page.goto(PROJECT + path);
		const buttons = page.locator(
			'main [data-slot="button"]:visible, main [data-testid$="-legend"] button:visible, header nav a'
		);
		await expect(buttons.first()).toBeVisible();
		await page.waitForLoadState('networkidle');

		// The top bar's icons keep their size: a touch reaches around them instead.
		const bar = page.getByTestId('utility-actions').locator('> *');
		const missed = await bar.evaluateAll((icons) =>
			icons.flatMap((one) => {
				const { x, y, width, height } = one.getBoundingClientRect();
				const [cx, cy] = [x + width / 2, y + height / 2];
				return [
					[-18, 0],
					[18, 0],
					[0, -20],
					[0, 20]
				]
					.filter(([dx, dy]) => !one.contains(document.elementFromPoint(cx + dx, cy + dy)))
					.map((at) => `${one.getAttribute('aria-label')} at ${at}`);
			})
		);
		expect(missed).toEqual([]);

		expect(await tooSmall(buttons)).toEqual([]);
		expect(
			await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
		).toBe(0);
	});

test('the run panel is big enough to touch, and fits the phone', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_without_map_results);
	await page.goto(`${PROJECT}/data`);
	await page.getByRole('button', { name: /Details$/ }).click();
	const sheet = page.getByRole('dialog', { name: 'Run details' });
	await expect(sheet.getByRole('heading', { level: 2, name: /./ }).last()).toBeVisible();
	expect(await tooSmall(sheet.locator('button:visible, a:visible'))).toEqual([]);
	expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBe(
		0
	);
});

/** The Analysis page with a walk on the map, settled. */
async function openWalk(page: Page, query = '') {
	await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
	await page.goto(`${PROJECT}/analysis?metric=healthcare_access${query}`);
	await expect(page.getByTestId('results-legend')).toBeVisible();
	await expect(page.getByTestId('map-curtain')).toHaveAttribute('data-revealed', 'true');
	await page.waitForLoadState('networkidle');
	return page.getByTestId('analysis-sheet');
}

test("the sheet's row of the distance is big enough to touch, in both views", async ({ page }) => {
	const sheet = await openWalk(page);
	const show = sheet.getByRole('radiogroup', { name: 'Show' });
	for (const view of ['Within', 'Distance']) {
		await show.getByRole('radio', { name: view }).tap();
		await expect(show.getByRole('radio', { name: view })).toBeChecked();
		expect(await tooSmall(show.getByRole('radio'))).toEqual([]);
		const buttons = sheet.getByRole('button');
		await expect(buttons).toHaveCount(view === 'Within' ? 3 : 1);
		expect(await tooSmall(buttons)).toEqual([]);
	}
});

test('the lines of the indicator list are big enough to touch, and fit the phone', async ({
	page
}) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto(`${PROJECT}/analysis`);
	// The bar over the map names the mapped indicator and opens the list.
	await page.getByRole('button', { name: 'Access to fresh food', exact: true }).tap();
	const lines = page.getByRole('group', { name: 'Indicators', exact: true }).getByRole('button');
	await expect(lines).toHaveCount(4); // the topic and its three
	expect(await tooSmall(lines)).toEqual([]);
	const wide = await lines.evaluateAll((all) =>
		all.filter((one) => one.scrollWidth > one.clientWidth).map((one) => one.textContent)
	);
	expect(wide).toEqual([]);
});

const apart = (a: Box, b: Box) =>
	a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y;
type Box = { x: number; y: number; width: number; height: number };

for (const [width, height] of [
	[375, 667],
	[320, 568],
	[768, 700],
	[812, 375]
])
	test(`at rest the sheet, the map's buttons and its credits stand apart: ${width} x ${height}`, async ({
		page
	}) => {
		await page.setViewportSize({ width, height });
		const sheet = await openWalk(page);
		const parts = {
			sheet,
			buttons: page.locator('[aria-label="Map controls"] > div'),
			compass: page.getByRole('button', { name: /reset north/ }),
			credits: page.locator('.maplibregl-ctrl-attrib-button')
		};
		const boxes: [string, Box][] = [];
		for (const [name, one] of Object.entries(parts)) {
			await expect(one).toBeInViewport({ ratio: 1 });
			boxes.push([name, (await one.boundingBox())!]);
		}
		for (const [i, [name, box]] of boxes.entries())
			for (const [other, second] of boxes.slice(i + 1))
				expect(apart(box, second), `${name} and ${other}`).toBe(true);
		// The key shows whole, with nothing over it.
		await expect(sheet.getByTestId('legend-bar')).toBeInViewport({ ratio: 1 });
		expect(await tooSmall(sheet.locator('button:visible'))).toEqual([]);

		const group = page.locator('[aria-label="Map controls"]');
		await group.getByRole('button', { name: 'Input layers' }).click();
		const layers = page.locator('[data-slot="popover-content"]');
		await expect(layers.getByRole('checkbox').first()).toBeVisible();
		await expect(layers).toBeInViewport({ ratio: 1 });
		await page.keyboard.press('Escape');
		await expect(layers).toHaveCount(0);
		await group.getByRole('button', { name: 'Map display' }).click();
		await expect(page.getByRole('menu')).toBeInViewport({ ratio: 1 });
	});

test.describe('with a mouse', () => {
	test.use({ hasTouch: false, isMobile: false, viewport: { width: 1280, height: 720 } });
	test("the map's buttons stay free of the open legend: 1280 x 720", async ({ page }) => {
		// Searched past the last limit: the legend then has its longest notes.
		await installArtifactFixture(page, {
			...ARTIFACT_SCENARIOS.current,
			walkingAccess: true,
			searchLimit: 3000
		});
		await page.goto(`${PROJECT}/analysis?metric=healthcare_access&view=distance`);
		const legend = page.getByTestId('results-legend');
		await expect(legend.getByText('Walking distance (km)', { exact: true })).toBeVisible();
		await legend.getByRole('button', { name: 'Classes' }).click();
		await expect(legend.getByRole('row')).toHaveCount(7);
		await expect(legend.getByText(/the search limit/)).toBeVisible();
		await expect(page.getByTestId('map-curtain')).toHaveAttribute('data-revealed', 'true');
		await expect(page.getByTestId('analysis-sheet')).toHaveCount(0);

		const group = (await page.locator('[aria-label="Map controls"]').boundingBox())!;
		for (const other of [
			legend,
			page.locator('.maplibregl-ctrl-group'),
			page.locator('[data-slot="access-distance"]')
		])
			expect(apart(group, (await other.boundingBox())!)).toBe(true);
	});

	test('the small chart of the walks leaves room above its tallest bar', async ({ page }) => {
		await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
		await page.goto(`${PROJECT}/analysis?metric=healthcare_access&view=distance`);
		const pill = page.locator('[data-slot="access-distance"]');
		await expect(pill.locator('[data-bar]').first()).toBeAttached();
		const { room, height } = await pill.evaluate((bar) => {
			const { top, height } = bar.getBoundingClientRect();
			const tops = [...bar.querySelectorAll('[data-bar]')].map(
				(one) => one.getBoundingClientRect().top
			);
			return { room: Math.min(...tops) - top, height };
		});
		expect(height).toBe(40);
		expect(room).toBeGreaterThanOrEqual(4);
	});
});

for (const [width, height, touch] of [
	[375, 667, true],
	[768, 700, true],
	[375, 667, false],
	[1280, 720, false]
] as const)
	test.describe(`${width} px, ${touch ? 'touch' : 'mouse'}`, () => {
		test.use({ viewport: { width, height }, hasTouch: touch, isMobile: touch });
		const phone = touch || width < 640;
		test('says the headline figure once: on a phone with the details', async ({ page }) => {
			await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
			await page.goto(`${PROJECT}/analysis?metric=healthcare_access`);
			await expect(page.getByTestId('results-legend')).toBeVisible();
			await expect(page.getByTestId('analysis-sheet')).toHaveCount(phone ? 1 : 0);
			const sentence = page.getByTestId('legend-headline');
			const figure = page
				.locator('[data-slot="map-range-control"]')
				.getByRole('button', { name: /^[\d.]+%$/ });
			if (!phone) await expect(figure).toBeVisible();
			else await page.getByRole('button', { name: 'Details', exact: true }).click();
			await expect(sentence).toHaveCount(phone ? 1 : 0);
			await expect(figure).toHaveCount(phone ? 0 : 1);
			if (phone) await expect(sentence).toHaveText(/% of residents live within/);
		});
	});

test('what the map says stands clear of its buttons and of the sheet', async ({ page }) => {
	await page.setViewportSize({ width: 375, height: 667 });
	const sheet = await openWalk(page);
	// Another distance, whose raster is not written yet.
	const answer = await page.evaluate(
		async (address) => (await fetch(address)).json(),
		`/api/v1${PROJECT}/access/healthcare/view?breaks=20&breaks=40&breaks=60&breaks=80`
	);
	await page.route(/\/access\/healthcare\/view/, (route) =>
		route.fulfill({ json: { ...answer, exploratory: true, raster_key: null } })
	);
	await sheet.getByRole('button', { name: '50 m more' }).tap();
	const said = (await page.getByTestId('map-blocked').boundingBox())!;
	for (const other of [sheet, page.locator('[aria-label="Map controls"] > div')])
		expect(apart(said, (await other.boundingBox())!)).toBe(true);
	const picker = page.getByRole('button', { name: 'Access to healthcare', exact: true });
	expect(apart(said, (await picker.boundingBox())!)).toBe(true);
});

for (const [width, height] of [
	[390, 844],
	[375, 667]
])
	test(`the city is framed between the picker and the sheet: ${width} x ${height}`, async ({
		page
	}) => {
		await page.setViewportSize({ width, height });
		await preserveDrawing(page);
		const sheet = await openWalk(page);
		const canvas = (await page.locator('canvas.maplibregl-canvas').boundingBox())!;
		const rows = Array.from({ length: Math.floor(canvas.height / 4) }, (_, i) => canvas.y + 4 * i);
		const columns = Array.from({ length: 9 }, (_, i) => canvas.x + ((i + 0.5) * canvas.width) / 9);
		/** The heights at which the map has painted anything: the basemap here is empty. */
		const painted = async () => {
			const points = rows.flatMap((y) => columns.map((x) => ({ x, y })));
			const pixels = await pixelsAt(page, points);
			return points.filter((_, i) => pixels[i][3] > 0).map(({ y }) => y);
		};
		await expect.poll(async () => (await painted()).length).toBeGreaterThan(0);
		const heights = await painted();
		const picker = (await page
			.getByRole('button', { name: 'Access to healthcare', exact: true })
			.boundingBox())!;
		expect(Math.min(...heights)).toBeGreaterThan(picker.y + picker.height);
		expect(Math.max(...heights)).toBeLessThan((await sheet.boundingBox())!.y);
	});

test('the Overview has its legend on one line under the map, and opens it on the screen', async ({
	page
}) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_without_map_results);
	await page.goto(PROJECT);
	const legend = page.getByTestId('profile-legend');
	const row = legend.getByRole('button');
	await expect(row).toHaveCount(1);
	await expect(row).toHaveAttribute('aria-expanded', 'false');
	const [box, line] = [(await legend.boundingBox())!, (await row.boundingBox())!];
	expect(line.height).toBe(44);
	expect(box.height).toBeLessThanOrEqual(45);
	await row.tap();
	await expect(row).toHaveAttribute('aria-expanded', 'true');
	await expect(legend.getByTestId('legend-bar')).toBeVisible();
	expect((await legend.getByRole('table').boundingBox())!.height).toBeGreaterThan(44);
	// The map fills the screen, so the legend grows up from its foot and stays in view.
	const open = (await legend.boundingBox())!;
	expect(open.y + open.height).toBe(box.y + box.height);
	expect((await row.boundingBox())!.y).toBeGreaterThan(0);
	expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBe(
		0
	);
});

/** The controls a finger misses. One that is drawn 44 px each way has only to be free of
 *  what lies over it; a smaller one has to be reached that far through its `::after`: a
 *  touch 22 px from the centre (less the hit test's rounding), each way, lands on it. A
 *  slider is its whole row. */
const unreachable = (page: Page) =>
	page.evaluate(() => {
		const all = document.querySelectorAll(
			'a[href], button, input, select, textarea, summary, [role="slider"], [tabindex]:not([tabindex="-1"])'
		);
		return [...new Set([...all].map((one) => one.closest('[data-slot="slider"]') ?? one))].flatMap(
			(one) => {
				const { x, y, width, height } = one.getBoundingClientRect();
				// Not on the screen: hidden, a screen reader's alone, or the skip link before
				// it takes the focus. The map is no button.
				if (!one.checkVisibility({ visibilityProperty: true }) || width <= 1) return [];
				if (y + height <= 0 || (width >= 88 && height >= 88)) return [];
				const reach = (size: number) => (size >= 43.9 ? 20 : 21.4);
				const [cx, cy] = [x + width / 2, y + height / 2];
				const missed = [
					[-reach(width), 0],
					[reach(width), 0],
					[0, -reach(height)],
					[0, reach(height)]
				].filter(([dx, dy]) => !one.contains(document.elementFromPoint(cx + dx, cy + dy)));
				const name = one.getAttribute('aria-label') ?? one.textContent;
				return missed.length ? [`${width} x ${height} at ${missed.join(' ')}: ${name}`] : [];
			}
		);
	});

test.describe('on a 375 px phone', () => {
	test.use({ viewport: { width: 375, height: 667 } });

	for (const view of ['metric=healthcare_access', 'metric=healthcare_access&view=distance', ''])
		test(`Analysis has no control under 44 px: ${view || 'as it opens'}`, async ({ page }) => {
			await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: !!view });
			await page.goto(`${PROJECT}/analysis?${view}`);
			await expect(page.getByTestId('results-legend')).toBeVisible();
			await expect(page.getByTestId('map-curtain')).toHaveAttribute('data-revealed', 'true');
			await page.waitForLoadState('networkidle');
			expect(await unreachable(page)).toEqual([]);
		});

	test('at rest the sheet has the colour key alone, and Details opens the rest', async ({
		page
	}) => {
		const sheet = await openWalk(page);
		await expect(sheet.getByTestId('legend-bar')).toBeVisible();
		await expect(sheet.getByTestId('legend-headline')).toHaveCount(0);
		await expect(sheet.getByText(/^\s*Classes/)).toHaveCount(0);
		await expect(sheet.getByRole('button', { name: 'Layer' })).toHaveCount(0);
		await expect(sheet.getByRole('slider')).toHaveCount(0);

		const details = sheet.getByRole('button', { name: 'Details' });
		await expect(details).toHaveAttribute('aria-expanded', 'false');
		await details.tap();
		const close = sheet.getByRole('button', { name: 'Close' });
		await expect(close).toHaveAttribute('aria-expanded', 'true');
		await expect(sheet.getByTestId('legend-headline')).toHaveText(/% of residents live within/);
		await expect(sheet.getByText('Classes: equal steps of 20.')).toBeVisible();
		await expect(sheet.getByTestId('legend-about')).toBeVisible();
		const slider = sheet.getByRole('slider', { name: /^Walking distance/ });
		const thumb = (await slider.boundingBox())!;
		expect(Math.min(thumb.width, thumb.height)).toBeGreaterThanOrEqual(28);
		const track = sheet.locator('[data-slot="slider"]').first();
		expect((await track.boundingBox())!.height).toBeGreaterThanOrEqual(44);
		// Taller than its room, it scrolls inside itself, under the indicator's button.
		const picker = page.getByRole('button', { name: 'Access to healthcare', exact: true });
		expect(apart((await picker.boundingBox())!, (await sheet.boundingBox())!)).toBe(true);
		expect(await sheet.evaluate((one) => one.scrollWidth - one.clientWidth)).toBe(0);

		const shown = sheet.getByRole('switch', { name: 'Show on the map' });
		await sheet.evaluate((one) => one.scrollTo(0, one.scrollHeight));
		await expect(sheet.getByRole('slider', { name: 'Layer opacity' })).toBeInViewport();
		const reach = await shown.evaluate((one) => {
			const { x, y, width, height } = one.getBoundingClientRect();
			const at = (dy: number) => document.elementFromPoint(x + width / 2, y + height / 2 + dy);
			return one.contains(at(-21)) && one.contains(at(21));
		});
		expect(reach).toBe(true);
		await shown.tap();
		await expect(shown).not.toBeChecked();
		// Without its layer there is no distance to choose.
		await expect(sheet.getByRole('radiogroup')).toHaveCount(0);
		await shown.tap();
		await expect(sheet.getByRole('radiogroup')).toBeVisible();
		await close.tap();
		await expect(sheet.getByTestId('legend-headline')).toHaveCount(0);
	});

	test('the top bar has a More menu, the map no zoom buttons', async ({ page }) => {
		await openWalk(page);
		await expect(page.getByRole('button', { name: /^Zoom (in|out)$/ })).toHaveCount(0);
		// Two fingers rotate the map, so the way back to north stays.
		await expect(page.getByRole('button', { name: /reset north/ })).toBeVisible();
		for (const name of ['Fit map to content', 'Map display', 'Input layers'])
			await expect(page.getByRole('button', { name })).toBeVisible();

		await expect(page.getByRole('link', { name: 'Preferences' })).toHaveCount(0);
		await expect(page.getByRole('button', { name: 'Help' })).toHaveCount(0);
		await page.getByRole('button', { name: 'More', exact: true }).tap();
		const items = page.getByRole('menu').getByRole('menuitem');
		await expect(items.filter({ hasText: 'Report a problem' })).toBeVisible();
		expect(await tooSmall(items)).toEqual([]);
		await items.filter({ hasText: 'Preferences' }).tap();
		await expect(page).toHaveURL(/\/preferences\//);
	});

	test('the map display menu zooms, and stays open for another step', async ({ page }) => {
		await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
		await page.goto(`${PROJECT}/analysis?metric=healthcare_access`);
		await expect(page.getByTestId('map-curtain')).toHaveAttribute('data-revealed', 'true');
		await page.waitForLoadState('networkidle');
		await page.getByRole('button', { name: 'Map display' }).tap();
		const menu = page.getByRole('menu');
		const items = menu.locator('[role^="menuitem"]');
		await expect(items.first()).toBeVisible();
		expect(await tooSmall(items)).toEqual([]);
		const map = page.locator('.maplibregl-map');
		for (const name of ['Zoom in', 'Zoom out']) {
			const before = Number(await map.getAttribute('data-idle-count'));
			await menu.getByRole('menuitem', { name }).tap();
			// The map moved and settled again.
			await expect
				.poll(async () => Number(await map.getAttribute('data-idle-count')))
				.toBeGreaterThan(before);
			await expect(menu).toBeVisible();
		}
	});

	test('More says Preferences is the page on screen', async ({ page }) => {
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
		await page.goto('/preferences');
		await page.getByRole('button', { name: 'More', exact: true }).tap();
		await expect(page.getByRole('menuitem', { name: 'Preferences' })).toHaveAttribute(
			'aria-current',
			'page'
		);
		await expect(page.getByRole('menu').getByRole('group', { name: 'Help' })).toBeVisible();
	});

	test('the Preferences item opens with Enter', async ({ page }) => {
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
		await page.goto(`${PROJECT}/analysis`);
		await page.getByRole('button', { name: 'More', exact: true }).press('Enter');
		await expect(page.getByRole('menuitem', { name: 'Preferences' })).toBeFocused();
		await page.keyboard.press('Enter');
		await expect(page).toHaveURL(/\/preferences\//);
		await expect(page.getByRole('menu')).toHaveCount(0);
	});

	test('a modified click on Preferences leaves this page where it is', async ({ page }) => {
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
		await page.goto(`${PROJECT}/analysis`);
		await page.getByRole('button', { name: 'More', exact: true }).tap();
		await page
			.getByRole('menuitem', { name: 'Preferences' })
			.click({ modifiers: ['ControlOrMeta'] });
		await page.waitForTimeout(500);
		await expect(page).toHaveURL(/\/analysis/);
	});
});

for (const [width, height] of [
	[375, 667],
	[320, 568]
])
	test.describe(`${width} x ${height}`, () => {
		test.use({ viewport: { width, height } });
		test('the open sheet leaves the notices clear, and says when it reads', async ({ page }) => {
			const sheet = await openWalk(page);
			await sheet.getByRole('button', { name: 'Details' }).tap();
			const sentence = sheet.getByTestId('legend-headline');
			await expect(sentence).toHaveAttribute('aria-busy', 'false');
			// The next distance is held, then refused.
			let refuse = () => {};
			const held = new Promise<void>((done) => (refuse = done));
			await page.route(/\/access\/healthcare\/view/, async (route) => {
				await held;
				// Unreadable rather than refused: the browser writes nothing about it.
				await route.fulfill({ contentType: 'application/json', body: '<' });
			});
			await sheet.getByRole('slider', { name: /^Walking distance/ }).press('ArrowRight');
			await expect(sentence).toHaveAttribute('aria-busy', 'true');
			refuse();
			const notice = page.getByTestId('access-failed');
			await expect(notice).toBeVisible();
			await expect
				.poll(async () => {
					const said = (await notice.boundingBox())!;
					return (await sheet.boundingBox())!.y - (said.y + said.height);
				})
				.toBeGreaterThanOrEqual(0);
			await page.unroute(/\/access\/healthcare\/view/);
			await notice.getByRole('button', { name: 'Try again' }).tap();
			await expect(notice).toHaveCount(0);
		});
	});

/** A project with nine walks: more than the address answer shows at rest. */
const WALKS = [
	'fresh_food_market',
	'convenience',
	'pt_any',
	'pt_gtfs_freq_20',
	'public_open_space_any',
	'public_open_space_large',
	'restaurant',
	'cafe',
	'bar'
];
const walkSlug = (key: string) => `pop_pct_access_500m_${key}_score`;

async function installWalks(page: Page) {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_without_map_results);
	await page.route(`**/api/v1${PROJECT}/metrics`, (route) =>
		route.fulfill({
			json: {
				items: WALKS.map((key) => ({
					key,
					label: key,
					summary: key,
					unit_label: '% with access',
					topic: 'access',
					topic_label: 'Access',
					short_label: key,
					group: 'places',
					group_label: 'Places',
					display: 'shown',
					default_display: 'shown',
					grains: [
						{
							grain: 'region',
							slug: walkSlug(key),
							label: 'Whole city',
							unit_label: '% with access',
							basis_note: 'Population-weighted city result.'
						}
					]
				}))
			}
		})
	);
	await page.route(`**/api/v1${PROJECT}/city-summary`, (route) =>
		route.fulfill({
			json: {
				computed_at: '2026-01-01T12:00:00Z',
				figures: WALKS.map((key) => ({ slug: walkSlug(key), value: 50, reference: null }))
			}
		})
	);
	await page.route('**/address-lookup', (route) => route.fulfill({ json: FOUND }));
}

for (const [width, height] of [
	[390, 844],
	[375, 667]
])
	test(`an address answered on the Overview is big enough to touch: ${width} x ${height}`, async ({
		page
	}) => {
		await page.setViewportSize({ width, height });
		await installWalks(page);
		await page.goto(PROJECT);
		const search = page.getByRole('button', { name: 'Search', exact: true });
		await expect(page.getByTestId('profile-legend')).toBeVisible();
		await page.waitForLoadState('networkidle');
		expect(await unreachable(page)).toEqual([]);

		await search.tap();
		const field = page.getByRole('textbox', { name: 'Search an address' });
		await field.fill(FOUND.label!);
		await field.press('Enter');
		const sheet = page.getByRole('region', { name: 'Search an address' });
		const more = sheet.getByRole('button', { name: '4 more' });
		await expect(more).toBeVisible();
		await expect(sheet.locator('li button')).toHaveCount(5);
		// Sizes, not hits: the sheet slides in, its list scrolls, and the category bar
		// stays under the address bar.
		const buttons = page.locator('main button:visible');
		expect(await tooSmall(buttons)).toEqual([]);

		await more.tap();
		await expect(sheet.locator('li button')).toHaveCount(WALKS.length);
		expect(await tooSmall(buttons)).toEqual([]);
		expect(
			await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
		).toBe(0);
		// `./fixtures` holds unexpected layout shift to 0.1, but shifts just after a tap or a
		// key do not count: that the answer leaves the map its size is checked in
		// `ProfileMap.svelte.test.ts`, "the map keeps its size".
	});
