import { createRawSnippet } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { afterAll, expect, test, vi } from 'vitest';
import { page, userEvent } from 'vitest/browser';
import GraduatedLegend from './GraduatedLegend.svelte';
import {
	choroplethScale,
	fixedScaleFor,
	kilometres,
	kilometresText,
	walkingScale,
	yesNoScale
} from '#lib/choropleth/index.js';

const RAMP = ['#440154', '#3b518b', '#21918c', '#5ec962', '#fde725'];
const NAMED = { title: 'Walkability', fullName: 'Walkability' };
const WALK = {
	title: 'Walking distance (km)',
	fullName: 'Walk to the nearest bar',
	scale: walkingScale(2000),
	format: kilometres,
	formatUnit: kilometresText
};

// One browser context serves every test file, so put the viewport back after.
const DEFAULT_VIEWPORT = [window.innerWidth, window.innerHeight] as const;
afterAll(() => page.viewport(DEFAULT_VIEWPORT[0], DEFAULT_VIEWPORT[1]));

const texts = (screen: { container: Element }, selector: string) =>
	[...screen.container.querySelectorAll(selector)].map((one) => one.textContent!.trim());

test('is a table of its classes: each range, its share of the squares and of the residents', async () => {
	// Turin's mapped-transit access, to shape: saturated at the ceiling, on the
	// fixed 0–100 ruler's five classes.
	const pct = fixedScaleFor('percent_0_100')!;
	const scale = choroplethScale([0, 45, 100], pct.classification, RAMP, pct.domain);
	const screen = await render(GraduatedLegend, {
		scale,
		title: 'Access (%)',
		fullName: 'Access to public transport (mapped stops)',
		classes: {
			breaks: [20, 40, 60, 80],
			cells: [600, 0, 300, 0, 9100],
			population: [400, 0, 1600, 0, 98000]
		}
	});
	const table = screen.getByRole('table', {
		name: 'Access to public transport (mapped stops) by class'
	});
	await expect.element(table).toBeInTheDocument();
	await expect.element(table.getByRole('columnheader').nth(0)).toHaveTextContent('Value');
	await expect.element(table.getByRole('columnheader').nth(1)).toHaveTextContent('Squares');
	await expect.element(table.getByRole('columnheader').nth(2)).toHaveTextContent('Residents');
	// Low to high, as the map's ramp; a share under 1% is not rounded to nothing.
	const rows = table.getByRole('row');
	await expect.element(rows.nth(1)).toHaveAccessibleName('0 to 20 6% <1%');
	await expect.element(rows.nth(2)).toHaveAccessibleName('20 to 40 0% 0%');
	await expect.element(rows.nth(3)).toHaveAccessibleName('40 to 60 3% 2%');
	await expect.element(rows.nth(5)).toHaveAccessibleName('80 to 100 91% 98%');
});

test('says the counts are coming, and shows the ranges meanwhile', async () => {
	const values = Array.from({ length: 100 }, (_, i) => i + 1);
	const scale = choroplethScale(values, { method: 'equal', classes: 3 }, RAMP);
	const screen = await render(GraduatedLegend, {
		scale,
		...NAMED,
		classes: null,
		counting: true
	});
	const table = screen.getByRole('table', { name: 'Walkability by class' });
	await expect.element(table).toHaveAttribute('aria-busy', 'true');
	await expect.element(table.getByRole('rowheader').nth(0)).toHaveAccessibleName('1 to 34');
	await expect.element(table.getByRole('rowheader').nth(2)).toHaveAccessibleName('67 to 100');
	expect(texts(screen, 'thead th')).toEqual(['Value', 'Squares', 'Residents']);
});

