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
	layers: [{ type_slug: 'network', name: 'Street network', count: 37559 } as VisibleLayer]
} satisfies AnalysisWorkspace;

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
