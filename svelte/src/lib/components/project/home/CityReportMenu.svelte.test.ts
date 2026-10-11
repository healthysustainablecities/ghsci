import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import CityReportMenu from './CityReportMenu.svelte';
import type { WorkspaceReports } from '#lib/api/workspace.js';

const report = (language: string) => ({
	report_id: `r-${language}`,
	name: 'Spatial indicators',
	language,
	format: 'pdf',
	download_url: `/api/v1/projects/p1/reports/r-${language}`,
	completed_at: '2026-10-10T12:00:00Z'
});

test('one PDF per language, by its name, downloading its own URL', async () => {
	const clicked: string[] = [];
	vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
		this: HTMLAnchorElement
	) {
		clicked.push(new URL(this.href).pathname);
	});
	const reports: WorkspaceReports = { status: 'available', items: [report('en'), report('es')] };
	const screen = await render(CityReportMenu, { reports });

	await screen.getByRole('button', { name: 'Report' }).click();
	await expect.element(screen.getByRole('menuitem', { name: /English/ })).toBeVisible();
	await expect.element(screen.getByRole('menuitem', { name: /Spanish/ })).toBeVisible();
	expect(screen.getByText(/Out of date/).query()).toBeNull();

	await screen.getByRole('menuitem', { name: /Spanish/ }).click();
	expect(clicked).toEqual(['/api/v1/projects/p1/reports/r-es']);
	vi.restoreAllMocks();
});

test('an out-of-date report still downloads, and says where to update it', async () => {
	const screen = await render(CityReportMenu, {
		reports: { status: 'stale', items: [report('en')] }
	});
	await screen.getByRole('button', { name: 'Report' }).click();
	await expect
		.element(screen.getByText('Out of date. Update it from Analysis › Download.'))
		.toBeVisible();
	await expect.element(screen.getByRole('menuitem', { name: /English/ })).toBeVisible();
});

test("the viewer's own language comes first", async () => {
	// The app is in English here; the project listed Spanish first.
	const screen = await render(CityReportMenu, {
		reports: { status: 'available', items: [report('es'), report('en')] }
	});
	await screen.getByRole('button', { name: 'Report' }).click();
	await expect.element(screen.getByRole('menuitem', { name: /Spanish/ })).toBeVisible();
	const order = screen
		.getByRole('menuitem')
		.elements()
		.map((item) => item.textContent?.replace(/\s+/g, ' ').trim());
	expect(order).toEqual(['English PDF', 'Spanish PDF']);
});
