import type { Locator, Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';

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

test("the access map's switch and its legend's buttons are big enough to touch", async ({
	page
}) => {
	await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
	await page.goto(`${PROJECT}/analysis?metric=healthcare_access`);
	const legend = page.getByTestId('results-legend');
	const show = page.getByRole('radiogroup', { name: 'Show' });
	// The system's font decides how wide the words are: a narrow one leaves the least room.
	await page.addStyleTag({
		content: '* { font-family: "Arial Narrow", Arial, sans-serif !important }'
	});
	for (const view of ['Within', 'Distance']) {
		await show.getByRole('radio', { name: view }).tap();
		await expect(show.getByRole('radio', { name: view })).toBeChecked();
		// One menu for about, hide, opacity and the classes.
		await expect(legend.getByRole('button')).toHaveCount(1);
		await legend.getByRole('button', { name: 'Layer' }).tap();
		const items = page.getByRole('menu').getByRole('menuitem');
		await expect(items).toHaveCount(4);
		expect(await tooSmall(items)).toEqual([]);
		await page.keyboard.press('Escape');
		await expect(items).toHaveCount(0);
		// The two words keep their size: a touch reaches around them instead.
		const reached = await show.getByRole('radio').evaluateAll((words) =>
			words.map((word) => {
				const { x, y, width, height } = word.getBoundingClientRect();
				const [cx, cy] = [x + width / 2, y + height / 2];
				/** How far from the centre a touch still lands on the word. */
				const reach = (dx: number, dy: number) => {
					let far = 0;
					const at = (d: number) => document.elementFromPoint(cx + dx * d, cy + dy * d);
					while (word.contains(at(far + 0.5))) far += 0.5;
					return far;
				};
				return {
					word: word.textContent!.trim(),
					width: reach(-1, 0) + reach(1, 0),
					height: reach(0, -1) + reach(0, 1)
				};
			})
		);
		expect(reached).toHaveLength(2);
		expect(reached.filter(({ width, height }) => width < 43.9 || height < 43.9)).toEqual([]);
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

/** With the legend's classes open, the map's buttons can be pressed, touch no other
 *  control, and open what they open whole. */
async function buttonsStayFree(page: Page, width: number, height: number) {
	// Searched past the last limit: the legend then has its longest notes.
	await installArtifactFixture(page, {
		...ARTIFACT_SCENARIOS.current,
		walkingAccess: true,
		searchLimit: 3000
	});
	await page.setViewportSize({ width, height });
	await page.goto(`${PROJECT}/analysis?metric=healthcare_access&view=distance`);
	const legend = page.getByTestId('results-legend');
	await expect(legend.getByText('Walking distance (km)', { exact: true })).toBeVisible();
	if (width < 640) {
		await legend.getByRole('button', { name: 'Layer' }).click();
		await page.getByRole('menuitem', { name: 'Show classes' }).click();
	} else await legend.getByRole('button', { name: 'Show classes' }).click();
	await expect(legend.getByRole('row')).toHaveCount(7);
	await expect(legend.getByText(/the search limit/)).toBeVisible();
	await expect(page.getByTestId('map-curtain')).toHaveAttribute('data-revealed', 'true');

	const group = page.locator('[aria-label="Map controls"]');
	await expect(group.getByRole('button')).toHaveCount(3);
	const covered = await group.getByRole('button').evaluateAll((all) =>
		all.flatMap((one) => {
			const { x, y, width, height } = one.getBoundingClientRect();
			const hit = document.elementFromPoint(x + width / 2, y + height / 2);
			return one.contains(hit) ? [] : [one.getAttribute('aria-label')];
		})
	);
	expect(covered).toEqual([]);

	const at = (await group.boundingBox())!;
	const zoom = page.locator('.maplibregl-ctrl-group');
	for (const other of [zoom, page.locator('[data-slot="access-distance"]')]) {
		const box = (await other.boundingBox())!;
		const apart =
			at.x + at.width < box.x ||
			box.x + box.width < at.x ||
			at.y + at.height < box.y ||
			box.y + box.height < at.y;
		expect(apart, `${JSON.stringify(at)} and ${JSON.stringify(box)}`).toBe(true);
	}

	await group.getByRole('button', { name: 'Input layers' }).click();
	const layers = page.locator('[data-slot="popover-content"]');
	await expect(layers.getByRole('checkbox').first()).toBeVisible();
	await expect(layers).toBeInViewport({ ratio: 1 });
	await page.keyboard.press('Escape');
	await expect(layers).toHaveCount(0);
	await group.getByRole('button', { name: 'Map display' }).click();
	await expect(page.getByRole('menu')).toBeInViewport({ ratio: 1 });
}

for (const [width, height] of [
	[375, 667],
	[320, 667]
])
	test(`the map's buttons stay free of the open legend: ${width} px wide`, async ({ page }) => {
		await buttonsStayFree(page, width, height);
	});

test.describe('with a mouse', () => {
	test.use({ hasTouch: false, isMobile: false });
	test("the map's buttons stay free of the open legend: 1280 x 720", async ({ page }) => {
		await buttonsStayFree(page, 1280, 720);
	});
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
	// On a phone the switch has a line of its own above the chart.
	expect(height).toBe(88);
	expect(room).toBeGreaterThanOrEqual(4);
});

test('the walking distance has a 28 px thumb in a 44 px row, between two buttons', async ({
	page
}) => {
	await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
	await page.goto(`${PROJECT}/analysis?metric=healthcare_access`);
	const bar = page.locator('[data-slot="map-range-control"]');
	const thumb = (await bar.getByRole('slider').boundingBox())!;
	expect(thumb.width).toBeGreaterThanOrEqual(28);
	expect(thumb.height).toBeGreaterThanOrEqual(28);
	const row = (await bar.locator('[data-slot="slider"]').boundingBox())!;
	expect(row.height).toBeGreaterThanOrEqual(44);
	const steps = bar.getByRole('button', { name: /^50 m (less|more)$/ });
	await expect(steps).toHaveCount(2);
	expect(await tooSmall(steps)).toEqual([]);
});

test('a touch screen wider than a phone has the step buttons too', async ({ page }) => {
	await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
	await page.setViewportSize({ width: 768, height: 700 });
	await page.goto(`${PROJECT}/analysis?metric=healthcare_access`);
	const bar = page.locator('[data-slot="map-range-control"]');
	const steps = bar.getByRole('button', { name: /^50 m (less|more)$/ });
	await expect(steps).toHaveCount(2);
	expect(await tooSmall(steps)).toEqual([]);
	expect((await bar.getByRole('slider').boundingBox())!.width).toBeGreaterThanOrEqual(28);
});

for (const [width, height, touch, inLegend] of [
	[375, 667, true, true],
	[768, 700, true, true],
	[375, 667, false, true],
	[1280, 720, false, false]
] as const)
	test.describe(`${width} px, ${touch ? 'touch' : 'mouse'}`, () => {
		test.use({ viewport: { width, height }, hasTouch: touch, isMobile: touch });
		test('says the headline figure once', async ({ page }) => {
			await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
			await page.goto(`${PROJECT}/analysis?metric=healthcare_access`);
			const sentence = page.getByTestId('results-legend').getByTestId('legend-headline');
			await expect(sentence).toHaveText(/% of residents live within/);
			const figure = page
				.locator('[data-slot="map-range-control"]')
				.getByRole('button', { name: /^[\d.]+%$/ });
			await expect(sentence).toBeVisible({ visible: inLegend });
			await expect(figure).toBeVisible({ visible: !inLegend });
		});
	});

test("what the map says stands below the access map's bar", async ({ page }) => {
	await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
	await page.setViewportSize({ width: 375, height: 667 });
	await page.goto(`${PROJECT}/analysis?metric=healthcare_access`);
	const slider = page.getByRole('slider', { name: /^Walking distance/ });
	await expect(slider).toBeVisible();
	await page.waitForLoadState('networkidle');
	// Another distance, whose raster is not written yet.
	const answer = await page.evaluate(
		async (address) => (await fetch(address)).json(),
		`/api/v1${PROJECT}/access/healthcare/view?breaks=20&breaks=40&breaks=60&breaks=80`
	);
	await page.route(/\/access\/healthcare\/view/, (route) =>
		route.fulfill({ json: { ...answer, exploratory: true, raster_key: null } })
	);
	await slider.press('ArrowRight');
	const said = (await page.getByTestId('map-blocked').boundingBox())!;
	const bar = (await page.locator('[data-slot="map-range-control"]').boundingBox())!;
	expect(said.y).toBeGreaterThanOrEqual(bar.y + bar.height);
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

	test('the legend has one Layer menu, the top bar a More menu, the map no zoom buttons', async ({
		page
	}) => {
		await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
		await page.goto(`${PROJECT}/analysis?metric=healthcare_access`);
		const legend = page.getByTestId('results-legend');
		await legend.getByRole('button', { name: 'Layer' }).tap();
		const menu = page.getByRole('menu');
		for (const name of [/^About /, 'Hide indicator layer', 'Layer opacity', 'Show classes'])
			await expect(menu.getByRole('menuitem', { name })).toBeVisible();
		await menu.getByRole('menuitem', { name: /^About / }).tap();
		await expect(legend.getByTestId('legend-about')).toBeVisible();
		await legend.getByRole('button', { name: 'Layer' }).tap();
		await menu.getByRole('menuitem', { name: 'Layer opacity' }).tap();
		await expect(legend.getByRole('slider', { name: 'Layer opacity' })).toBeVisible();
		await expect(menu).toHaveCount(0);
		expect(await unreachable(page)).toEqual([]);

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
});
