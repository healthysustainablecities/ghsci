import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Controllable GET/PUT (hoisted so the mock factory can see them). PUT backs the
// draft autosave; GET serves the indicator catalog.
const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, PUT: put, POST: vi.fn().mockResolvedValue({ error: undefined }) }
}));

import Harness from './SettingsIndicatorsTestHarness.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

type Item = {
	slug: string;
	name: string;
	category: string | null;
	result_grain: string;
	unit: string | null;
	computed: boolean;
	result_set_id: string | null;
	completed_at: string | null;
	network_mode: string | null;
	parameters_schema: Record<string, unknown>;
};

// A single parametrised indicator (the unified catalog has no legacy twins).
function items(): Item[] {
	const schema = {
		properties: {
			accessibility_distance_m: { type: 'number', default: 500, description: 'Max distance' }
		}
	};
	return [
		{
			slug: 'sp_access_market_score',
			name: 'Market access',
			category: 'access',
			result_grain: 'sample_point',
			unit: 'score_0_1',
			computed: false,
			result_set_id: null,
			completed_at: null,
			network_mode: null,
			parameters_schema: schema
		}
	];
}

type Metric = {
	key: string;
	label: string;
	topic: string;
	topic_label: string;
	display: 'shown' | 'hidden' | 'off';
	default_display: 'shown' | 'hidden';
	needed_by: string[];
	off_reason: string[];
};

const metric = (partial: Partial<Metric> & { key: string; label: string }): Metric => ({
	topic: 'walkability',
	topic_label: 'Walkability',
	display: 'shown',
	default_display: 'shown',
	needed_by: [],
	off_reason: [],
	...partial
});

const METRICS: Metric[] = [
	metric({
		key: 'sp_daily_living_score',
		label: 'Daily living amenities nearby',
		topic: 'access',
		topic_label: 'Access to destinations',
		needed_by: ['sp_walkability_index']
	}),
	metric({ key: 'sp_walkability_index', label: 'Walkability' }),
	metric({
		key: 'all_cities_walkability',
		label: 'Walkability relative to 25 cities',
		display: 'hidden',
		default_display: 'hidden'
	})
];

function wireGet(list: Item[], metrics: Metric[] = METRICS) {
	get.mockImplementation((path: string) => {
		if (path === '/api/v1/projects/{project_id}/metrics')
			return Promise.resolve({
				data: { items: metrics.map((m) => ({ summary: '', unit_label: '', grains: [], ...m })) },
				error: undefined
			});
		if (path.endsWith('/indicators'))
			return Promise.resolve({
				data: { items: list, ingested: true, network_mode: 'walking' },
				error: undefined
			});
		// The topic headings come from the server, in the reader's language.
		if (path.endsWith('/catalog/enums'))
			return Promise.resolve({
				data: { topics: [{ key: 'access', label: 'Access to destinations' }] },
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});
}

beforeEach(() => {
	get.mockReset();
	put.mockReset();
	put.mockResolvedValue({ error: undefined });
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, indicators: { overrides: {}, display: {} } };
});

test('expanding a row reveals its parameter form; editing a number writes an override', async () => {
	wireGet(items());
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('Market access')).toBeInTheDocument();
	// The parameter form is hidden until the row is expanded.
	expect(screen.getByText('accessibility_distance_m').query()).toBeNull();
	await screen.getByRole('button', { name: /market access/i }).click();
	await expect.element(screen.getByText('accessibility_distance_m')).toBeInTheDocument();
	await screen.getByLabelText('accessibility_distance_m').fill('750');
	await expect
		.poll(
			() =>
				projectStore.config.indicators?.overrides['sp_access_market_score']
					?.accessibility_distance_m
		)
		.toBe(750);
});

test('Show off on a shown metric stores hidden; back on removes the choice', async () => {
	wireGet(items());
	const screen = await render(Harness, { client: new QueryClient() });
	const show = screen.getByRole('switch', { name: 'Show Walkability', exact: true });
	await expect.element(show).toBeChecked();
	await show.click();
	await expect
		.poll(() => projectStore.config.indicators?.display)
		.toEqual({ sp_walkability_index: 'hidden' });
	await show.click();
	await expect.poll(() => projectStore.config.indicators?.display).toEqual({});
	// A hidden-by-default metric reads off and stores shown.
	const z = screen.getByRole('switch', { name: 'Show Walkability relative to 25 cities' });
	await expect.element(z).not.toBeChecked();
	await z.click();
	await expect
		.poll(() => projectStore.config.indicators?.display)
		.toEqual({ all_cities_walkability: 'shown' });
});

