import { API, apiAvailable, test, expect, suppressOnboarding } from './fixtures';

// The pre-paint theme guard is the one piece of this feature the unit tiers
// cannot see: `static/theme.js` is loaded by app.html itself, before any Svelte
// code runs, and the CSP (`script-src 'self'`) is what decides whether it
// executes at all. The auto `cspGuard` fixture fails this spec on any violation,
// so a theme.js that stops being allowed shows up here and nowhere else.
//
// Deliberately NOT using the `project` fixture: this needs no analysis output,
// only a shell that renders. Nothing is seeded into `ghsci_theme` either —
// Playwright emulates a light OS preference, so the default `system` mode must
// already resolve to light, and an init script would re-run on the reload below
// and rewrite the value the persistence check is meant to verify.

const isDark = (page: import('@playwright/test').Page) =>
	page.evaluate(() => document.documentElement.classList.contains('dark'));

test.describe('Appearance', () => {
	test.beforeEach(async ({ page }, testInfo) => {
		testInfo.skip(
			!(await apiAvailable()),
			`No API at ${API}. Start it with \`make dev\` — without it the app shell never renders.`
		);
		await suppressOnboarding(page);
	});

	test('resolves the OS preference pre-paint, then persists an explicit choice', async ({
		page
	}) => {
		await page.goto('/preferences');

		// Default `system` against Playwright's light emulation.
		expect(await isDark(page)).toBe(false);
		expect(await page.evaluate(() => document.documentElement.style.colorScheme)).toBe('light');

		await page.getByRole('radio', { name: 'Dark' }).click();
		expect(await isDark(page)).toBe(true);
		expect(await page.evaluate(() => localStorage.getItem('ghsci_theme'))).toBe('"dark"');

		// The real assertion: on reload the class is set by theme.js before the
		// first paint, not by the store after hydration.
		await page.reload();
		expect(await isDark(page)).toBe(true);
		await expect(page.getByRole('radio', { name: 'Dark' })).toBeChecked();
	});
});
