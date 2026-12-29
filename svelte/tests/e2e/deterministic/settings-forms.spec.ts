import type { Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, expectNoViolations, test } from './fixtures';

// The settings the registry draws by name: each shows the served default, and every edit
// reaches the draft.
test.beforeEach(async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.ready_to_run);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/pipeline`);
});

/** The last value saved for a section of the project file. */
function saved(page: Page, section: string): () => unknown {
	const sent: Array<Record<string, unknown>> = [];
	page.on('request', (request) => {
		if (request.method() === 'PUT' && request.url().endsWith('/draft'))
			sent.push(request.postDataJSON());
	});
	return () => sent.at(-1)?.[section];
}

test('green space shows its defaults, and an edit is saved and can be reset', async ({ page }) => {
	const last = saved(page, 'green_space');
	const greenness = page.getByRole('spinbutton', { name: 'Greenness threshold (NDVI)' });
	await expect(greenness).toHaveValue('0.2');
	await expect(page.getByLabel('Image year')).toHaveValue('');
	await page.getByRole('region', { name: 'Green space' }).getByText('More options').click();
	await expect(page.getByLabel('Maximum cloud cover')).toHaveValue('90');
	await expectNoViolations(page, 'green space, more options open');

	await greenness.fill('0.25');
	await expect.poll(last).toMatchObject({ ndvi_threshold: 0.25 });
	await expect(page.getByText('Default: 0.2')).toBeVisible();
	await expectNoViolations(page, 'a changed setting');
	await page.getByRole('button', { name: 'Reset Greenness threshold (NDVI)' }).click();
	await expect(greenness).toHaveValue('0.2');
	await expect.poll(last).not.toMatchObject({ ndvi_threshold: 0.25 });
});

test('the images of urban heat are chosen from a list', async ({ page }) => {
	const last = saved(page, 'urban_heat');
	const images = page
		.getByRole('region', { name: 'Urban heat' })
		.getByRole('combobox', { name: 'Satellite images' });
	await expect(images).toHaveValue('legacy_ee');
	await images.selectOption({ label: 'Open data, without Google' });
	await expect.poll(last).toMatchObject({ method: 'legacy_open' });
});

test('the smallest open space is one number, and one that cannot be used is not saved', async ({
	page
}) => {
	const last = saved(page, 'open_space');
	const smallest = page.getByRole('spinbutton', { name: 'Minimum open space size' });
	await smallest.fill('2.5');
	const threshold = { enabled: true, value: 2.5, on_missing: 'keep' };
	await expect.poll(last).toMatchObject({ threshold });
	await smallest.fill('-1');
	await expect(
		page.getByRole('status').getByRole('link', { name: 'Minimum open space size is not saved' })
	).toBeVisible();
	await expectNoViolations(page, 'a value that cannot be used');
	expect(last()).toMatchObject({ threshold });
});
