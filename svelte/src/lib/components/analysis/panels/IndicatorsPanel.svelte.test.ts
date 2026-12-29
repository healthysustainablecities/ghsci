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
		layers: [],
		reports: { status: 'absent', items: [] },
		updateReport: () => {},
		runActive: false,
		resultAbove: false,
		pendingPhases: [],
		...overrides
	};
}

// The panel reads copy and topic only; the map surface is the page's business.
const metric = (key: string, topic: string, summary = '', display = 'shown') =>
	({
		key,
		label: key,
		summary,
		unitLabel: '',
		topic: TOPIC_KEYS[topic],
		topicLabel: topic,
		display
	}) as unknown as PickableMetric;

test('a metric the project hides is not listed', async () => {
	const screen = await render(IndicatorsPanel, {
		workspace: workspace({
			metrics: [
				metric('Walkability index', 'Walkability'),
				metric('Walkability relative to 25 cities', 'Walkability', '', 'hidden')
			] as never
		})
	});

	await expect.element(screen.getByText('Walkability index')).toBeVisible();
	expect(screen.getByText('Walkability relative to 25 cities').query()).toBeNull();
});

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
	// The run's status counts the steps; the panel does not say it twice.
	expect(screen.getByText('14 of 32').query()).toBeNull();
	await expect.element(screen.getByText('Access to destinations')).toBeVisible();
	await expect.element(screen.getByText('10')).toBeVisible();
	expect(screen.getByRole('button').elements()).toHaveLength(0);
	expect(screen.getByRole('combobox').query()).toBeNull();
});

test('once published, the panel is the searchable list and a click maps the metric', async () => {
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

	await screen.getByRole('combobox').fill('supermarket');
	await expect.element(screen.getByText('Food', { exact: true })).toBeVisible();
	expect(screen.getByText('Walkability index').query()).toBeNull();

	await screen.getByText('Food', { exact: true }).click();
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
	expect(screen.getByRole('combobox').query()).toBeNull();
});

test('a run preparing the data again keeps the list of the results already there', async () => {
	const screen = await render(IndicatorsPanel, {
		workspace: workspace({
			metrics: [metric('Walkability index', 'Walkability')],
			runActive: true,
			pendingPhases: ['indicator_computation', 'report_generation']
		})
	});
	await expect.element(screen.getByText('Walkability index')).toBeVisible();
	expect(screen.getByText('Preparing data').query()).toBeNull();
});

test('during a recomputation the published list remains usable', async () => {
	const screen = await render(IndicatorsPanel, {
		workspace: workspace({
			metrics: [metric('Walkability index', 'Walkability')],
			indicatorProgress: { done: 1, total: 8 }
		})
	});
	await expect.element(screen.getByText('Walkability index')).toBeVisible();
	await expect.element(screen.getByRole('combobox')).toBeEnabled();
});
