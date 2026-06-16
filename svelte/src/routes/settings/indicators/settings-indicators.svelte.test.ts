import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Controllable GET/PUT (hoisted so the mock factory can see them). PUT backs the
// draft autosave; GET serves the indicator catalog.
const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('$lib/api/client', () => ({
	api: { GET: get, PUT: put, POST: vi.fn().mockResolvedValue({ error: undefined }) }
}));

import Harness from './SettingsIndicatorsTestHarness.svelte';
import { projectStore } from '$lib/stores/project.svelte';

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
	is_legacy: boolean;
	variant_slug: string | null;
	parameters_schema: Record<string, unknown>;
};

// A parametrised modern indicator paired with its legacy twin.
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
			category: 'accessibility',
			result_grain: 'sample_point',
			unit: 'score_0_1',
			computed: false,
			result_set_id: null,
			completed_at: null,
			network_mode: null,
			is_legacy: false,
			variant_slug: 'sp_access_market_score__legacy',
			parameters_schema: schema
		},
		{
			slug: 'sp_access_market_score__legacy',
			name: 'Market access (legacy)',
			category: 'accessibility',
			result_grain: 'sample_point',
			unit: 'score_0_1',
			computed: false,
			result_set_id: null,
			completed_at: null,
			network_mode: null,
			is_legacy: true,
			variant_slug: 'sp_access_market_score',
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

test('groups configurable indicators by family; legacy twin is merged into one row', async () => {
	wireGet(items());
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('Accessibility')).toBeInTheDocument();
	await expect.element(screen.getByText('Market access')).toBeInTheDocument();
	// The __legacy slug does not get its own row.
	expect(screen.getByText('Market access (legacy)').query()).toBeNull();
});

test('expanding a row reveals its parameter form; editing a number writes an override', async () => {
	wireGet(items());
	const screen = render(Harness, { client: new QueryClient() });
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
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('Market access')).toBeInTheDocument();
	// Collapsed → the row's compute control is the only checkbox (the number param
	// is a spinbutton, the page toggle is a switch).
	await screen.getByRole('checkbox').click();
	await expect
		.poll(() => projectStore.config.indicators?.disabled)
		.toContain('sp_access_market_score');
});

test('an indicator with no parameters renders a plain, non-expandable row', async () => {
	// Configurable only via its variant pairing, with an empty parameter schema —
	// nothing to edit, so the row must not be a collapsible toggle button.
	wireGet([
		{
			slug: 'sp_walk_index',
			name: 'Walk index',
			category: 'accessibility',
			result_grain: 'sample_point',
			unit: null,
			computed: false,
			result_set_id: null,
			completed_at: null,
			network_mode: null,
			is_legacy: false,
			variant_slug: 'sp_walk_index__legacy',
			parameters_schema: {}
		}
	]);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('Walk index')).toBeInTheDocument();
	// No expand toggle for the row (the family card header is the only button).
	expect(screen.getByRole('button', { name: /walk index/i }).query()).toBeNull();
});

test('Configure legacy variants reveals the legacy variant form', async () => {
	wireGet(items());
	const screen = render(Harness, { client: new QueryClient() });
	// Only the page-level toggle exists before any row is expanded.
	await screen.getByRole('switch').click();
	await screen.getByRole('button', { name: /market access/i }).click();
	await expect.element(screen.getByText('Legacy variant', { exact: true })).toBeInTheDocument();
});