test.each([375, 1280])(
	'at %i px the classes start closed, still read as a table',
	async (width) => {
		await page.viewport(width, 740);
		const values = Array.from({ length: 100 }, (_, i) => i + 1);
		const scale = choroplethScale(values, { method: 'equal', classes: 3 }, RAMP);
		const notes = ['Uncoloured squares have no street points to measure from.'];
		const screen = await render(GraduatedLegend, {
			scale,
			title: 'Walkability (score)',
			fullName: 'Walkability',
			notes
		});
		const button = screen.getByRole('button', { name: 'Classes' });
		await expect.element(button).toHaveAttribute('aria-expanded', 'false');
		const table = screen.getByRole('table', { name: 'Walkability by class' });
		await expect.element(table.getByRole('rowheader').nth(1)).toHaveAccessibleName('34 to 67');
		expect(table.element().closest('.sr-only')).not.toBeNull();
		expect(screen.getByText(notes[0]).query()).toBeNull();

		// A word under the ramp, not an icon beside the title.
		expect(button.element().textContent!.trim()).toBe('Classes');
		expect(button.element().getBoundingClientRect().top).toBeGreaterThanOrEqual(
			screen.getByTestId('legend-bar').element().getBoundingClientRect().bottom
		);

		await button.click();
		await expect.element(button).toHaveAttribute('aria-expanded', 'true');
		expect(table.element().closest('.sr-only')).toBeNull();
		await expect.element(screen.getByText(notes[0])).toBeVisible();
		// The title says the name already.
		expect(screen.getByText('Walkability', { exact: true }).query()).toBeNull();
		// The bar stays.
		expect(texts(screen, '[data-legend-limit]')).toEqual(['1', '34', '67', '100']);

		await screen.getByRole('button', { name: 'Classes' }).click();
		expect(screen.getByText(notes[0]).query()).toBeNull();
	}
);

test('a walking distance: its limits in km, the rest beyond the last, and both shares', async () => {
	const tally = {
		breaks: WALK.scale.breaks,
		cells: [29, 29, 23, 8, 3, 8],
		population: [45, 23, 21, 7, 2, 2]
	};
	const screen = await render(GraduatedLegend, { ...WALK, classes: tally });
	await expect.element(screen.getByText(WALK.title)).toBeVisible();
	expect(texts(screen, '[data-legend-limit]')).toEqual(['0', '0.25', '0.5', '1', '1.5', '2', '>2']);
	expect(screen.getByText(WALK.fullName).query()).toBeNull();

	await screen.getByRole('button', { name: 'Classes' }).click();
	await expect.element(screen.getByText(WALK.fullName)).toBeVisible();
	expect(texts(screen, 'tbody th [aria-hidden]:not(:empty)')).toEqual([
		'0–0.25 km',
		'0.25–0.5 km',
		'0.5–1 km',
		'1–1.5 km',
		'1.5–2 km',
		'>2 km'
	]);
	const rows = screen.getByRole('row');
	await expect.element(rows.nth(1)).toHaveAccessibleName('0 to 0.25 km 29% 45%');
	await expect.element(rows.nth(6)).toHaveAccessibleName('2 km or more 8% 2%');
});

test('areas are counted, not shared out', async () => {
	const screen = await render(GraduatedLegend, {
		...WALK,
		countLabel: 'Areas',
		classes: { breaks: WALK.scale.breaks, cells: [3, 1, 0, 0, 0, 0], population: null }
	});
	await expect.element(screen.getByRole('row').nth(1)).toHaveAccessibleName('0 to 0.25 km 3');
	// Nor the residents', where they are not known.
	expect(texts(screen, 'thead th')).toEqual(['Value', 'Areas']);
});

test('counts that cannot be had leave the ranges readable, not a table busy for good', async () => {
	const values = Array.from({ length: 100 }, (_, i) => i + 1);
	const scale = choroplethScale(values, { method: 'equal', classes: 3 }, RAMP);
	const screen = await render(GraduatedLegend, { scale, ...NAMED, classes: null });
	const table = screen.getByRole('table', { name: 'Walkability by class' });
	await expect.element(table).toHaveAttribute('aria-busy', 'false');
	await expect.element(table.getByRole('row').nth(1)).toHaveAccessibleName('1 to 34');
	// No column stands empty.
	expect(texts(screen, 'thead th')).toEqual(['Value']);
});

test('the eye toggles the layer and says which way it goes', async () => {
	const values = Array.from({ length: 100 }, (_, i) => i + 1);
	const scale = choroplethScale(values, { method: 'quantile', classes: 5 }, RAMP);
	const onToggleVisible = vi.fn();
	const screen = await render(GraduatedLegend, {
		scale,
		...NAMED,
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

test('closed: name, info, eye and opacity icons, Classes in words; no definition text', async () => {
	const screen = await render(GraduatedLegend, {
		scale: scaleOf(),
		...NAMED,
		about: ABOUT,
		onToggleVisible: () => {},
		opacity: 0.8,
		onOpacity: () => {}
	});
	await expect.element(screen.getByText('Walkability', { exact: true })).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'About Walkability' })).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Hide indicator layer' })).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Layer opacity' })).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Classes' })).toBeVisible();
	const icons = screen
		.getByRole('button')
		.elements()
		.filter((one) => !one.textContent!.trim());
	expect(icons).toHaveLength(3);
	await expect.element(screen.getByText('Measures walkability.')).not.toBeInTheDocument();
});

