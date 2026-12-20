import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import { TOPIC_KEYS } from '#lib/test/topics.js';
import IndicatorList from './IndicatorList.svelte';
import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
import type { PickableMetric } from '#lib/components/analysis/indicatorModel.js';

const metric = (key: string, label: string, topic = 'Walkability') =>
	({
		key,
		label,
		summary: '',
		unitLabel: '',
		topic: TOPIC_KEYS[topic],
		topicLabel: topic,
		display: 'shown'
	}) as unknown as PickableMetric;

function workspace(selectedFamilyKey: string | null, selectFamily = () => {}) {
	return {
		metrics: [
			metric('food', 'Access to a fresh food market', 'Access to destinations'),
			metric('walk', 'Dense enough for walking')
		],
		selectedFamilyKey,
		selectFamily
	} as unknown as AnalysisWorkspace;
}

test('rows use the short label; the selected one has a check; choosing maps it', async () => {
	const selectFamily = vi.fn();
	const screen = await render(IndicatorList, { workspace: workspace('walk', selectFamily) });
	await expect.element(screen.getByText('Fresh food market')).toBeVisible();
	const selected = screen.getByRole('option', { name: /Dense enough for walking/ });
	expect(selected.element().querySelector('svg')).not.toBeNull();
	await expect.element(selected).toHaveAttribute('aria-checked', 'true');
	await expect
		.element(screen.getByRole('option', { name: /Fresh food market/ }))
		.toHaveAttribute('aria-checked', 'false');
	await screen.getByText('Fresh food market').click();
	expect(selectFamily).toHaveBeenCalledWith('food');
});

test('stale and failed marks are named', async () => {
	const screen = await render(IndicatorList, {
		workspace: workspace(null),
		marks: new Map([
			['food', 'stale'],
			['walk', 'failed']
		] as const)
	});
	await expect.element(screen.getByLabelText('Out of date')).toBeInTheDocument();
	await expect.element(screen.getByLabelText("Couldn't compute")).toBeInTheDocument();
});

test('muted shows no check but still lists the rows', async () => {
	const screen = await render(IndicatorList, { workspace: workspace('walk'), muted: true });
	const row = screen.getByRole('option', { name: /Dense enough for walking/ });
	await expect.element(row).toBeVisible();
	expect(row.element().querySelector('svg')).toBeNull();
	await expect.element(row).toHaveAttribute('aria-checked', 'false');
	await expect.element(screen.getByText('Fresh food market')).toBeVisible();
});
