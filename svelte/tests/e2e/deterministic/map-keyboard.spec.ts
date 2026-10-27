import type { Locator, Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, expectNoViolations, test } from './fixtures';

// The results map with the keyboard alone: no pointer moves, no clicks. Everything
// a mouse reads off the map (a cell's value, the legend's classes, the cells on
// screen) is read here from what a screen reader is given.

/** What the map says when Enter reads it: a cell's card, or that nothing is there. */
const CARD_OR_NOTHING =
	/^(Access to fresh food\. Value: (10|20|30|40)\b|Nothing to read at the centre of the map\.$)/;

/** How many times the map has gone idle: every tile loaded, the frame drawn. */
const mapIdles = (page: Page) =>
	page.locator('.maplibregl-map').getAttribute('data-idle-count').then(Number);

/** Tab (or Shift+Tab) until `target` has focus: it is reachable from the keyboard,
 *  in the page's own order. */
async function tabTo(page: Page, target: Locator, key = 'Tab'): Promise<void> {
	for (let presses = 0; presses < 80; presses += 1) {
		if (await target.evaluate((element) => element === document.activeElement)) return;
		await page.keyboard.press(key);
	}
	throw new Error(`${key} never reached ${target}`);
}

/** One key on the focused map, then the map's next idle: the camera has landed and
 *  its tiles are drawn. */
async function settleAfter(page: Page, key: string): Promise<void> {
	const idles = await mapIdles(page);
	await page.keyboard.press(key);
	await expect.poll(() => mapIdles(page)).toBeGreaterThan(idles);
}

/** A text's contrast ratio (WCAG) against the legend's fill, and that fill's
 *  alpha (0 to 255). Colours are read back through a canvas, so the theme's oklch
 *  tokens come back as sRGB. */
async function legendPaint(
	legend: Locator,
	text: Locator
): Promise<{ contrast: number; alpha: number }> {
	return text.evaluate(
		(element, container) => {
			const context = document.createElement('canvas').getContext('2d', {
				willReadFrequently: true
			})!;
			const rgba = (colour: string) => {
				context.clearRect(0, 0, 1, 1);
				context.fillStyle = colour;
				context.fillRect(0, 0, 1, 1);
				return [...context.getImageData(0, 0, 1, 1).data];
			};
			const luminance = (colour: string) => {
				const [r, g, b] = rgba(colour)
					.slice(0, 3)
					.map((channel) => {
						const c = channel / 255;
						return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
					});
				return 0.2126 * r + 0.7152 * g + 0.0722 * b;
			};
			const fill = getComputedStyle(container as Element).backgroundColor;
			const fore = luminance(getComputedStyle(element).color);
			const back = luminance(fill);
			return {
				contrast: (Math.max(fore, back) + 0.05) / (Math.min(fore, back) + 0.05),
				alpha: rgba(fill)[3]
			};
		},
		await legend.elementHandle()
	);
}

