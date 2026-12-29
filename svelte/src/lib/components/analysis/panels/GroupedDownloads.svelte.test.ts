import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import { placed } from '#lib/test/topics.js';
import GroupedDownloads from './GroupedDownloads.svelte';
import type { AnalysisWorkspace, VisibleLayer } from '#lib/analysis/workspace.js';
import type { PickableMetric } from '#lib/components/analysis/indicatorModel.js';

const metric = (key: string, label: string, rsid: string, display = 'shown') =>
	({
		...placed(key, label, 'walkability'),
		paint: { item: { result_set_id: rsid } },
		display
	}) as unknown as PickableMetric;

test('a metric the project hides from the list is still downloadable', async () => {
	const screen = await render(GroupedDownloads, {
		workspace: {
			...workspace,
			metrics: [metric('z', 'Walkability relative to 25 cities', 'rs-z', 'hidden')]
		} as unknown as AnalysisWorkspace
	});
	await expect
		.element(screen.getByRole('checkbox', { name: 'Walkability relative to 25 cities' }))
		.toBeVisible();
});

const workspace = {
	projectId: 'p1',
	metrics: [metric('walk', 'Walkability', 'rs-walk'), metric('food', 'Access to food', 'rs-food')],
	selectedFamilyKey: 'walk',
	layers: [
		{ id: 'network', type_slug: 'network', name: 'Street network', count: 37559 } as VisibleLayer
	],
	reports: { status: 'absent', items: [] } as AnalysisWorkspace['reports'],
	updateReport: () => {},
	runActive: false,
	pendingPhases: [] as readonly string[]
} as unknown as AnalysisWorkspace;

const report = (language: string) => ({
	report_id: `run-${language}`,
	name: 'Report',
	language,
	format: 'pdf',
	download_url: `/api/v1/projects/p1/reports/run-${language}`,
	view_url: `/api/v1/projects/p1/reports/run-${language}?view=true`,
	completed_at: '2026-10-10T12:00:00Z'
});

test('indicators under their groups, by their short names, found by the full ones', async () => {
	const market = placed('food', 'Food market', 'access', 'food_shops', 'Access to a fresh one');
	const screen = await render(GroupedDownloads, {
		workspace: {
			...workspace,
			metrics: [{ ...market, paint: { item: { result_set_id: 'rs' } } }]
		} as unknown as AnalysisWorkspace
	});
	const tick = screen
		.getByRole('list', { name: 'Food shops' })
		.getByRole('checkbox', { name: 'Food market' });
	await expect.element(tick).toBeVisible();
	await screen.getByRole('searchbox').fill('fresh');
	await expect.element(tick).toBeVisible();
	await screen.getByRole('searchbox').fill('food shops');
	await expect.element(tick).toBeVisible();
});

test('ticking a layer row and choosing CSV downloads the ticked files', async () => {
	const clicked: string[] = [];
	vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
		this: HTMLAnchorElement
	) {
		clicked.push(new URL(this.href).pathname + new URL(this.href).search);
	});
	const screen = await render(GroupedDownloads, { workspace });

	expect(screen.getByRole('listbox').query()).toBeNull();
	await expect.element(screen.getByRole('checkbox', { name: 'Walkability' })).toBeChecked();
	await expect.element(screen.getByRole('checkbox', { name: 'Street network' })).not.toBeChecked();
	await expect.element(screen.getByText('On the map')).toBeVisible();
	await screen.getByText('Street network').click();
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

test('one row, and one file, for each feature type', async () => {
	const entry = (id: string, type_slug: string, name: string, render_as = 'fill') =>
		({ id, type_slug, name, count: 1, render_as }) as VisibleLayer;
	const population = entry('population', 'grid_cell', 'Population');
	const withLayers = (layers: VisibleLayer[]) => ({
		workspace: { ...workspace, selectedFamilyKey: null, layers } as AnalysisWorkspace
	});
	const screen = await render(
		GroupedDownloads,
		withLayers([
			population,
			entry('heat_pop_density', 'grid_cell', 'Population density around each square'),
			entry('heat_lst', 'grid_cell', 'Land surface temperature'),
			entry('heat_albedo', 'landsat_hot_season', 'Surface reflectivity', 'raster')
		])
	);
	const grid = screen.getByRole('checkbox', { name: 'Population and heat index inputs' });
	const landsat = screen.getByRole('checkbox', {
		// The image holds the temperature too, though only its reflectivity is drawn.
		name: 'Land surface temperature and reflectivity'
	});
	await expect.element(landsat).toBeVisible();
	// The satellite image says what it is; the grid's row keeps its count.
	expect(screen.getByText('GeoTIFF').elements()).toHaveLength(1);
	expect(screen.getByRole('checkbox').elements()).toHaveLength(4); // and the two indicators
	await grid.click();
	await landsat.click();
	await expect.element(screen.getByRole('button', { name: 'Download 2 layers' })).toBeEnabled();
	// A layer is found by its own name inside a shared file.
	await screen.getByRole('searchbox').fill('around each square');
	await expect.element(grid).toBeVisible();
	await expect.element(landsat).not.toBeInTheDocument();
	await screen.unmount();

	const without = await render(GroupedDownloads, withLayers([population]));
	await expect
		.element(without.getByRole('checkbox', { name: 'Population', exact: true }))
		.toBeVisible();
});

