import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import { userEvent } from 'vitest/browser';
import DistributionChart from './DistributionChart.svelte';
import { choroplethScale } from '$lib/choropleth';
import { paletteRamp } from '$lib/components/layers/palettes';
import { ResultsSelection } from '$lib/stores/resultsSelection.svelte';

// A sample_point metric carries one value per point, and real projects have a lot
// of points — Mexicali has 243,179. `Math.min(...values)` pushes one ARGUMENT per
// value onto the call stack, so the domain computation threw
// `RangeError: Maximum call stack size exceeded` above roughly 120k. It did not
// degrade to an empty chart: the throw came from a $derived during render, so
// selecting any large sample_point metric unmounted the whole Analysis workspace,
// map and legend with it.
//
// The size here is what makes this a test rather than decoration — a few hundred
// values pass either way. Deterministic (no RNG) so a failure is reproducible.
const HUGE = 200_000;
const values = Array.from({ length: HUGE }, (_, i) => 100 + (i % 977) / 7);

test('renders a distribution for a sample-point-sized value array', async () => {
	// A real container width: `bars` short-circuits on a zero-width chart, which
	// would skip the domain computation and let the defect through unseen.
	document.body.style.width = '640px';

	const scale = choroplethScale(values, { method: 'quantile', classes: 5 }, paletteRamp('viridis'));
	const screen = render(DistributionChart, {
		values,
		scale,
		selection: new ResultsSelection()
	});

	await expect.element(screen.getByRole('img', { name: 'Value distribution' })).toBeInTheDocument();
	expect(screen.getByText('No distribution to show.').query()).toBeNull();
});

// Bimodal at the bounds is what a real walk-access indicator looks like: 100 for
// every cell inside the walk isochrone. That shape is the point of the fixture —
// a uniform sample never lands enough mass on `domain[1]` to expose the bin bug.
// The mechanism is documented at the `bars` derived in the component.
test('mass at the domain maximum gets a full-width bar, not a hairline', async () => {
	document.body.style.width = '640px';

	const bimodal = [
		...Array(800).fill(0),
		...Array.from({ length: 60 }, (_, i) => (i % 99) + 1),
		...Array(300).fill(100)
	];
	const scale = choroplethScale(
		bimodal,
		{ method: 'quantile', classes: 5 },
		paletteRamp('viridis')
	);
	const screen = render(DistributionChart, {
		values: bimodal,
		scale,
		selection: new ResultsSelection()
	});

	await expect.element(screen.getByRole('img', { name: 'Value distribution' })).toBeInTheDocument();

	const bars = Array.from(
		screen.container.querySelectorAll<SVGRectElement>('[data-testid="bar"]')
	).map((r) => Number(r.getAttribute('width')));

	// `every` passes vacuously on an empty array, so the count guard carries weight.
	expect(bars.length).toBeGreaterThan(1);
	// The 0.5px floor in the bar template is what a zero-width bin collapses to.
	expect(bars.every((w) => w > 1)).toBe(true);
});

test('offers keyboard filtering and a screen-reader data table', async () => {
	document.body.style.width = '640px';
	const selection = new ResultsSelection();
	const scale = choroplethScale(
		[0, 10, 20, 30],
		{ method: 'equal', classes: 4 },
		paletteRamp('viridis')
	);
	const screen = render(DistributionChart, { values: [0, 10, 20, 30], scale, selection, bins: 4 });

	const filter = screen.getByRole('slider', { name: 'Filter the map by value range' });
	await expect.element(filter).toBeInTheDocument();
	await expect
		.element(screen.getByRole('table', { name: 'Value distribution data' }))
		.toBeInTheDocument();
	await filter.click();
	await userEvent.keyboard('{ArrowRight}');
	expect(selection.brushedRange).not.toBeNull();
	await userEvent.keyboard('{Escape}');
	expect(selection.brushedRange).toBeNull();
});
