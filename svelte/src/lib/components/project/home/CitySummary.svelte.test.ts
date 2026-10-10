import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import CitySummary from './CitySummary.svelte';
import { citySections } from './citySummary';
import type { PublishedMetric } from '#lib/api/metrics.js';

const metric = (key: string, topic: string, slug: string, unit: string) =>
	({
		key,
		label: key,
		summary: `What ${key} measures.`,
		unit_label: unit,
		topic_label: topic,
		grains: [
			{
				grain: 'grid_cell',
				slug: `grid_${slug}`,
				label: 'Map grid',
				unit_label: unit,
				basis_note: ''
			},
			{ grain: 'region', slug, label: 'Whole city', unit_label: unit, basis_note: '' }
		]
	}) as PublishedMetric;

const CATALOG = [
	metric('Access to a convenience store', 'Access to destinations', 'pop_conv', '% with access'),
	metric('Access to a fresh food market', 'Access to destinations', 'pop_food', '% with access'),
	metric('City population', 'City profile', 'region_population', 'people')
];

test('sections follow the catalog, City profile first, and only figures that exist', () => {
	const sections = citySections(CATALOG, [
		{ slug: 'pop_conv', value: 78.4, reference: { p25: 40, p50: 61, p75: 80 } },
		{ slug: 'region_population', value: 873_400 }
	]);
	expect(sections.map((s) => s.label)).toEqual(['City profile', 'Access to destinations']);
	expect(sections[1].tiles.map((t) => t.label)).toEqual(['Access to a convenience store']);
	expect(citySections(CATALOG, [])).toEqual([]);
});

test('a tile shows the figure, its unit, and the 25-city median when there is one', async () => {
	const sections = citySections(CATALOG, [
		{ slug: 'pop_conv', value: 78.4, reference: { p25: 40, p50: 61, p75: 80 } },
		{ slug: 'region_population', value: 873_400 }
	]);
	const screen = await render(CitySummary, { sections, computedAt: '2026-10-09T12:00:00Z' });

	await expect.element(screen.getByRole('heading', { name: 'City summary' })).toBeVisible();
	await expect.element(screen.getByText('Computed Oct 9, 2026')).toBeVisible();
	await expect.element(screen.getByText('873,400')).toBeVisible();
	await expect.element(screen.getByText('78.4')).toBeVisible();
	await expect.element(screen.getByText('25-city median 61%')).toBeVisible();
	await expect
		.element(screen.getByRole('img', { name: '78.4%, against a 25-city median of 61%' }))
		.toBeInTheDocument();
	// No reference, no bar: population is not a share.
	expect(screen.getByText(/25-city median/).elements()).toHaveLength(1);
});