test('the button is disabled with nothing ticked', async () => {
	const screen = await render(GroupedDownloads, {
		workspace: { ...workspace, selectedFamilyKey: null }
	});
	await expect.element(screen.getByRole('button', { name: 'Download 0 layers' })).toBeDisabled();
});

test('the report: View in a new tab, Download saves', async () => {
	const screen = await render(GroupedDownloads, {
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
	const download = screen.getByRole('link', { name: 'Download the report in English' });
	await expect.element(download).toHaveAttribute('download');
	await expect
		.element(screen.getByRole('link', { name: 'View the report in Spanish' }))
		.toBeVisible();
});

test('an out-of-date report offers an update', async () => {
	const updateReport = vi.fn();
	const screen = await render(GroupedDownloads, {
		workspace: { ...workspace, reports: { status: 'stale', items: [report('en')] }, updateReport }
	});
	await expect.element(screen.getByText(/Out of date/)).toBeVisible();
	await screen.getByRole('button', { name: 'Update report' }).click();
	expect(updateReport).toHaveBeenCalledOnce();
});

test('results without a report offer to make one; a run in progress offers nothing', async () => {
	const screen = await render(GroupedDownloads, { workspace });
	await expect.element(screen.getByRole('button', { name: 'Make the report' })).toBeVisible();
	const busy = await render(GroupedDownloads, {
		workspace: { ...workspace, reports: { status: 'updating', items: [] } }
	});
	await expect.element(busy.getByText('Being made…')).toBeVisible();
});

test("legacy GHSCI's tables, each as GeoParquet or GeoPackage", async () => {
	const screen = await render(GroupedDownloads, { workspace });
	await expect
		.element(screen.getByRole('link', { name: 'Download Sample points as GeoPackage' }))
		.toHaveAttribute(
			'href',
			'/api/v1/projects/p1/exports/legacy/indicators_sample_points?format=gpkg'
		);
	await expect
		.element(screen.getByRole('link', { name: 'Download Grid cells as GeoParquet' }))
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
	const screen = await render(GroupedDownloads, { workspace });
	await screen.getByRole('link', { name: 'Download Sample points as GeoPackage' }).click();
	const alert = screen.getByRole('alert');
	await expect.element(alert).toHaveTextContent('no per-point results: run the analysis again');
	// Wrapping, not clipped: no truncating ancestor.
	expect(alert.element().closest('.truncate')).toBeNull();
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
	const screen = await render(GroupedDownloads, { workspace });
	await screen.getByRole('link', { name: 'Download Grid cells as GeoPackage' }).click();
	await vi.waitFor(() => expect(saved).toEqual(['indicators_grid.gpkg']));
	await expect.element(screen.getByRole('alert')).not.toBeInTheDocument();
	vi.restoreAllMocks();
});

test('the layers-are-GeoJSON caveat shows only for CSV with a layer ticked', async () => {
	const screen = await render(GroupedDownloads, { workspace });
	const caveat = screen.getByText(/input layers are always GeoJSON/);
	await expect.element(caveat).not.toBeInTheDocument();
	await screen.getByRole('radio', { name: 'CSV' }).click();
	await expect.element(caveat).not.toBeInTheDocument();
	await screen.getByText('Street network').click();
	await expect.element(caveat).toBeVisible();
});

test('the legacy note is behind an info button', async () => {
	const screen = await render(GroupedDownloads, { workspace });
	await expect.element(screen.getByText(/Left out, as GHSCI holds none/)).not.toBeInTheDocument();
	await screen.getByRole('button', { name: 'More information' }).click();
	await expect.element(screen.getByText(/Left out, as GHSCI holds none/)).toBeVisible();
});

test('search finds the report and the legacy tables by their translated group words', async () => {
	const screen = await render(GroupedDownloads, {
		workspace: { ...workspace, reports: { status: 'available', items: [report('en')] } }
	});
	const search = screen.getByRole('searchbox');
	await search.fill('legacy ghsci');
	await expect.element(screen.getByText('Sample points')).toBeVisible();
	expect(screen.getByText('Street network').query()).toBeNull();
	await search.fill('report');
	await expect
		.element(screen.getByRole('link', { name: 'View the report in English' }))
		.toBeVisible();
	expect(screen.getByText('Sample points').query()).toBeNull();
});
