import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import DownloadPanel from './DownloadPanel.svelte';
import type { AnalysisWorkspace, VisibleLayer } from '#lib/analysis/workspace.js';
import type { PickableMetric } from '#lib/components/analysis/indicatorModel.js';

const metric = (key: string, label: string, rsid: string) =>
	({ key, label, paint: { item: { result_set_id: rsid } } }) as unknown as PickableMetric;

const workspace = {
	projectId: 'p1',
	metrics: [metric('walk', 'Walkability', 'rs-walk'), metric('food', 'Access to food', 'rs-food')],
	selectedFamilyKey: 'walk',
	indicatorProgress: null,
	upcomingTopics: [],
	selectFamily: () => {},
	areaMeasures: [],
	areaMeasure: null,
	areaRows: [],
	areasOverlap: false,
	areasAddUp: null,
	selectAreaMeasure: () => {},
	areaCsv: () => '',
	layers: [{ type_slug: 'network', name: 'Street network', count: 37559 } as VisibleLayer],
	reports: { status: 'absent', items: [] } as AnalysisWorkspace['reports'],
	updateReport: () => {},
	runActive: false,
	surfaceAbove: null,
	pendingPhases: [] as readonly string[]
} satisfies AnalysisWorkspace;

const report = (language: string) => ({
	report_id: `run-${language}`,
	name: 'Spatial indicators for healthy and sustainable cities',
	language,
	format: 'pdf',
	download_url: `/api/v1/projects/p1/reports/run-${language}`,
	view_url: `/api/v1/projects/p1/reports/run-${language}?view=true`,
	completed_at: '2026-10-10T12:00:00Z'
});

test('downloads the ticked layers, one file each, in the chosen format', async () => {
	const clicked: string[] = [];
	vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
		this: HTMLAnchorElement
	) {
		clicked.push(new URL(this.href).pathname + new URL(this.href).search);
	});
	const screen = await render(DownloadPanel, { workspace });

	// The indicator on the map starts ticked.
	await expect.element(screen.getByRole('checkbox', { name: 'Walkability' })).toBeChecked();
	await expect.element(screen.getByText('On the map')).toBeVisible();
	await screen.getByRole('checkbox', { name: 'Street network' }).click();
	await screen.getByRole('radio', { name: 'CSV' }).click();
	await screen.getByRole('button', { name: 'Download 2 layers' }).click();

	await vi.waitFor(() =>
		expect(clicked).toEqual([
			'/api/v1/projects/p1/indicator-results/rs-walk/export?format=csv',
			'/api/v1/projects/p1/layers/network/export'
		])
	);
	vi.restoreAllMocks();
});

test('nothing ticked, nothing to download', async () => {
	const screen = await render(DownloadPanel, {
		workspace: { ...workspace, selectedFamilyKey: null }
	});
	await expect.element(screen.getByRole('button', { name: 'Download 0 layers' })).toBeDisabled();
});

test('the report: per language, viewed in a new tab or downloaded', async () => {
	const screen = await render(DownloadPanel, {
		workspace: {
			...workspace,
			reports: { status: 'available', items: [report('en'), report('es')] }
		}
	});

	const view = screen.getByRole('link', { name: 'View the report in English' });
	await expect
		.element(view)
		.toHaveAttribute('href', '/api/v1/projects/p1/reports/run-en?view=true');
	await expect.element(view).toHaveAttribute('target', '_blank');
	await expect.element(view).not.toHaveAttribute('download');
	const download = screen.getByRole('link', { name: 'Download the report in English' });
	await expect.element(download).toHaveAttribute('href', '/api/v1/projects/p1/reports/run-en');
	await expect.element(download).toHaveAttribute('download');
	await expect
		.element(screen.getByRole('link', { name: 'View the report in Spanish' }))
		.toBeVisible();
	await expect
		.element(screen.getByRole('button', { name: 'Update report' }))
		.not.toBeInTheDocument();
});

test('an out-of-date report keeps its links and offers an update', async () => {
	const updateReport = vi.fn();
	const screen = await render(DownloadPanel, {
		workspace: { ...workspace, reports: { status: 'stale', items: [report('en')] }, updateReport }
	});

	await expect
		.element(screen.getByRole('link', { name: 'Download the report in English' }))
		.toBeVisible();
	await expect.element(screen.getByText(/Out of date/)).toBeVisible();
	await screen.getByRole('button', { name: 'Update report' }).click();
	expect(updateReport).toHaveBeenCalledOnce();
});

