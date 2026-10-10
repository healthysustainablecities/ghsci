import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import GraduatedLegend from './GraduatedLegend.svelte';
import { choroplethScale, fixedScaleFor } from '#lib/choropleth/index.js';

const RAMP = ['#440154', '#3b518b', '#21918c', '#5ec962', '#fde725'];

test('shows the label and the ends of the ruler, and nothing under them', async () => {
	// Turin's mapped-transit access, to shape: saturated at the ceiling. The fixed
	// domain's endpoints, not the data's.
	const values = [...Array(9100).fill(100), ...Array(600).fill(0), ...Array(300).fill(45)];
	const pct = fixedScaleFor('percent_0_100')!;
	const scale = choroplethScale(values, pct.classification, RAMP, pct.domain);
	const screen = await render(GraduatedLegend, {
		scale,
		label: 'Access to public transport (mapped stops)'
	});
	await expect.element(screen.getByText('Access to public transport (mapped stops)')).toBeVisible();
	await expect.element(screen.getByText('0', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText('100', { exact: true })).toBeInTheDocument();
	expect(screen.getByText(/scale|class|overview/i).query()).toBeNull();
});

test('the eye toggles the layer and says which way it goes', async () => {
	const values = Array.from({ length: 100 }, (_, i) => i + 1);
	const scale = choroplethScale(values, { method: 'quantile', classes: 5 }, RAMP);
	const onToggleVisible = vi.fn();
	const screen = await render(GraduatedLegend, {
		scale,
		label: 'Walkability',
		visible: false,
		onToggleVisible
	});
	await screen.getByRole('button', { name: 'Show indicator layer' }).click();
	expect(onToggleVisible).toHaveBeenCalledOnce();
});
