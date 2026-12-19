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

function wireGet(list: Item[]) {
	get.mockImplementation((path: string) => {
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
	projectStore.config = { ...projectStore.config, indicators: { overrides: {}, disabled: [] } };
});

test('expanding a row reveals its parameter form; editing a number writes an override', async () => {
	wireGet(items());
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('Access to destinations')).toBeInTheDocument();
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

test('the row compute checkbox toggles the indicator in config.indicators.disabled', async () => {
	wireGet(items());
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('Market access')).toBeInTheDocument();
	// Collapsed → the row's compute control is the only checkbox (the number param
	// is a spinbutton).
	await screen.getByRole('checkbox').click();
	await expect
		.poll(() => projectStore.config.indicators?.disabled)
		.toContain('sp_access_market_score');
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
