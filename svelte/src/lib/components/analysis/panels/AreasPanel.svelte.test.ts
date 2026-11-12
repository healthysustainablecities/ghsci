import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import AreasPanel from './AreasPanel.svelte';
import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
import type { AreaMeasure, AreaRow } from '#lib/components/analysis/areaModel.js';

const measure: AreaMeasure = {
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
	people: 1200,
	analysedShare
});

function workspace(overrides: Partial<AnalysisWorkspace>): AnalysisWorkspace {
	return {
		areaMeasures: [measure],
		areaMeasure: null,
		areaRows: [row('North', null)],
		areasOverlap: false,
		areasAddUp: { shortfall: null, areas: 1200, city: 1200 },
		selectAreaMeasure: () => {},
		areaCsv: () => 'name\n',
		...overrides
	} as AnalysisWorkspace;
}

test('without a measure the list is the areas and their people', async () => {
	const screen = await render(AreasPanel, { workspace: workspace({}) });

	await expect.element(screen.getByRole('rowheader', { name: 'North' })).toBeVisible();
	await expect.element(screen.getByText('1,200')).toBeVisible();
	await expect.element(screen.getByTestId('areas-city')).not.toBeInTheDocument();
});

test('picking a measure reports it, and the empty choice goes back to the grid', async () => {
	const selectAreaMeasure = vi.fn();
	const screen = await render(AreasPanel, { workspace: workspace({ selectAreaMeasure }) });

	await screen.getByRole('combobox').selectOptions('Food market');
	expect(selectAreaMeasure).toHaveBeenLastCalledWith('area_pop_food');

	await screen.getByRole('combobox').selectOptions('Show the grid instead');
	expect(selectAreaMeasure).toHaveBeenLastCalledWith(null);
});

test('with a measure the list reads against the whole city and says what lies outside', async () => {
	const screen = await render(AreasPanel, {
		workspace: workspace({
			areaMeasure: measure,
			areaRows: [row('North', 74.4), row('Coast', 52.8, 0.2)]
		})
	});

	await expect.element(screen.getByTestId('areas-city').getByText('69.5')).toBeVisible();
	await expect.element(screen.getByText('74.4')).toBeVisible();
	await expect.element(screen.getByText('20% inside the study region')).toBeVisible();
});

test('overlapping areas say why the map shows outlines', async () => {
	const screen = await render(AreasPanel, {
		workspace: workspace({ areaMeasure: measure, areasOverlap: true })
	});

	await expect.element(screen.getByTestId('areas-overlap')).toBeVisible();
});

test('areas that overlap say their residents count more than once', async () => {
	const screen = await render(AreasPanel, {
		workspace: workspace({
			areaRows: [row('North', null), row('South', null)],
			areasAddUp: { shortfall: 'overlap', areas: 1520000, city: 1250000 }
		})
	});

	await expect
		.element(screen.getByTestId('areas-add-up'))
		.toHaveTextContent(
			"The figures are reported for 2 areas. Their residents number 1,520,000, the city's 1,250,000: the areas overlap, so people in shared parts count in each."
		);
});

test('areas above the city but not overlapping blame slivers along shared edges', async () => {
	const screen = await render(AreasPanel, {
		workspace: workspace({
			areaRows: [row('North', null), row('South', null)],
			areasAddUp: { shortfall: 'edge_slivers', areas: 1250040, city: 1250000 }
		})
	});

	await expect
		.element(screen.getByTestId('areas-add-up'))
		.toHaveTextContent(
			"The figures are reported for 2 areas. Their residents number 1,250,040, the city's 1,250,000: thin slivers along shared edges count their residents in both areas."
		);
});

test('areas that leave part of the city out say so', async () => {
	const screen = await render(AreasPanel, {
		workspace: workspace({
			areasAddUp: { shortfall: 'partial', areas: 900, city: 1000 }
		})
	});

	await expect
		.element(screen.getByTestId('areas-add-up'))
		.toHaveTextContent(
			"The figures are reported for 1 area. Its residents number 900, the city's 1,000: the area leaves part of the city out."
		);
});

test('under legacy GHSCI 4.16 the city counts its border cells whole', async () => {
	const screen = await render(AreasPanel, {
		workspace: workspace({
			areaRows: [row('North', null), row('South', null)],
			areasAddUp: { shortfall: 'border_cells_whole', areas: 900, city: 1000 }
		})
	});

	await expect
		.element(screen.getByTestId('areas-add-up'))
		.toHaveTextContent(
			"The figures are reported for 2 areas. Their residents number 900, the city's 1,000: under legacy GHSCI 4.16 the city counts every grid cell that touches it whole, so it includes people the areas leave out."
		);
});

test('areas that add up to the city need no note', async () => {
	const screen = await render(AreasPanel, { workspace: workspace({}) });

	await expect.element(screen.getByRole('rowheader', { name: 'North' })).toBeVisible();
	expect(screen.getByTestId('areas-add-up').query()).toBeNull();
});

test('areas whose people are not yet counted say nothing of the city', async () => {
	const screen = await render(AreasPanel, {
		workspace: workspace({ areasAddUp: { shortfall: null, areas: null, city: null } })
	});

	await expect.element(screen.getByRole('rowheader', { name: 'North' })).toBeVisible();
	expect(screen.getByTestId('areas-add-up').query()).toBeNull();
});
