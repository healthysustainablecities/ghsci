import { render } from 'vitest-browser-svelte';
import { afterAll, beforeEach, expect, test, vi } from 'vitest';
import { page, userEvent } from 'vitest/browser';
import GraduatedLegend from './GraduatedLegend.svelte';
import { choroplethScale, fixedScaleFor } from '#lib/choropleth/index.js';

const RAMP = ['#440154', '#3b518b', '#21918c', '#5ec962', '#fde725'];

// One browser context serves every test file, so put the viewport back after.
const DEFAULT_VIEWPORT = [window.innerWidth, window.innerHeight] as const;
afterAll(() => page.viewport(DEFAULT_VIEWPORT[0], DEFAULT_VIEWPORT[1]));
// The analysis page's desktop width: the classes start unfolded.
beforeEach(() => page.viewport(1280, 800));

test('is a table of its classes: each range, its cells and its share of the people', async () => {
	// Turin's mapped-transit access, to shape: saturated at the ceiling, on the
	// fixed 0–100 ruler's five classes.
	const pct = fixedScaleFor('percent_0_100')!;
	const scale = choroplethScale([0, 45, 100], pct.classification, RAMP, pct.domain);
	const screen = await render(GraduatedLegend, {
		scale,
		label: 'Access to public transport (mapped stops)',
		classes: {
			breaks: [20, 40, 60, 80],
			cells: [600, 0, 300, 0, 9100],
			population: [400, 0, 1600, 0, 98000]
		}
	});
	const table = screen.getByRole('table', {
		name: 'Access to public transport (mapped stops) by class'
	});
	await expect.element(table).toBeVisible();
	await expect.element(table.getByRole('columnheader').nth(0)).toHaveTextContent('Value');
	await expect.element(table.getByRole('columnheader').nth(1)).toHaveTextContent('Cells');
	await expect.element(table.getByRole('columnheader').nth(2)).toHaveTextContent('People');
	// Low to high, as the map's ramp; a share under 1% is not rounded to nothing.
	const rows = table.getByRole('row');
	await expect.element(rows.nth(1)).toHaveAccessibleName('0 to 20 600 <1%');
	await expect.element(rows.nth(2)).toHaveAccessibleName('20 to 40 0 0%');
	await expect.element(rows.nth(3)).toHaveAccessibleName('40 to 60 300 2%');
	await expect.element(rows.nth(5)).toHaveAccessibleName('80 to 100 9.1k 98%');
});

test('says the counts are coming, and shows the ranges meanwhile', async () => {
	const values = Array.from({ length: 100 }, (_, i) => i + 1);
	const scale = choroplethScale(values, { method: 'equal', classes: 3 }, RAMP);
	const screen = await render(GraduatedLegend, {
		scale,
		label: 'Walkability',
		classes: null,
		counting: true
	});
	const table = screen.getByRole('table', { name: 'Walkability by class' });
	await expect.element(table).toHaveAttribute('aria-busy', 'true');
	await expect.element(table.getByRole('rowheader').nth(0)).toHaveAccessibleName('1 to 34');
	await expect.element(table.getByRole('rowheader').nth(2)).toHaveAccessibleName('67 to 100');
});

test('on a phone the classes start folded into the colour strip, still read as a table', async () => {
	await page.viewport(375, 740);
	const values = Array.from({ length: 100 }, (_, i) => i + 1);
	const scale = choroplethScale(values, { method: 'equal', classes: 3 }, RAMP);
	const screen = await render(GraduatedLegend, { scale, label: 'Walkability', classes: null });
	const unfold = screen.getByRole('button', { name: 'Show classes' });
	await expect.element(unfold).toHaveAttribute('aria-expanded', 'false');
	// The ends of the ruler show; the rows are the screen reader's.
	await expect.element(screen.getByText('100', { exact: true })).toBeVisible();
	const table = screen.getByRole('table', { name: 'Walkability by class' });
	await expect.element(table.getByRole('rowheader').nth(1)).toHaveAccessibleName('34 to 67');

	await unfold.click();
	await expect
		.element(screen.getByRole('button', { name: 'Hide classes' }))
		.toHaveAttribute('aria-expanded', 'true');
	await expect.element(screen.getByText('100', { exact: true })).not.toBeInTheDocument();
});

