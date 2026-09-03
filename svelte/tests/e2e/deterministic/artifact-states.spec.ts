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
		await expect(page.getByRole('tab', { name: 'Map values' })).toHaveCount(
			scenario.hasRenderableResults ? 1 : 0
		);
		await expect(page.getByRole('tab', { name: 'City summary' })).toHaveCount(
			scenario.hasComputedResults && !scenario.hasRenderableResults ? 1 : 0
		);
		await expect(page.getByRole('tab', { name: 'Input layers' })).toHaveCount(
			scenario.hasLayers ? 1 : 0
		);
	});
}
