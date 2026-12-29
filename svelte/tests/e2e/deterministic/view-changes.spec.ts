import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	GRID_FIXTURE,
	gridPoint,
	HEALTHCARE,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';
import { classesAt, legendColours, preserveDrawing, projector } from './painted-map';

// The project pages share one map (`mapStage`): going from one to another moves it,
// and never makes it again behind its curtain.

const OVERVIEW = `/projects/${FIXTURE_PROJECT_ID}`;

test('the map stays, uncovered, from page to page', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_without_map_results);
	await page.goto(OVERVIEW);
	const canvas = page.locator('canvas.maplibregl-canvas');
	const curtain = page.getByTestId('map-curtain');
	await expect(canvas).toBeVisible();
	await expect(curtain).toHaveCSS('opacity', '0');
	const maps = () => page.locator('.maplibregl-map').count();
	expect(await maps()).toBe(1);

	// From here on: the same canvas, and each frame in which the curtain can be seen.
	await canvas.evaluate((element) => {
		const seen = window as unknown as { covered: number };
		element.dataset.first = 'yes';
		seen.covered = 0;
		const watch = () => {
			const over = document.querySelector('[data-testid="map-curtain"]');
			if (over && getComputedStyle(over).opacity !== '0') seen.covered += 1;
			requestAnimationFrame(watch);
		};
		watch();
	});
	const same = page.locator('#main-content canvas.maplibregl-canvas[data-first="yes"]');

	await page.locator(`#main-content a[href*="${OVERVIEW}/analysis"]`).first().click();
	await expect(page).toHaveTitle('GHSCI — Analysis');
	await expect(same).toBeVisible();

	// Settings has no map: nothing of it is seen or reached there.
	await page.locator('header a[href*="/settings/"]').click();
	await expect(page).toHaveURL(/settings/);
	await expect(same).toHaveCount(0);
	expect(
		await page
			.locator('.maplibregl-map *')
			.evaluateAll((all) => all.filter((one) => one.checkVisibility({ opacityProperty: true })))
	).toEqual([]);

	await page.locator(`header a[href="${OVERVIEW}"]`).click();
	await expect(same).toBeVisible();
	await expect(page.getByTestId('profile-legend')).toBeVisible();
	expect(await maps()).toBe(1);
	expect(await page.evaluate(() => (window as unknown as { covered: number }).covered)).toBe(0);
});

test('the map fills the page, with nothing to scroll to under it', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto(`${OVERVIEW}/analysis`);
	// Closed, its class table is there for screen readers only.
	await expect(page.getByTestId('results-legend').locator('table')).toHaveCount(1);
	const main = page.locator('#main-content');
	expect(await main.evaluate((one) => one.scrollHeight - one.clientHeight)).toBe(0);
});

test('Back to Analysis opens the map its address names', async ({ page }) => {
	await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
	await page.goto(`${OVERVIEW}/analysis`);
	// Not the indicator the page opens on by itself.
	const healthcare = page.getByRole('button', { name: 'Healthcare', exact: true });
	await healthcare.click();
	const distance = page.getByRole('radio', { name: 'Distance' });
	await distance.click();
	const address = /\/analysis\?metric=healthcare_access&view=distance$/;
	await expect(page).toHaveURL(address);

	await page.locator(`header a[href="${OVERVIEW}"]`).click();
	await expect(page).toHaveURL(new RegExp(`${OVERVIEW}$`));
	await expect(distance).toHaveCount(0);
	await page.goBack();
	await expect(page).toHaveURL(address);
	await expect(distance).toBeChecked();
	await expect(healthcare).toHaveAttribute('aria-pressed', 'true');
});

test('the address, the legend and the squares agree in each of the two views', async ({ page }) => {
	await preserveDrawing(page);
	await installArtifactFixture(page, { ...ARTIFACT_SCENARIOS.current, walkingAccess: true });
	await page.goto(`${OVERVIEW}/analysis?metric=healthcare_access`);
	const at = await projector(page);
	const legend = page.getByTestId('results-legend');
	const points = GRID_FIXTURE.cells.map(({ col, row }) => at(gridPoint(col + 0.5, row + 0.5)));

	/** The page shows one view, whole: every square in its class of that legend's colours,
	 *  the one outside the reporting scope in none. */
	const shows = async (view: {
		address: RegExp;
		title: string;
		table: string;
		limits: number[];
		/** Its last class, with its shares of the squares and of the residents. */
		last: string;
		valueOf: (cell: (typeof GRID_FIXTURE.cells)[number]) => number;
	}) => {
		await expect(page).toHaveURL(view.address);
		await expect(legend.getByText(view.title, { exact: true })).toBeVisible();
		const colours = await legendColours(page, view.table);
		await expect(legend.getByRole('row', { name: view.last, exact: true })).toBeVisible();
		expect(new Set(colours).size).toBe(view.limits.length + 1);
		await expect
			.poll(() => classesAt(page, points, colours))
			.toEqual(
				GRID_FIXTURE.cells.map((cell) => {
					const value = view.valueOf(cell);
					return Number.isNaN(value) ? null : view.limits.filter((stop) => stop <= value).length;
				})
			);
	};
	const within = {
		address: /\/analysis\?metric=healthcare_access$/,
		title: 'Residents within 500 m (%)',
		table: 'Residents within 500 m of healthcare',
		limits: [20, 40, 60, 80],
		last: '80 to 100% 21% 22%',
		valueOf: (cell: (typeof GRID_FIXTURE.cells)[number]) => cell.values[HEALTHCARE.slug]
	};
	await shows(within);
	await page.getByRole('radio', { name: 'Distance' }).click();
	await shows({
		address: /\/analysis\?metric=healthcare_access&view=distance$/,
		title: 'Walking distance (km)',
		table: 'Walk to the nearest healthcare',
		// A walk past the search is in the last class.
		limits: [250, 500, 1000, 1500, 2000],
		last: '2 km or more 13% 13%',
		valueOf: (cell) => cell.walk
	});
	await page.getByRole('radio', { name: 'Within' }).click();
	await shows(within);
});