test('counts that cannot be had leave the ranges readable, not a table busy for good', async () => {
	const values = Array.from({ length: 100 }, (_, i) => i + 1);
	const scale = choroplethScale(values, { method: 'equal', classes: 3 }, RAMP);
	const screen = await render(GraduatedLegend, { scale, label: 'Walkability', classes: null });
	const table = screen.getByRole('table', { name: 'Walkability by class' });
	await expect.element(table).toHaveAttribute('aria-busy', 'false');
	await expect.element(table.getByRole('row').nth(1)).toHaveAccessibleName('1 to 34');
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

const scaleOf = () =>
	choroplethScale(
		Array.from({ length: 100 }, (_, i) => i + 1),
		{ method: 'quantile', classes: 5 },
		RAMP
	);
const ABOUT = { summary: 'Measures walkability.', detail: 'Unit x.', basis: 'Basis y.' };

test('collapsed legend: name, info, eye, opacity, expand; no definition text', async () => {
	const screen = await render(GraduatedLegend, {
		scale: scaleOf(),
		label: 'Walkability',
		about: ABOUT,
		onToggleVisible: () => {},
		opacity: 0.8,
		onOpacity: () => {},
		collapsed: true
	});
	await expect.element(screen.getByText('Walkability', { exact: true })).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'About Walkability' })).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Hide indicator layer' })).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Layer opacity' })).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Show classes' })).toBeVisible();
	await expect.element(screen.getByText('Measures walkability.')).not.toBeInTheDocument();
});

test('the opacity button opens a slider that reports its changes', async () => {
	const onOpacity = vi.fn();
	const screen = await render(GraduatedLegend, {
		scale: scaleOf(),
		label: 'Walkability',
		opacity: 0.8,
		onOpacity
	});
	await screen.getByRole('button', { name: 'Layer opacity' }).click();
	const slider = screen.getByRole('slider', { name: 'Layer opacity' });
	await expect.element(slider).toBeInTheDocument();
	(slider.element() as HTMLElement).focus();
	await userEvent.keyboard('{ArrowLeft}');
	expect(onOpacity).toHaveBeenCalledWith(0.79);
});

test('stale marks the legend and explains itself inside the info popover', async () => {
	const screen = await render(GraduatedLegend, {
		scale: scaleOf(),
		label: 'Walkability',
		about: ABOUT,
		stale: true
	});
	await expect.element(screen.getByLabelText('Out of date')).toBeInTheDocument();
	await screen.getByRole('button', { name: 'About Walkability' }).click();
	await expect
		.element(screen.getByText(/these values are from before the last settings change/))
		.toBeVisible();
});

test('a score that can pass its limits says so at both ends', async () => {
	const { domain, classification, ends } = fixedScaleFor(null, [-6, 6])!;
	const scale = { ...choroplethScale([0.5, 8], classification, RAMP, domain), ...ends };
	const screen = await render(GraduatedLegend, { scale, label: 'Walkability', classes: null });
	const names = screen.getByRole('table', { name: 'Walkability by class' }).getByRole('rowheader');
	await expect.element(names.nth(0)).toHaveAccessibleName('Under -3.6');
	await expect.element(names.nth(2)).toHaveAccessibleName('-1.2 to 1.2');
	await expect.element(names.nth(4)).toHaveAccessibleName('3.6 or more');

	await screen.getByRole('button', { name: 'Hide classes' }).click();
	const strip = screen.getByTestId('legend-ends');
	await expect.element(strip).toHaveTextContent('Under -3.6 3.6 or more');
});

test('marks a benchmark where it falls among the classes, and names it', async () => {
	const values = Array.from({ length: 101 }, (_, i) => i);
	const scale = choroplethScale(values, { method: 'quantile', classes: 5 }, RAMP);
	const screen = await render(GraduatedLegend, { scale, benchmark: 50, collapsed: true });
	await expect.element(screen.getByText('Benchmark 50')).toBeVisible();
	// Halfway into the third of five classes.
	const mark = screen.getByTestId('legend-benchmark').element() as HTMLElement;
	expect(parseFloat(mark.style.marginLeft)).toBeCloseTo(50, 0);
});
