import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import IndicatorsPanel from './IndicatorsPanel.svelte';
import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';

function workspace(overrides: Partial<AnalysisWorkspace>): AnalysisWorkspace {
	return {
		projectId: 'p1',
		metrics: [],
		selectedFamilyKey: null,
		selectedMetric: null,
		selectedItem: null,
		indicatorStatus: 'available',
		hasCityIndicators: false,
		indicatorProgress: null,
		upcomingTopics: [],
		selectFamily: () => {},
		indicatorVisible: true,
		setIndicatorVisible: () => {},
		cityValue: null,
		layers: [],
		...overrides
	} as AnalysisWorkspace;
}

const metric = (key: string, topic: string, summary = '') =>
	({ key, label: key, summary, unitLabel: '', topicLabel: topic, paint: null, kpi: null }) as const;

test('while computing, topics are a preview with nothing to open', async () => {
	const screen = await render(IndicatorsPanel, {
		workspace: workspace({
			indicatorProgress: { done: 14, total: 32 },
			upcomingTopics: [
				{ label: 'Access to destinations', count: 10 },
				{ label: 'Walkability', count: 5 }
			]
		})
	});

	await expect.element(screen.getByText('14 of 32')).toBeVisible();
	await expect.element(screen.getByText('Access to destinations')).toBeVisible();
	await expect.element(screen.getByText('10')).toBeVisible();
	expect(screen.getByRole('button').elements()).toHaveLength(0);
	expect(screen.getByRole('searchbox').query()).toBeNull();
});

test('once published, a search narrows the cards and a click maps the metric', async () => {
	const selectFamily = vi.fn();
	const screen = await render(IndicatorsPanel, {
		workspace: workspace({
			metrics: [
				metric('Access to food', 'Access to destinations', 'supermarket within 500 m'),
				metric('Walkability index', 'Walkability')
			] as never,
			selectedFamilyKey: 'Walkability index',
			selectFamily
		})
	});

	await expect
		.element(screen.getByRole('button', { name: 'Walkability index' }))
		.toHaveAttribute('aria-pressed', 'true');
	await screen.getByRole('searchbox', { name: 'Search indicators' }).fill('supermarket');
	await expect.element(screen.getByRole('button', { name: 'Access to food' })).toBeVisible();
	expect(screen.getByRole('button', { name: 'Walkability index' }).query()).toBeNull();

	await screen.getByRole('button', { name: 'Access to food' }).click();
	expect(selectFamily).toHaveBeenCalledWith('Access to food');
});
