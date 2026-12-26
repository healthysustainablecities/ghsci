import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';

// On a touch screen every button is at least 44 px each way (ui/button), and the page
// still fits the phone. A link in a sentence keeps the sentence's height.

test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

const PROJECT = `/projects/${FIXTURE_PROJECT_ID}`;

for (const path of [
	'',
	'/analysis',
	'/data',
	'/settings/region',
	'/settings/general',
	'/settings/maintenance',
	'/settings/gtfs'
])
	test(`buttons are big enough to touch: ${path || '/overview'}`, async ({ page }) => {
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_without_map_results);
		await page.goto(PROJECT + path);
		const buttons = page.locator('main [data-slot="button"]:visible, header nav a');
		await expect(buttons.first()).toBeVisible();
		await page.waitForLoadState('networkidle');

		// The top bar's icons keep their size: a touch reaches around them instead.
		const bar = page.getByTestId('utility-actions').locator('> *');
		const missed = await bar.evaluateAll((icons) =>
			icons.flatMap((one) => {
				const { x, y, width, height } = one.getBoundingClientRect();
				const [cx, cy] = [x + width / 2, y + height / 2];
				return [
					[-18, 0],
					[18, 0],
					[0, -20],
					[0, 20]
				]
					.filter(([dx, dy]) => !one.contains(document.elementFromPoint(cx + dx, cy + dy)))
					.map((at) => `${one.getAttribute('aria-label')} at ${at}`);
			})
		);
		expect(missed).toEqual([]);

		const small = await buttons.evaluateAll((all) =>
			all
				.map((one) => ({ box: one.getBoundingClientRect(), html: one.outerHTML.slice(-120) }))
				.filter(({ box }) => box.width < 44 || box.height < 44)
				.map(({ box, html }) => `${box.width} x ${box.height}: ${html}`)
		);
		expect(small).toEqual([]);
		expect(
			await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
		).toBe(0);
	});

test('the run panel is big enough to touch, and fits the phone', async ({ page }) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current_without_map_results);
	await page.goto(`${PROJECT}/data`);
	await page.getByRole('button', { name: /Details$/ }).click();
	const sheet = page.getByRole('dialog', { name: 'Run details' });
	await expect(sheet.getByRole('heading', { level: 2, name: /./ }).last()).toBeVisible();
	const small = await sheet.locator('button:visible, a:visible').evaluateAll((all) =>
		all
			.map((one) => ({ box: one.getBoundingClientRect(), html: one.outerHTML.slice(0, 160) }))
			.filter(({ box }) => box.width < 44 || box.height < 44)
			.map(({ box, html }) => `${box.width} x ${box.height}: ${html}`)
	);
	expect(small).toEqual([]);
	expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBe(
		0
	);
});
