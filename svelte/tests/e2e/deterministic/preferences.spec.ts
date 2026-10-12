import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';

// Preferences reads like a project's Settings: a page per section, a sidebar
// between them, and a path strip whose first crumb is the way out.
test('Preferences has a page per section, a sidebar and a way out', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	const sections = page.getByRole('navigation', { name: 'Preference sections' });
	const trail = page.getByRole('navigation', { name: 'Breadcrumb' });

	// It opens on its first section, as Settings opens on General.
	await page.goto('/preferences');
	await expect(page).toHaveURL('/preferences/maps');
	await expect(page.getByRole('heading', { level: 1, name: 'Maps' })).toBeVisible();
	await expect(sections.getByRole('link', { name: 'Maps' })).toHaveAttribute(
		'aria-current',
		'page'
	);

	await sections.getByRole('link', { name: 'Language' }).click();
	await expect(page).toHaveURL('/preferences/language');
	await expect(page).toHaveTitle('Language Preferences — GHSCI');
	await expect(page.getByRole('heading', { level: 1, name: 'Language' })).toBeVisible();
	await expect(trail.locator('[aria-current="page"]')).toHaveText('Language');
	await expect(sections.getByRole('link', { name: 'Maps' })).not.toHaveAttribute('aria-current');

	// Each section has its own address, so Back returns to the previous one.
	await page.goBack();
	await expect(page).toHaveURL('/preferences/maps');

	// No project open: the way out is the projects.
	await expect(trail.getByRole('link', { name: 'Projects' })).toHaveAttribute('href', '/?projects');
});

test('with a project open, the way out of Preferences is its Overview', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);
	await page.getByRole('link', { name: 'Preferences' }).click();
	await expect(page).toHaveURL('/preferences/maps');

	const trail = page.getByRole('navigation', { name: 'Breadcrumb' });
	await trail.getByRole('link', { name: 'Project overview' }).click();
	await expect(page).toHaveURL(`/projects/${FIXTURE_PROJECT_ID}`);
});

test('on a phone the sections sit above the page, as in Settings', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.setViewportSize({ width: 375, height: 812 });
	await page.goto('/preferences/appearance');
	await expect(
		page.getByRole('navigation', { name: 'Preference sections' }).getByRole('link', {
			name: 'Language'
		})
	).toBeVisible();
	expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBe(
		0
	);
});
