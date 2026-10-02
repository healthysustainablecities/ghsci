import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import GraduatedLegend from './GraduatedLegend.svelte';
import { choroplethScale, fixedScaleFor, scaleNote } from '#lib/choropleth/index.js';

const RAMP = ['#440154', '#3b518b', '#21918c', '#5ec962', '#fde725'];

test('renders the note under the swatches when the scale cannot separate the data', async () => {
	// Turin's mapped-transit access, to shape: saturated at the ceiling. The legend
	// used to show 0–100 over one flat colour and say nothing about why.
	const values = [...Array(9100).fill(100), ...Array(600).fill(0), ...Array(300).fill(45)];
	const pct = fixedScaleFor('percent_0_100')!;
	const scale = choroplethScale(values, pct.classification, RAMP, pct.domain);
	const screen = await render(GraduatedLegend, {
		scale,
		label: 'Access to public transport (mapped stops)',
		note: `Fixed 0–100 scale · ${scaleNote(scale, values, pct.classification.classes)}`
	});
	// The domain's endpoints, not the data's — and the caveat that says why the map is
	// a near-uniform wash. `scale.test.ts` owns the note's exact wording; this pins
	// that the legend renders it at all.
	await expect.element(screen.getByText('0', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText('100', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText(/^Fixed 0–100 scale ·/)).toBeInTheDocument();
	await expect.element(screen.getByText(/% of cells in one class$/)).toBeInTheDocument();
});

test('omits the note line entirely when there is nothing to caveat', async () => {
	const values = Array.from({ length: 100 }, (_, i) => i + 1);
	const scale = choroplethScale(values, { method: 'quantile', classes: 5 }, RAMP);
	const screen = await render(GraduatedLegend, { scale, label: 'Walkability' });
	await expect.element(screen.getByText('Walkability')).toBeInTheDocument();
	expect(screen.getByText(/in one class/).query()).toBeNull();
});
