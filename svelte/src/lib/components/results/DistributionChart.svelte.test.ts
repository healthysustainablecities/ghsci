import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import DistributionChart from './DistributionChart.svelte';
import { choroplethScale } from '$lib/choropleth';
import { paletteRamp } from '$lib/components/explore/palettes';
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
