import type { Locator } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';

const box = async (locator: Locator) => (await locator.boundingBox())!;

test('one page width: the same left edge everywhere, narrow forms beside wide tables', async ({
	page
}) => {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
	await page.setViewportSize({ width: 1440, height: 900 });
	const title = page.getByRole('heading', { level: 1 });
	const project = `/projects/${FIXTURE_PROJECT_ID}`;

	await page.goto('/?projects');
	const edge = (await box(title)).x;
	await page.goto(`${project}/data`);
	await expect.poll(async () => (await box(title)).x).toBe(edge);

	// In Settings the list of pages takes the left edge, and the titles share one beside it.
	const titles = new Set<number>();
	const pages = [
		'project',
		'project/file',
		'study-area',
		'data-sources',
		'pipeline',
		'indicators',
		'report',
		'reset'
	];
	for (const slug of pages) {
		await page.goto(`${project}/settings/${slug}`);
		titles.add((await box(title)).x);
		const list = page.getByRole('navigation', { name: 'Settings sections' });
		expect((await box(list)).x, slug).toBe(edge);
	}
	expect([...titles]).toHaveLength(1);

	// Data sources: its fields keep the reading column, its timetables run wider.
	await page.goto(`${project}/settings/data-sources`);
	const card = (name: string) =>
		page
			.getByRole('main')
			.locator('section.rounded-xl')
			.filter({ has: page.locator(`#${name}-label`) });
	for (const name of ['population', 'streets', 'timetable-days'])
		expect((await box(card(name))).width, name).toBeLessThanOrEqual(672);
	expect((await box(card('timetables'))).width).toBeGreaterThan(672);
});
