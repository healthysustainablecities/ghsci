import { render } from 'vitest-browser-svelte';
import { TOPIC_KEYS } from '#lib/test/topics.js';
import { expect, test, vi } from 'vitest';
import IndicatorsPanel from './IndicatorsPanel.svelte';
import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
import type { PickableMetric } from '#lib/components/analysis/indicatorModel.js';

function workspace(overrides: Partial<AnalysisWorkspace>): AnalysisWorkspace {
	return {
		projectId: 'p1',
		metrics: [],
		selectedFamilyKey: null,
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
		layers: [],
		reports: { status: 'absent', items: [] },
		updateReport: () => {},
		runActive: false,
		surfaceAbove: null,
		pendingPhases: [],
		...overrides
	};
}

// The panel reads copy and topic only; the map surface is the page's business.
const metric = (key: string, topic: string, summary = '') =>
	({
		key,
		label: key,
		summary,
		unitLabel: '',
		topic: TOPIC_KEYS[topic],
		topicLabel: topic
	}) as unknown as PickableMetric;

test('while computing, topics are a preview with nothing to open', async () => {
	const screen = await render(IndicatorsPanel, {
		workspace: workspace({
			indicatorProgress: { done: 14, total: 32 },
			upcomingTopics: [
				{ topic: 'access', label: 'Access to destinations', count: 10 },
				{ topic: 'walkability', label: 'Walkability', count: 5 }
			]
		})
	});

	await expect.element(screen.getByText('Computing', { exact: true })).toBeVisible();
	// The workflow bar counts the steps; the panel does not say it twice.
	expect(screen.getByText('14 of 32').query()).toBeNull();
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

test('a run still preparing the data says the indicators come next', async () => {
	// A re-run withdraws the published indicators while data preparation rebuilds
	// what they read; the tool stays, and says what is happening.
	const screen = await render(IndicatorsPanel, {
		workspace: workspace({
			runActive: true,
			pendingPhases: ['indicator_computation', 'report_generation']
		})
	});

	await expect.element(screen.getByText('Preparing data')).toBeVisible();
	await expect.element(screen.getByText(/Indicators are computed next/)).toBeVisible();
	expect(screen.getByRole('searchbox').query()).toBeNull();
});
