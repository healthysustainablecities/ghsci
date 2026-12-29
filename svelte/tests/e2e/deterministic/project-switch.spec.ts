import type { Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';

// Going to another project keeps this one's page until the other's is ready, and then
// shows it whole: nothing of it comes, goes and comes again.

const OTHER = '00000000-0000-4000-8000-000000000002';
const OVERVIEW = `/projects/${FIXTURE_PROJECT_ID}`;

/** The city card, when it is the named city's. */
const card = (page: Page, name: string) =>
	page.locator('[aria-labelledby="city-profile-title"]').filter({ hasText: name });

test.beforeEach(async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_without_map_results);
	// A second project, which is the first one under another name.
	await page.route('**/api/v1/**', async (route) => {
		await new Promise((resolve) => setTimeout(resolve, 80)); // As a server takes.
		const url = route.request().url();
		const { pathname } = new URL(url);
		if (pathname === '/api/v1/projects')
			return route.fulfill({
				json: [
					[FIXTURE_PROJECT_ID, 'Deterministic City'],
					[OTHER, 'Other Town']
				].map(([project_id, name]) => ({
					project_id,
					name,
					codename: name.toLowerCase().replace(' ', '-'),
					created_at: '2026-01-01T00:00:00Z',
					origin_template_id: null
				}))
			});
		if (pathname === `/api/v1/projects/${OTHER}/draft`)
			return route.fulfill({
				json: {
					name: 'Other Town',
					codename: 'other-town',
					target_year: 2025,
					country: { code: 'IT' },
					region: { kind: 'place', query: 'Other Town', osm_type: 'relation', osm_id: 2 }
				}
			});
		return route.fallback({ url: url.replaceAll(OTHER, FIXTURE_PROJECT_ID) });
	});
});

test('the city card is changed once, never taken away or covered', async ({ page }) => {
	await page.goto(OVERVIEW);
	await expect(card(page, 'Deterministic City')).toContainText('81%');
	await expect(page.getByTestId('map-curtain')).toHaveCSS('opacity', '0');

	// Each thing a reader sees where the card is, frame by frame, until told to stop.
	await page.evaluate(() => {
		const seen: string[] = [];
		(window as unknown as { seen: string[] }).seen = seen;
		const first = document.querySelector('[aria-labelledby="city-profile-title"]')!;
		const { x, y, width } = first.getBoundingClientRect();
		const watch = () => {
			requestAnimationFrame(watch);
			// An open menu takes the pointer from the rest of the page.
			if (getComputedStyle(document.body).pointerEvents === 'none') return;
			const top = document.elementFromPoint(x + width / 2, y + 30);
			// Nor is a page being left there for the pointer: its card has only to be in it.
			const shown = document.querySelector('main[inert]')
				? document.querySelector('[aria-labelledby="city-profile-title"]')
				: top?.closest('[aria-labelledby="city-profile-title"]');
			const state = !shown
				? 'no card'
				: shown.textContent?.includes('81%')
					? (shown.querySelector('h1')?.textContent?.trim() ?? '')
					: 'an empty card';
			if (state !== seen.at(-1)) seen.push(state);
		};
		watch();
	});

	await page.getByRole('button', { name: 'Switch project' }).click();
	await page.getByRole('menuitem', { name: 'Other Town' }).click();
	await expect(page).toHaveURL(`/projects/${OTHER}`);
	await expect(card(page, 'Other Town')).toContainText('81%');
	await expect(page.getByTestId('map-curtain')).toHaveAttribute('data-revealed', 'true');
	expect(await page.evaluate(() => (window as unknown as { seen: string[] }).seen)).toEqual([
		'Deterministic City',
		'Other Town'
	]);
});

test('a second click on the way wins', async ({ page }) => {
	await page.goto(OVERVIEW);
	await expect(card(page, 'Deterministic City')).toContainText('81%');
	// The other project never answers: its page must not come up under the settings.
	let release = () => {};
	const held = new Promise<void>((resolve) => (release = resolve));
	await page.route(`**/api/v1/projects/${OTHER}/draft`, async (route) => {
		await held;
		await route.fallback();
	});
	await page.getByRole('button', { name: 'Switch project' }).click();
	await page.getByRole('menuitem', { name: 'Other Town' }).click();
	await page.locator('header a[href*="/settings/"]').click();
	await expect(page).toHaveURL(`${OVERVIEW}/settings/project`);
	await expect(page.getByRole('heading', { level: 1, name: 'Project' })).toBeVisible();
	release();
	await page.waitForTimeout(2500); // Past the longest a page waits.
	await expect(page.getByRole('heading', { level: 1, name: 'Project' })).toBeVisible();
	await expect(
		page.getByRole('button', { name: 'Deterministic City. Switch project' })
	).toBeVisible();
});

test('the project one is on can be chosen again on the way to another', async ({ page }) => {
	await page.goto(OVERVIEW);
	await expect(card(page, 'Deterministic City')).toContainText('81%');
	await page.route(`**/api/v1/projects/${OTHER}/draft`, async (route) => {
		await new Promise((resolve) => setTimeout(resolve, 1500));
		await route.fallback();
	});
	for (const name of ['Other Town', 'Deterministic City']) {
		await page.getByRole('button', { name: 'Switch project' }).click();
		await page.getByRole('menuitem', { name }).click();
	}
	await page.waitForTimeout(2500); // Past the longest a page waits.
	await expect(page).toHaveURL(OVERVIEW);
	await expect(card(page, 'Deterministic City')).toBeVisible();
	await expect(page.locator('#main-content')).not.toHaveAttribute('inert');
});

test('settings changed just before a switch are saved to their own project', async ({ page }) => {
	const saved: { id: string; name: string }[] = [];
	await page.route('**/api/v1/projects/*/draft', async (route) => {
		const request = route.request();
		if (request.method() !== 'PUT') return route.fallback();
		const id = new URL(request.url()).pathname.split('/').at(-2)!;
		saved.push({ id, name: request.postDataJSON().name });
		await route.fulfill({ json: request.postDataJSON() });
	});
	await page.goto(`${OVERVIEW}/settings/project/file`);
	await expect(page.getByRole('textbox', { name: /yaml/i })).toBeVisible();
	await page.locator('input[type="file"]').setInputFiles({
		name: 'project.yaml',
		mimeType: 'application/yaml',
		buffer: Buffer.from('name: Renamed\ncodename: deterministic-city\n')
	});
	await page.getByRole('button', { name: 'Replace' }).click();
	await page.getByRole('button', { name: 'Switch project' }).click();
	await page.getByRole('menuitem', { name: 'Other Town' }).click();
	await expect(page).toHaveURL(`/projects/${OTHER}/settings/project/file`);
	await page.waitForTimeout(1500); // Past the autosave's delay.
	expect(saved).toContainEqual({ id: FIXTURE_PROJECT_ID, name: 'Renamed' });
	expect(saved).not.toContainEqual({ id: OTHER, name: 'Renamed' });
});
