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
	await expect(page).toHaveURL('/preferences/language');
	await expect(page).toHaveTitle('Language Preferences — GHSCI');
	await expect(page.getByRole('heading', { level: 1, name: 'Language' })).toBeVisible();
	await expect(sections.getByRole('link', { name: 'Language' })).toHaveAttribute(
		'aria-current',
		'page'
	);

	// The fixture has no accounts, so no account menu: the theme is set here.
	await sections.getByRole('link', { name: 'Appearance' }).click();
	await expect(page).toHaveURL('/preferences/appearance');
	await expect(page.getByRole('heading', { level: 1, name: 'Appearance' })).toBeVisible();
	await expect(trail.locator('[aria-current="page"]')).toHaveText('Appearance');
	await expect(sections.getByRole('link', { name: 'Language' })).not.toHaveAttribute(
		'aria-current'
	);

	// Each section has its own address, so Back returns to the previous one.
	await page.goBack();
	await expect(page).toHaveURL('/preferences/language');

	// No project open: the way out is the projects.
	await expect(trail.getByRole('link', { name: 'Projects' })).toHaveAttribute('href', '/?projects');
});

test('with a project open, the way out of Preferences is its Overview', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}`);
	await page.getByRole('link', { name: 'Preferences' }).click();
	await expect(page).toHaveURL('/preferences/language');

	const trail = page.getByRole('navigation', { name: 'Breadcrumb' });
	await trail.getByRole('link', { name: 'Project overview' }).click();
	await expect(page).toHaveURL(`/projects/${FIXTURE_PROJECT_ID}`);
});

// The sections above the form filled the first screen of a phone.
for (const [name, path, list, other] of [
	['Preferences', '/preferences/appearance', 'Preference sections', 'Language'],
	[
		'Settings',
		`/projects/${FIXTURE_PROJECT_ID}/settings/study-area`,
		'Settings sections',
		'Pipeline'
	]
] as const) {
	test(`on a phone ${name} opens on the section, its list behind one button`, async ({ page }) => {
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
		await page.setViewportSize({ width: 375, height: 812 });
		await page.goto(path);
		const heading = page.getByRole('heading', { level: 1 });
		await expect(heading).toBeVisible();
		// Polled: the page's own code arrives after the frame and draws the heading again.
		await expect.poll(async () => (await heading.boundingBox())?.y).toBeLessThan(250);
		expect(
			await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
		).toBe(0);

		await page.getByRole('button', { name: list }).click();
		const sections = page.getByRole('navigation', { name: list });
		await sections.getByRole('link', { name: other }).click();
		await expect(page).toHaveURL(new RegExp(`/${other.toLowerCase()}$`));
		await expect(sections).toHaveCount(0);
	});
}