test('the opacity button opens a slider that reports its changes', async () => {
	const onOpacity = vi.fn();
	const screen = await render(GraduatedLegend, {
		scale: scaleOf(),
		...NAMED,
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
		...NAMED,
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
	const screen = await render(GraduatedLegend, { scale, ...NAMED, classes: null });
	const names = screen.getByRole('table', { name: 'Walkability by class' }).getByRole('rowheader');
	await expect.element(names.nth(0)).toHaveAccessibleName('Under -3.6');
	await expect.element(names.nth(2)).toHaveAccessibleName('-1.2 to 1.2');
	await expect.element(names.nth(4)).toHaveAccessibleName('3.6 or more');

	expect(texts(screen, '[data-legend-limit]')).toEqual(['<-3.6', '-1.2', '1.2', '>3.6']);
});

test('marks a benchmark where it falls among the classes, and names it', async () => {
	const values = Array.from({ length: 101 }, (_, i) => i);
	const scale = choroplethScale(values, { method: 'quantile', classes: 5 }, RAMP);
	const screen = await render(GraduatedLegend, { scale, ...NAMED, benchmark: 50 });
	await expect.element(screen.getByText('Benchmark 50')).toBeVisible();
	// Halfway into the third of five classes.
	const mark = screen.getByTestId('legend-benchmark').element() as HTMLElement;
	expect(parseFloat(mark.style.left)).toBeCloseTo(50, 0);
	// Named next to the bar: Classes then sits on the table it opens.
	const named = screen.getByText('Benchmark 50').element();
	const classes = screen.getByRole('button', { name: 'Classes' }).element();
	expect(named.compareDocumentPosition(classes) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

const RULE = /^\s*Classes:/;

test('says how the classes were cut: equal steps, or equal counts', async () => {
	const pct = fixedScaleFor('percent')!;
	const equal = await render(GraduatedLegend, {
		scale: choroplethScale([], pct.classification, RAMP, pct.domain),
		...NAMED
	});
	await expect.element(equal.getByText('Classes: equal steps of 20.')).toBeVisible();
	await equal.unmount();

	const values = Array.from({ length: 100 }, (_, i) => i + 1);
	const counts = await render(GraduatedLegend, {
		scale: choroplethScale(values, { method: 'quantile', classes: 5 }, RAMP),
		...NAMED
	});
	await expect
		.element(counts.getByText('Classes: the same number of squares in each.'))
		.toBeVisible();
});

test('writes a long step in full', async () => {
	const scale = choroplethScale([0, 6250], { method: 'equal', classes: 5 }, RAMP);
	const screen = await render(GraduatedLegend, { ...NAMED, scale });
	await expect.element(screen.getByText('Classes: equal steps of 1,250.')).toBeVisible();
});

test('says nothing of a walk, whose classes are set distances', async () => {
	const screen = await render(GraduatedLegend, WALK);
	await expect.element(screen.getByTestId('legend-bar')).toBeInTheDocument();
	await expect.element(screen.getByText(RULE)).not.toBeInTheDocument();
});

test('a map of yes and no has its two rows, both where none is yes, and no bar', async () => {
	const screen = await render(GraduatedLegend, {
		scale: yesNoScale(() => RAMP, { yes: 'Most vulnerable', no: 'Other areas' }),
		...NAMED,
		classes: { breaks: [50], cells: [8, 0], population: [90, 0] }
	});
	const rows = screen.getByRole('table', { name: 'Walkability by class' }).getByRole('row');
	expect(texts(screen, 'thead th')).toEqual(['Area', 'Squares', 'Residents']);
	await expect.element(rows.nth(1)).toHaveAccessibleName('Most vulnerable 0% 0%');
	await expect.element(rows.nth(2)).toHaveAccessibleName('Other areas 100% 100%');
	expect(screen.container.querySelector('[data-testid="legend-bar"]')).toBeNull();
	expect(screen.container.querySelector('.sr-only table')).toBeNull();
	expect(screen.container.textContent).not.toContain('Classes:');
	expect(screen.getByRole('button', { name: 'Show classes' }).query()).toBeNull();
});

test('a map of yes and no without words of its own says Yes and No', async () => {
	const screen = await render(GraduatedLegend, { scale: yesNoScale(() => RAMP, {}), ...NAMED });
	expect(texts(screen, 'tbody th')).toEqual(['Yes', 'No']);
});

test('names the grid a map is measured on, without being opened', async () => {
	const gridNote =
		'Measured on the grid of the method: neighbouring map squares can share a value.';
	const scale = walkingScale(2000);
	const screen = await render(GraduatedLegend, { ...NAMED, scale, gridNote });
	await expect.element(screen.getByText(gridNote)).toBeVisible();
});

const PHONE = {
	about: ABOUT,
	opacity: 0.8,
	gridNote: 'Measured on the grid of the method.',
	reference: 'Whole city: 50',
	benchmark: 50
};

test('a phone’s sheet: the colour key alone, and Details opens the rest under it', async () => {
	const [onOpacity, onToggleVisible, onExpanded] = [vi.fn(), vi.fn(), vi.fn()];
	const lead = createRawSnippet(() => ({ render: () => '<p>Half of residents.</p>' }));
	const given = { scale: scaleOf(), ...NAMED, ...PHONE, layout: 'sheet' as const, lead };
	const screen = await render(GraduatedLegend, {
		...given,
		onOpacity,
		onToggleVisible,
		onExpanded
	});
	await expect.element(screen.getByText('Walkability', { exact: true })).toBeVisible();
	expect(texts(screen, '[data-legend-limit]').length).toBeGreaterThan(2);
	expect(texts(screen, 'button')).toEqual(['Details']);
	const rest = [
		'Half of residents.',
		RULE,
		PHONE.gridNote,
		PHONE.reference,
		/^Benchmark/,
		/^Unit x/
	];
	for (const text of rest) expect(screen.getByText(text).query()).toBeNull();
	// Closed, a screen reader still reads the classes.
	const table = screen.getByRole('table', { name: 'Walkability by class' });
	expect(table.element().closest('.sr-only')).not.toBeNull();

	const details = screen.getByRole('button', { name: 'Details' });
	await expect.element(details).toHaveAttribute('aria-expanded', 'false');
	await details.click();
	expect(onExpanded).toHaveBeenCalledExactlyOnceWith(true);
	const close = screen.getByRole('button', { name: 'Close' });
	await expect.element(close).toHaveAttribute('aria-expanded', 'true');
	for (const text of rest) await expect.element(screen.getByText(text)).toBeVisible();
	expect(table.element().closest('.sr-only')).toBeNull();
	await expect.element(screen.getByRole('slider', { name: 'Layer opacity' })).toBeInTheDocument();
	const shown = screen.getByRole('switch', { name: 'Show on the map' });
	await expect.element(shown).toBeChecked();
	await shown.click();
	expect(onToggleVisible).toHaveBeenCalledOnce();

	await close.click();
	expect(onExpanded).toHaveBeenLastCalledWith(false);
	expect(screen.getByText(RULE).query()).toBeNull();
});

test('a phone’s row: the title, the bar and its two end limits; it opens the whole legend', async () => {
	const screen = await render(GraduatedLegend, { ...WALK, about: ABOUT, layout: 'row' });
	const row = screen.getByRole('button', { name: WALK.title });
	await expect.element(row).toHaveAttribute('aria-expanded', 'false');
	expect(row.element().textContent!.replace(/\s+/g, ' ').trim()).toBe(`${WALK.title} 0 >2`);
	expect(texts(screen, '[data-legend-limit]')).toEqual([]);
	const table = screen.getByRole('table', { name: 'Walk to the nearest bar by class' });
	expect(table.element().closest('.sr-only')).not.toBeNull();

	await row.click();
	await expect.element(row).toHaveAttribute('aria-expanded', 'true');
	expect(texts(screen, '[data-legend-limit]')).toEqual(['0', '0.25', '0.5', '1', '1.5', '2', '>2']);
	expect(table.element().closest('.sr-only')).toBeNull();
	await expect.element(screen.getByText(ABOUT.summary)).toBeVisible();
	// It cannot switch a layer it was given no say over.
	expect(screen.getByRole('switch').query()).toBeNull();
});

test('a map of yes and no keeps its two words as the key on a phone', async () => {
	const scale = yesNoScale(() => RAMP, { yes: 'Most vulnerable', no: 'Other areas' });
	const screen = await render(GraduatedLegend, { scale, ...NAMED, layout: 'sheet' });
	expect(texts(screen, 'span.truncate')).toEqual(['Most vulnerable', 'Other areas']);
	const table = screen.getByRole('table', { name: 'Walkability by class' });
	expect(table.element().closest('.sr-only')).not.toBeNull();
	await screen.getByRole('button', { name: 'Details' }).click();
	expect(table.element().closest('.sr-only')).toBeNull();
	await screen.rerender({ layout: 'row' });
	expect(texts(screen, 'button')[0].replace(/\s+/g, ' ')).toBe(
		'Walkability Other areas Most vulnerable'
	);
});
