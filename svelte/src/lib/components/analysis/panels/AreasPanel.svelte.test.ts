import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import AreasPanel from './AreasPanel.svelte';
import type { AreasController } from '#lib/analysis/areasController.svelte.js';
import type { AreaMeasure, AreaRow } from '#lib/components/analysis/areaModel.js';

const measure: AreaMeasure = {
	key: 'food',
	topic: 'access',
	slug: 'area_pop_food',
	label: 'Food market',
	unit: 'percent_0_100',
	unitLabel: '% with access',
	cityValue: 69.5
};

const row = (name: string, value: number | null, analysedShare = 1): AreaRow => ({
	id: name,
	name,
	value,
	beyond: false,
	people: 1200,
	analysedShare
});

function areas(overrides: Partial<AreasController>): AreasController {
	return {
		measures: [measure],
		measure: null,
		rows: [row('North', null)],
		horizon: null,
		overlap: false,
		addUp: { shortfall: null, areas: 1200, city: 1200 },
		select: () => {},
		csv: () => 'name\n',
		...overrides
	} as AreasController;
}

test('without a measure the list is the areas and their people', async () => {
	const screen = await render(AreasPanel, { areas: areas({}) });

	await expect.element(screen.getByRole('rowheader', { name: 'North' })).toBeVisible();
	await expect.element(screen.getByText('1,200')).toBeVisible();
	await expect.element(screen.getByTestId('areas-city')).not.toBeInTheDocument();
});

test('picking a measure reports it, and the empty choice goes back to the grid', async () => {
	const select = vi.fn();
	const screen = await render(AreasPanel, { areas: areas({ select }) });

	await screen.getByRole('combobox').selectOptions('Food market');
	expect(select).toHaveBeenLastCalledWith('area_pop_food');

	await screen.getByRole('combobox').selectOptions('Show the grid instead');
	expect(select).toHaveBeenLastCalledWith(null);
});

test('with a measure the list reads against the whole city and says what lies outside', async () => {
	const screen = await render(AreasPanel, {
		areas: areas({
			measure,
			rows: [row('North', 74.4), row('Coast', 52.8, 0.2)]
		})
	});

	await expect.element(screen.getByTestId('areas-city').getByText('69.5')).toBeVisible();
	await expect.element(screen.getByText('74.4')).toBeVisible();
	await expect.element(screen.getByText('20% inside the study region')).toBeVisible();
});

test('by walking distance each area reads its walk, and the city none', async () => {
	const screen = await render(AreasPanel, {
		areas: areas({
			measure: { ...measure, cityValue: null },
			horizon: 2000,
			rows: [
				row('Centre', 350),
				row('Hills', 1449),
				{ ...row('Coast', null), beyond: true },
				row('Port', null)
			]
		})
	});

	await expect
		.element(screen.getByRole('columnheader', { name: 'Walking distance', exact: true }))
		.toBeVisible();
	const read = (name: string) => screen.getByRole('row', { name: new RegExp(name) });
	await expect.element(read('Centre').getByRole('cell').first()).toHaveTextContent('350 m');
	await expect.element(read('Hills').getByRole('cell').first()).toHaveTextContent('1.4 km');
	await expect.element(read('Coast').getByRole('cell').first()).toHaveTextContent('More than 2 km');
	await expect.element(read('Port').getByRole('cell').first()).toHaveTextContent('—');
	expect(screen.getByText(/whole city/i).query()).toBeNull();
});

test.each([
	[700, 'More than 700 m'],
	[1250, 'More than 1.25 km']
])('a search of %i m is named as it is, not rounded', async (horizon, text) => {
	const screen = await render(AreasPanel, {
		areas: areas({ measure, horizon, rows: [{ ...row('Coast', null), beyond: true }] })
	});
	await expect.element(screen.getByRole('cell', { name: text, exact: true })).toBeVisible();
});

test('overlapping areas say why the map shows outlines', async () => {
	const screen = await render(AreasPanel, {
		areas: areas({ measure, overlap: true })
	});

	await expect.element(screen.getByTestId('areas-overlap')).toBeVisible();
});

test.each([
	[
		'overlapping areas count shared residents more than once',
		['North', 'South'],
		{ shortfall: 'overlap', areas: 1520000, city: 1250000 },
		"The figures are reported for 2 areas. Their residents number 1,520,000, the city's 1,250,000: the areas overlap, so people in shared parts count in each."
	],
	[
		'areas above the city but not overlapping blame slivers along shared edges',
		['North', 'South'],
		{ shortfall: 'edge_slivers', areas: 1250040, city: 1250000 },
		"The figures are reported for 2 areas. Their residents number 1,250,040, the city's 1,250,000: thin slivers along shared edges count their residents in both areas."
	],
	[
		'areas that leave part of the city out say so',
		['North'],
		{ shortfall: 'partial', areas: 900, city: 1000 },
		"The figures are reported for 1 area. Its residents number 900, the city's 1,000: the area leaves part of the city out."
	],
	[
		'under legacy GHSCI 4.16 the city counts its border cells whole',
		['North', 'South'],
		{ shortfall: 'border_cells_whole', areas: 900, city: 1000 },
		"The figures are reported for 2 areas. Their residents number 900, the city's 1,000: under legacy GHSCI 4.16 the city counts every grid cell that touches it whole, so it includes people the areas leave out."
	]
] as const)('%s', async (_, names, addUp, note) => {
	const screen = await render(AreasPanel, {
		areas: areas({ rows: names.map((name) => row(name, null)), addUp })
	});

	await expect.element(screen.getByTestId('areas-add-up')).toHaveTextContent(note);
});

test('areas that add up to the city need no note', async () => {
	const screen = await render(AreasPanel, { areas: areas({}) });

	await expect.element(screen.getByRole('rowheader', { name: 'North' })).toBeVisible();
	expect(screen.getByTestId('areas-add-up').query()).toBeNull();
});

test('areas whose people are not yet counted say nothing of the city', async () => {
	const screen = await render(AreasPanel, {
		areas: areas({ addUp: { shortfall: null, areas: null, city: null } })
	});

	await expect.element(screen.getByRole('rowheader', { name: 'North' })).toBeVisible();
	expect(screen.getByTestId('areas-add-up').query()).toBeNull();
});
