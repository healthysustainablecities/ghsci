import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';

for (const [name, scenario] of Object.entries(ARTIFACT_SCENARIOS)) {
	test(`${name}: renders a stable project state`, async ({ page }) => {
		await installArtifactFixture(page, scenario);
		await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);

		await expect(page.getByRole('heading', { name: scenario.expectedHeading })).toBeVisible();
		await expect(page.getByRole('heading', { name: 'Deterministic City' })).toBeVisible();
		await expect(page.locator('[data-role="next-action"]')).toHaveCount(1);

		await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
		// Zero-capability states have only negative locator assertions, which resolve
		// immediately. Wait for route settlement explicitly before the fixture runs
		// its post-test accessibility audit.
		await expect(page).toHaveTitle('GHSCI — Analysis');
		const hasIndicators = scenario.hasRenderableResults || scenario.hasComputedResults === true;
		await expect(page.getByTestId('indicator-selector')).toHaveCount(hasIndicators ? 1 : 0);
		await expect(page.getByRole('tab', { name: 'City summary' })).toHaveCount(
			scenario.hasComputedResults && !scenario.hasRenderableResults ? 1 : 0
		);
		await expect(page.getByRole('tab', { name: 'Input layers' })).toHaveCount(
			scenario.hasLayers ? 1 : 0
		);
	});
}

test('a tile-baked result never downloads whole-city value columns', async ({ page }) => {
	const requests: string[] = [];
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current, requests);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	// The legend mounts only once a frame is painted, which is what proves the
	// values round-trip finished: the summary has arrived and the scale is built.
	await expect(page.getByTestId('results-legend')).toBeVisible();

	const valueRequests = requests.filter((request) => request.includes('/indicator-results/'));
	expect(valueRequests.some((request) => request.includes('format=summary'))).toBe(true);
	expect(valueRequests.some((request) => request.includes('format=arrays'))).toBe(false);
	expect(valueRequests.some((request) => request.includes('/feature-ids'))).toBe(false);
});

test('the application shell exposes locale, landmark, and keyboard bypass contracts', async ({
	page
}) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);

	await expect(page.locator('html')).toHaveAttribute('lang', 'en');
	await expect(page.locator('html')).toHaveAttribute('dir', 'ltr');
	await expect(page.getByRole('main')).toHaveCount(1);
	await page.keyboard.press('Tab');
	const skip = page.getByRole('link', { name: 'Skip to main content' });
	await expect(skip).toBeFocused();
	await expect(skip).toBeVisible();
	await page.keyboard.press('Enter');
	await expect(page.getByRole('main')).toBeFocused();
});