test('the keyboard reads a cell, the legend classes and the cells in view', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_tiles);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	const legend = page.getByTestId('results-legend');
	await expect(legend).toBeVisible();

	// The legend is a table of its classes: each range, its cells and its share of
	// the people, counted from the whole result set. The fixture's percentiles run
	// 0 to 100, so seven quantile classes break at every 100/7; its four cells hold
	// 10, 20, 30 and 40 with 100, 200, 300 and 400 people.
	const classes = legend.getByRole('table', { name: 'Access to fresh food by class' });
	await expect(classes.getByRole('row')).toHaveCount(8);
	for (const row of [
		'0 to 14.3 1 10%',
		'14.3 to 28.6 1 20%',
		'28.6 to 42.9 2 70%',
		'42.9 to 57.1 0 0%',
		'85.7 to 100 0 0%'
	]) {
		await expect(classes.getByRole('row', { name: row, exact: true })).toBeVisible();
	}
	await expect(classes.getByRole('columnheader')).toHaveText(['Value', 'Cells', 'People']);
	// It sits on an opaque fill, so its text contrast does not depend on the map.
	for (const text of [
		classes.getByRole('columnheader').first(),
		classes.getByRole('cell').first()
	]) {
		const { contrast, alpha } = await legendPaint(legend, text);
		expect(alpha).toBe(255);
		expect(contrast).toBeGreaterThanOrEqual(4.5);
	}

	// The map is a Tab stop, says what its keys do, and shows where Enter reads.
	const canvas = page.getByRole('region', { name: 'Map' });
	await tabTo(page, canvas);
	await expect(canvas).toHaveAccessibleDescription(/Enter reads/);
	await expect(page.getByTestId('map-reticle')).toBeVisible();

	// Its zoom buttons are MapLibre's own, and they answer the keyboard.
	await tabTo(page, page.getByRole('button', { name: 'Zoom in' }));
	await expect(page.getByRole('button', { name: 'Zoom out' })).toBeVisible();
	await settleAfter(page, 'Enter');

	// Enter reads the feature at the centre, out loud, and pins its card.
	await tabTo(page, canvas, 'Shift+Tab');
	const live = page.getByTestId('map-card-live');
	const read = async () => {
		const reads = Number(await live.getAttribute('data-reads'));
		await page.keyboard.press('Enter');
		await expect(live).toHaveAttribute('data-reads', String(reads + 1));
		const text = ((await live.textContent()) ?? '').trim();
		expect(text).toMatch(CARD_OR_NOTHING);
		return Number(/Value: (\d+)/.exec(text)?.[1] ?? NaN);
	};
	const first = await read();
	expect([10, 20, 30, 40]).toContain(first);
	await expect(page.getByTestId('feature-tooltip')).toHaveCount(1);
	await expectNoViolations(page, 'a card read from the keyboard');

	// The arrow keys move the map under the centre, and Enter reads what is there
	// now: the cell beside it, or nothing past the grid's edge.
	const values = new Set([first]);
	for (const key of ['ArrowDown', 'ArrowLeft', 'ArrowDown', 'ArrowLeft', 'ArrowDown']) {
		await settleAfter(page, key);
		const value = await read();
		if (!Number.isNaN(value)) values.add(value);
	}
	expect(values.size).toBeGreaterThan(1);
	await page.keyboard.press('Escape');
	await expect(page.getByTestId('feature-tooltip')).toHaveCount(0);
	await expect(live).toHaveText('');

	// The cells on screen, as a table that sorts from the keyboard.
	const open = page.getByRole('button', { name: 'Data table' });
	await tabTo(page, open);
	await page.keyboard.press('Enter');
	const view = page.getByRole('dialog', { name: 'Cells in view' });
	await expect(view).toBeVisible();
	const cells = view.getByRole('table', { name: 'Cells in view' });
	await expect(cells.getByRole('row')).toHaveCount(5);
	// Highest value first.
	await expect(cells.getByRole('columnheader', { name: 'Value' })).toHaveAttribute(
		'aria-sort',
		'descending'
	);
	await expect(cells.getByRole('row').nth(1).getByRole('cell').first()).toHaveText(/^40\b/);
	const people = cells.getByRole('button', { name: 'People' });
	await tabTo(page, people);
	await page.keyboard.press('Enter');
	await expect(cells.getByRole('columnheader', { name: 'People' })).toHaveAttribute(
		'aria-sort',
		'descending'
	);
	await page.keyboard.press('Enter');
	await expect(cells.getByRole('columnheader', { name: 'People' })).toHaveAttribute(
		'aria-sort',
		'ascending'
	);
	await expect(cells.getByRole('row').nth(1)).toContainText('100');
	await expectNoViolations(page, 'the data table');
	await page.keyboard.press('Escape');
	await expect(view).toHaveCount(0);
	await expect(open).toBeFocused();
});

test('the legend keeps its contrast in the dark theme', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_tiles);
	// After the fixture's own clean slate, which runs first.
	await page.addInitScript(() => localStorage.setItem('ghsci_theme', JSON.stringify('dark')));
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await expect(page.locator('html')).toHaveClass(/\bdark\b/);
	const legend = page.getByTestId('results-legend');
	const classes = legend.getByRole('table', { name: 'Access to fresh food by class' });
	await expect(classes.getByRole('row', { name: '0 to 14.3 1 10%', exact: true })).toBeVisible();
	for (const text of [
		classes.getByRole('columnheader').first(),
		classes.getByRole('cell').first()
	]) {
		const { contrast, alpha } = await legendPaint(legend, text);
		expect(alpha).toBe(255);
		expect(contrast).toBeGreaterThanOrEqual(4.5);
	}
});

test('the accessibility statement is public and linked from the help menu', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await tabTo(page, page.getByRole('button', { name: 'Help' }));
	await page.keyboard.press('Enter');
	await page.getByRole('menuitem', { name: 'Accessibility statement' }).press('Enter');

	await expect(page).toHaveURL('/accessibility');
	await expect(page.getByRole('heading', { level: 1 })).toHaveText('Accessibility statement');
	// The sections of the EU model statement (Implementing Decision (EU) 2018/1523).
	for (const section of [
		'Compliance status',
		'Non-accessible content',
		'Preparation of this statement',
		'Feedback and contact information',
		'Enforcement procedure'
	]) {
		await expect(page.getByRole('heading', { level: 2, name: section })).toBeVisible();
	}
	await expect(page.getByText(/partially compliant with EN 301 549/)).toBeVisible();
	// It is longer than a screen, and the document itself does not scroll: its
	// frame does, by wheel, down to the last line.
	const end = page.getByRole('link', { name: 'Back to GHSCI' });
	await expect(end).not.toBeInViewport();
	await page.mouse.move(640, 360);
	await page.mouse.wheel(0, 5_000);
	await expect(end).toBeInViewport();
});
