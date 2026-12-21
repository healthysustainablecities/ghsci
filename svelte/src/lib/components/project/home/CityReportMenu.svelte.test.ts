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
	view_url: `/api/v1/projects/p1/reports/r-${language}?view=true`,
	completed_at: '2026-10-10T12:00:00Z'
});

test('one PDF per language, to view in a new tab or to download', async () => {
	const clicked: string[] = [];
	vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
		this: HTMLAnchorElement
	) {
		const url = new URL(this.href);
		clicked.push(`${url.pathname}${url.search} ${this.target || 'download'}`);
	});
	const reports: WorkspaceReports = { status: 'available', items: [report('en'), report('es')] };
	const screen = await render(CityReportMenu, { reports });

	await screen.getByRole('button', { name: 'Full spatial report (PDF)' }).click();
	const view = screen.getByRole('group', { name: 'View' });
	const download = screen.getByRole('group', { name: 'Download' });
	await expect.element(view.getByRole('menuitem', { name: 'English' })).toBeVisible();
	await expect.element(download.getByRole('menuitem', { name: 'Spanish' })).toBeVisible();
	expect(screen.getByText(/Out of date/).query()).toBeNull();

	await view.getByRole('menuitem', { name: 'Spanish' }).click();
	await screen.getByRole('button', { name: 'Full spatial report (PDF)' }).click();
	await screen
		.getByRole('group', { name: 'Download' })
		.getByRole('menuitem', { name: 'Spanish' })
		.click();
	expect(clicked).toEqual([
		'/api/v1/projects/p1/reports/r-es?view=true _blank',
		'/api/v1/projects/p1/reports/r-es download'
	]);
	vi.restoreAllMocks();
});

test('an out-of-date report still downloads, and says where to update it', async () => {
	const screen = await render(CityReportMenu, {
		reports: { status: 'stale', items: [report('en')] }
	});
	await screen.getByRole('button', { name: 'Full spatial report (PDF)' }).click();
	await expect
		.element(screen.getByText('Out of date. Update it from Analysis › Download.'))
		.toBeVisible();
	await expect
		.element(
			screen.getByRole('group', { name: 'Download' }).getByRole('menuitem', { name: 'English' })
		)
		.toBeVisible();
});

test("the viewer's own language comes first", async () => {
	// The app is in English here; the project listed Spanish first.
	const screen = await render(CityReportMenu, {
		reports: { status: 'available', items: [report('es'), report('en')] }
	});
	await screen.getByRole('button', { name: 'Full spatial report (PDF)' }).click();
	const view = screen.getByRole('group', { name: 'View' });
	await expect.element(view.getByRole('menuitem', { name: 'Spanish' })).toBeVisible();
	const order = (group: typeof view) =>
		group
			.getByRole('menuitem')
			.elements()
			.map((item) => item.textContent?.trim());
	expect(order(view)).toEqual(['English', 'Spanish']);
	expect(order(screen.getByRole('group', { name: 'Download' }))).toEqual(['English', 'Spanish']);
});