test('Compute off stores off, turns Show off and warns who needs it', async () => {
	wireGet(items());
	const screen = await render(Harness, { client: new QueryClient() });
	await screen.getByRole('switch', { name: 'Compute Daily living amenities nearby' }).click();
	await expect
		.poll(() => projectStore.config.indicators?.display)
		.toEqual({ sp_daily_living_score: 'off' });
	const show = screen.getByRole('switch', { name: 'Show Daily living amenities nearby' });
	await expect.element(show).not.toBeChecked();
	await expect.element(show).toBeDisabled();
	await expect
		.element(screen.getByText('Walkability needs this. It will be switched off too.'))
		.toBeVisible();
	// Compute back on restores the default.
	await screen.getByRole('switch', { name: 'Compute Daily living amenities nearby' }).click();
	await expect.poll(() => projectStore.config.indicators?.display).toEqual({});
});

test('a metric off because another is off is locked and says why', async () => {
	wireGet(items(), [
		{ ...METRICS[0], display: 'off' },
		{ ...METRICS[1], display: 'off', off_reason: ['sp_daily_living_score'] }
	]);
	const screen = await render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByText('Off because Daily living amenities nearby is off'))
		.toBeVisible();
	await expect
		.element(screen.getByRole('switch', { name: 'Compute Walkability', exact: true }))
		.toBeDisabled();
	await expect
		.element(screen.getByRole('switch', { name: 'Show Walkability', exact: true }))
		.toBeDisabled();
});

test('a draft without an indicators section is seeded with empty choices', async () => {
	wireGet(items());
	const rest = { ...projectStore.config };
	delete rest.indicators;
	projectStore.config = rest;
	const screen = await render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByRole('switch', { name: 'Show Walkability', exact: true }))
		.toBeVisible();
	await screen.getByRole('switch', { name: 'Show Walkability', exact: true }).click();
	await expect
		.poll(() => projectStore.config.indicators)
		.toEqual({ overrides: {}, display: { sp_walkability_index: 'hidden' } });
});

test('an indicator with no parameters is not listed (nothing to configure)', async () => {
	// The settings page lists only indicators you can change — i.e. those with
	// parameters. A no-parameter indicator has no configurable surface here.
	wireGet([
		{
			slug: 'sp_walk_index',
			name: 'Walk index',
			category: 'access',
			result_grain: 'sample_point',
			unit: null,
			computed: false,
			result_set_id: null,
			completed_at: null,
			network_mode: null,
			parameters_schema: {}
		}
	]);
	const screen = await render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByText('No configurable indicators in the catalog.'))
		.toBeInTheDocument();
	expect(screen.getByText('Walk index').query()).toBeNull();
});

test('the search limit writes config.access_scores.search_limit_m, within 500-3000 m', async () => {
	wireGet(items());
	const screen = await render(Harness, { client: new QueryClient() });
	const input = screen.getByLabelText('Search limit (m)');
	await expect.element(input).toHaveValue(2000);
	await expect.element(input).toHaveAttribute('min', '500');
	await expect.element(input).toHaveAttribute('max', '3000');
	await expect.element(input).toHaveAttribute('step', '100');
	await input.fill('2500');
	(input.element() as HTMLInputElement).dispatchEvent(new Event('change', { bubbles: true }));
	await expect.poll(() => projectStore.config.access_scores?.search_limit_m).toBe(2500);
	await input.fill('9000');
	(input.element() as HTMLInputElement).dispatchEvent(new Event('change', { bubbles: true }));
	await expect.poll(() => projectStore.config.access_scores?.search_limit_m).toBe(3000);
	await input.fill('1234.5');
	(input.element() as HTMLInputElement).dispatchEvent(new Event('change', { bubbles: true }));
	await expect.poll(() => projectStore.config.access_scores?.search_limit_m).toBe(1200);
});

test('resetting the scoring method keeps the search limit', async () => {
	wireGet(items());
	projectStore.config = {
		...projectStore.config,
		access_scores: { scoring: 'binary', search_limit_m: 1500 }
	};
	const screen = await render(Harness, { client: new QueryClient() });
	await screen.getByLabelText('Scoring method').selectOptions('');
	await expect.poll(() => projectStore.config.access_scores).toEqual({ search_limit_m: 1500 });
});

test('the search limit field shows the value that was saved, not the one typed', async () => {
	wireGet(items());
	// The test before this one leaves 1500 in the draft; start from the default (2000).
	projectStore.config = { ...projectStore.config, access_scores: undefined };
	const screen = await render(Harness, { client: new QueryClient() });
	const input = screen.getByLabelText('Search limit (m)');
	const type = async (text: string) => {
		await input.fill(text);
		(input.element() as HTMLInputElement).dispatchEvent(new Event('change', { bubbles: true }));
	};
	// Rounded back onto the value already held: 2049 is saved as 2000.
	await type('2049');
	await expect.poll(() => projectStore.config.access_scores?.search_limit_m).toBe(2000);
	await expect.element(input).toHaveValue(2000);
	// Clamped onto the value already held: a second value over the maximum.
	await type('9000');
	await expect.element(input).toHaveValue(3000);
	await type('5000');
	await expect.poll(() => projectStore.config.access_scores?.search_limit_m).toBe(3000);
	await expect.element(input).toHaveValue(3000);
});
