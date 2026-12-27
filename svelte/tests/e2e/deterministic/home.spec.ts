import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';

// The home address, loaded and not reached by a link: it is drawn only once the sign-in
// is known, after the router's first navigation has ended.

const POINTER = 'ghsci_current_project_id';
const GONE = '00000000-0000-4000-8000-000000000009';

test.beforeEach(async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_without_map_results);
});

test('opens the last project', async ({ page }) => {
	await page.addInitScript(
		([key, id]) => localStorage.setItem(key, id),
		[POINTER, FIXTURE_PROJECT_ID]
	);
	await page.goto('/');
	await expect(page).toHaveURL(`/projects/${FIXTURE_PROJECT_ID}`);
});

test('shows the projects when the last one is gone', async ({ page }) => {
	const asked: string[] = [];
	await page.route(`**/api/v1/projects/${GONE}/**`, (route) => {
		asked.push(route.request().method());
		return route.fulfill({ status: 404, json: { code: 'not_found', status: 404 } });
	});
	await page.addInitScript(([key, id]) => localStorage.setItem(key, id), [POINTER, GONE]);
	await page.goto('/');
	await expect(page.getByRole('heading', { name: 'Projects' })).toBeVisible();
	expect(asked.filter((method) => method !== 'GET')).toEqual([]); // It is not made again.
});

test('opens the New project dialog from its address', async ({ page }) => {
	await page.goto('/?new-project');
	await expect(page.getByRole('dialog')).toBeVisible();
	await expect(page).toHaveURL('/');
});

test('goes back to the project from its name in the top bar', async ({ page }) => {
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/data`);
	await page.locator('header a[href="/"]').click();
	await expect(page).toHaveURL(`/projects/${FIXTURE_PROJECT_ID}`);
});
