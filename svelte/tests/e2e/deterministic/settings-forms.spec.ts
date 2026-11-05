import type { Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, expectNoViolations, test } from './fixtures';

// The Settings pages drawn from the configuration schema (ConfigForm): every edit
// reaches the draft, the second one too, which a form handing SJSF a fresh copy
// of the section on each read lost.
async function sentDrafts(page: Page, section: string): Promise<() => unknown> {
	const sent: Array<Record<string, unknown>> = [];
	page.on('request', (request) => {
		if (request.method() === 'PUT' && request.url().endsWith('/draft'))
			sent.push(request.postDataJSON());
	});
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.ready_to_run);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/settings/${section.replace('_', '-')}`);
	return () => sent.at(-1)?.[section];
}

test('urban heat shows its defaults and an edit reaches the draft', async ({ page }) => {
	const last = await sentDrafts(page, 'urban_heat');
	const enabled = page.getByRole('checkbox', { name: 'Measure urban heat' });
	await expect(enabled).not.toBeChecked();
	await page.getByText('Advanced settings').click();
	await expect(page.getByLabel('Minimum land')).toHaveValue('0.5');
	await expect(page.getByLabel('Averaging square (m)')).toHaveValue('1000');
	await expect(page.getByRole('combobox', { name: 'Scoring range' })).toContainText(
		'Lowest to highest'
	);
	await expectNoViolations(page, 'urban heat, advanced settings open');

	await enabled.click();
	await expect.poll(last).toEqual({ enabled: true });
	await page.getByLabel('Minimum land').fill('0.25');
	await expect.poll(last).toEqual({
		enabled: true,
		season: 'chelsa_tasmax',
		season_start_month: 6,
		scale_m: 1000,
		normalisation: 'min_max',
		min_land_share: 0.25
	});
});

test('green space shows its defaults and every edit reaches the draft', async ({ page }) => {
	const last = await sentDrafts(page, 'green_space');
	const enabled = page.getByRole('checkbox', { name: 'Measure green space' });
	await expect(enabled).not.toBeChecked();
	await page.getByText('Advanced settings').click();
	// what the draft leaves to the backend shows the backend's default
	await expect(page.getByLabel('Greenness threshold')).toHaveValue('0.2');
	await expect(page.getByLabel('Maximum cloud cover')).toHaveValue('90');
	await expect(page.getByLabel('Imagery year')).toHaveValue('');
	await expect(page.getByRole('combobox', { name: 'Method' })).toContainText('Reviewed');
	await expectNoViolations(page, 'green space, advanced settings open');

	await enabled.click();
	await expect.poll(last).toEqual({ enabled: true });
	await enabled.click();
	await expect.poll(last).toEqual({ enabled: false });
	await page.getByLabel('Greenness threshold').fill('0.25');
	await expect.poll(last).toEqual({
		enabled: false,
		method: 'reviewed',
		ndvi_threshold: 0.25,
		max_scene_cloud_pct: 90
	});
	await page.getByRole('combobox', { name: 'Method' }).click();
	await page.getByRole('option', { name: 'Legacy replica' }).click();
	await expect.poll(last).toMatchObject({ method: 'legacy_ee' });
});

test('the open-space threshold reaches the draft, and its value is labelled', async ({ page }) => {
	const last = await sentDrafts(page, 'open_space');
	await page.getByRole('switch', { name: 'Minimum public area' }).click();
	const value = page.getByRole('spinbutton', { name: 'Minimum public area' });
	await value.fill('2.5');
	await expect.poll(last).toEqual({ threshold: { enabled: true, value: 2.5, on_missing: 'keep' } });
	await expectNoViolations(page, 'open space, threshold on');
});
