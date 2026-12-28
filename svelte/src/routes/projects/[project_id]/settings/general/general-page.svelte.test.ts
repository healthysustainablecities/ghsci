import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

vi.mock('#lib/api/client.js', () => ({
	api: {
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ data: undefined, error: undefined }),
		GET: vi.fn().mockResolvedValue({ data: undefined, error: undefined, response: { status: 200 } })
	}
}));
const COUNTRIES = {
	countries: [
		{ code: 'IT', name: 'Italy' },
		{ code: 'ES', name: 'Spain' }
	]
};
const enums = vi.hoisted(() => ({
	data: undefined as unknown,
	isError: false,
	refetch: vi.fn()
}));
vi.mock('#lib/api/queries.js', () => ({ catalogEnumsQuery: () => enums }));

import GeneralSettingsPage from './+page.svelte';
import { defaultStreetNetwork, projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft, gridFilters } from '#lib/stores/project/defaults.js';

beforeEach(() => {
	Object.assign(enums, { data: COUNTRIES, isError: false });
	projectStore.id = 'project-1';
	projectStore.config = {
		...projectStore.config,
		name: 'Turin Mobility',
		codename: 'it_turin_mobility_2026_prj',
		target_year: 2026,
		country: { code: 'IT' }
	};
});

test('general settings does not expose the internal codename', async () => {
	const screen = await render(GeneralSettingsPage);
	await expect.element(screen.getByLabelText('Project name')).toBeInTheDocument();
	await expect.element(screen.getByLabelText('Country')).toBeInTheDocument();
	// The country is named ONCE, by the control itself. It used to be repeated in
	// a helper line underneath, which said half of what the control already said.
	await expect.element(screen.getByLabelText('Country')).toHaveTextContent('IT · Italy');
	expect(screen.getByText('Italy', { exact: true }).query()).toBeNull();
	await expect.element(screen.getByText(/codename/i)).not.toBeInTheDocument();
	await expect.element(screen.getByText('it_turin_mobility_2026_prj')).not.toBeInTheDocument();
});

test('Restore default settings puts every option back and keeps what describes the study', async () => {
	const cfg = projectStore.config;
	const region = { kind: 'bounds' as const, bbox: [-15.47, 28.06, -15.33, 28.18], buffer_m: 500 };
	Object.assign(cfg, {
		description: 'Las Palmas, 2025',
		metric_crs: { id: 'EPSG:5635' },
		region,
		methodology: 'legacy_v0',
		aggregation: { method: 'metric_regular', grid_size_m: 250 },
		street_network: { ...defaultStreetNetwork(), profile: 'cycling', simplify: false },
		sample_points: { interval_m: 50, clip_to_grid_cells: true },
		indicators: { overrides: { walkability: { enabled: false } }, disabled: ['walkability'] },
		population: { round_value: true },
		open_space: { threshold: { enabled: true, value: 5 } },
		green_space: { ndvi_threshold: 0.3 },
		urban_heat: { year: 2024 },
		access_scores: { scoring: 'soft_threshold' }
	});
	const timetable = {
		loader: 'gtfs_loader',
		preset: null,
		metadata: { title: 'ATM', attribution: 'ATM', license: 'Unknown', citations: ['ATM'] }
	};
	const fetch = { provider: 'mobilitydatabase', feed_id: 'mdb-2666' };
	cfg.sources.gtfs = [
		{
			...timetable,
			params: {
				fetch,
				time_window: 'saturday_daytime',
				representative_date: '20260919',
				date_range: ['20260914', '20260921'],
				service_days: ['saturday']
			}
		}
	];
	// The timetable stays; its days and hours go back to picked and the method's.
	const sources = {
		...structuredClone($state.snapshot(cfg.sources)),
		gtfs: [{ ...timetable, params: { fetch } }]
	};
	const screen = await render(GeneralSettingsPage);

	await expect.element(screen.getByText(/to its default, on the Standard grid/)).toBeVisible();
	await screen.getByRole('button', { name: 'Restore default settings' }).click();
	const dialog = screen.getByRole('alertdialog');
	await expect.element(dialog.getByText(/to its default, on the Standard grid/)).toBeVisible();
	await screen.getByRole('button', { name: 'Restore defaults' }).click();
	await expect.element(screen.getByRole('alertdialog')).not.toBeInTheDocument();

	await vi.waitFor(() => expect(projectStore.config.methodology).toBe('legacy_v4_16'));
	const fresh = defaultProjectDraft();
	expect(projectStore.config).toMatchObject({
		street_network: fresh.street_network,
		sample_points: { ...fresh.sample_points, ...gridFilters('legacy_grid') },
		indicators: fresh.indicators
	});
	expect(projectStore.config.aggregation).toEqual({ method: 'legacy_grid' });
	for (const key of [
		'population',
		'open_space',
		'green_space',
		'urban_heat',
		'access_scores'
	] as const) {
		expect(projectStore.config).not.toHaveProperty(key);
	}
	expect(projectStore.config.region).toEqual({ kind: 'bounds', bbox: region.bbox });
	// What describes the study stays.
	expect(projectStore.config).toMatchObject({
		name: 'Turin Mobility',
		description: 'Las Palmas, 2025',
		target_year: 2026,
		country: { code: 'IT' },
		metric_crs: { id: 'EPSG:5635' },
		sources
	});
});

test('the country is not called wrong while the list is on its way', async () => {
	enums.data = undefined;
	const screen = await render(GeneralSettingsPage);
	await expect.element(screen.getByText('Loading the countries…')).toBeVisible();
	expect(screen.getByRole('alert').query()).toBeNull();
});

test('a country list that could not be loaded can be asked for again', async () => {
	Object.assign(enums, { data: undefined, isError: true });
	const screen = await render(GeneralSettingsPage);
	await expect
		.element(screen.getByRole('alert'))
		.toHaveTextContent('Could not load the countries.');
	await screen.getByRole('button', { name: 'Try again' }).click();
	expect(enums.refetch).toHaveBeenCalledOnce();
});