test('results without a report offer to make one', async () => {
	const screen = await render(DownloadPanel, { workspace });

	await expect.element(screen.getByText('Not made yet.')).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Make the report' })).toBeVisible();
});

test('a report being made offers nothing to click', async () => {
	const screen = await render(DownloadPanel, {
		workspace: { ...workspace, reports: { status: 'updating', items: [] } }
	});

	await expect.element(screen.getByText('Being made…')).toBeVisible();
	await expect.element(screen.getByRole('button', { name: /report/ })).not.toBeInTheDocument();
});

test('a run that will make the report says so, and offers nothing to click', async () => {
	const screen = await render(DownloadPanel, {
		workspace: {
			...workspace,
			reports: { status: 'stale', items: [report('en')] },
			runActive: true,
			pendingPhases: ['indicator_computation', 'report_generation']
		}
	});

	await expect
		.element(screen.getByRole('link', { name: 'Download the report in English' }))
		.toBeVisible();
	await expect.element(screen.getByText('This run will update it.')).toBeVisible();
	await expect.element(screen.getByRole('button', { name: /report/ })).not.toBeInTheDocument();
});

test('a run that leaves the report out keeps the note but offers no update', async () => {
	// The server refuses a second run while one is active.
	const screen = await render(DownloadPanel, {
		workspace: {
			...workspace,
			reports: { status: 'stale', items: [report('en')] },
			runActive: true
		}
	});

	await expect.element(screen.getByText(/Out of date/)).toBeVisible();
	await expect
		.element(screen.getByRole('button', { name: 'Update report' }))
		.not.toBeInTheDocument();
});

test("legacy GHSCI's three tables, each as GeoParquet or GeoPackage", async () => {
	const screen = await render(DownloadPanel, { workspace });
	const link = screen.getByRole('link', { name: 'Download Sample points as GeoPackage' });
	await expect
		.element(link)
		.toHaveAttribute(
			'href',
			'/api/v1/projects/p1/exports/legacy/indicators_sample_points?format=gpkg'
		);
	await expect
		.element(screen.getByRole('link', { name: 'Download Grid cells as GeoParquet' }))
		.toHaveAttribute(
			'href',
			'/api/v1/projects/p1/exports/legacy/indicators_grid?format=geoparquet'
		);
	await expect
		.element(screen.getByRole('link', { name: 'Download City as GeoPackage' }))
		.toBeVisible();
});

test('a refused legacy table shows the reason next to it', async () => {
	vi.spyOn(globalThis, 'fetch').mockResolvedValue(
		new Response(
			JSON.stringify({
				status: 409,
				title: 'Precondition failed',
				detail: 'no per-point results: run the analysis again'
			}),
			{ status: 409, headers: { 'content-type': 'application/problem+json' } }
		)
	);
	const screen = await render(DownloadPanel, { workspace });

	await screen.getByRole('link', { name: 'Download Sample points as GeoPackage' }).click();

	await expect
		.element(screen.getByRole('alert'))
		.toHaveTextContent('no per-point results: run the analysis again');
	vi.restoreAllMocks();
});

test("a legacy table is saved under the server's file name", async () => {
	vi.spyOn(globalThis, 'fetch').mockResolvedValue(
		new Response(new Blob(['x']), {
			status: 200,
			headers: { 'content-disposition': 'attachment; filename="indicators_grid.gpkg"' }
		})
	);
	const saved: string[] = [];
	vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
		this: HTMLAnchorElement
	) {
		if (this.href.startsWith('blob:')) saved.push(this.download);
	});
	const screen = await render(DownloadPanel, { workspace });

	await screen.getByRole('link', { name: 'Download Grid cells as GeoPackage' }).click();

	await vi.waitFor(() => expect(saved).toEqual(['indicators_grid.gpkg']));
	expect(fetch).toHaveBeenCalledWith(
		expect.stringContaining('/api/v1/projects/p1/exports/legacy/indicators_grid?format=gpkg'),
		expect.anything()
	);
	await expect.element(screen.getByRole('alert')).not.toBeInTheDocument();
	vi.restoreAllMocks();
});
