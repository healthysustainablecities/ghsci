import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';
import { QueryClient } from '@tanstack/svelte-query';

const { get, goto } = vi.hoisted(() => ({ get: vi.fn(), goto: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, POST: vi.fn(), PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
vi.mock('$app/navigation', () => ({ goto }));

import Harness from './DataPageTestHarness.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

const NOTHING = { licences: [], citations: [], paper: false, periods: [], files: [] };
const SATELLITE = {
	...NOTHING,
	name: 'Sentinel-2 L2A',
	topics: ['access', 'green_space', 'urban_heat'],
	licences: [{ name: 'Copernicus terms', url: 'https://example.org/terms' }],
	credit: 'Contains modified Copernicus Sentinel data',
	page_url: 'https://example.org/s2',
	publisher: 'ESA Copernicus',
	read_through: 'Google Earth Engine',
	periods: [
		{ describes: '2025', projection: false, hot_season: false },
		{ describes: '2026-05-01/2026-08-31', projection: false, hot_season: true }
	],
	resolution_m: 10,
	scenes: 414
};
const POPULATION = {
	...NOTHING,
	name: 'WorldPop population, 100 m',
	topics: ['density'],
	citations: ['Bondarenko M. (2025). Estimates.'],
	credit: '© WorldPop',
	periods: [{ describes: '2025', projection: true, hot_season: false }],
	files: [{ name: 'esp_2025.tif', format: 'GeoTIFF', size_bytes: 2048, sha256: 'ab'.repeat(32) }]
};
const UPLOAD = { ...NOTHING, name: 'Buses', topics: ['access'] };
const REFERENCE = {
	...NOTHING,
	name: '25-city walkability reference',
	topics: ['walkability'],
	citations: ['Boeing G. (2022). Indicators.'],
	page_url: 'https://doi.org/10.1/x',
	paper: true
};

let answer: unknown;
let mapLayers: { status: string; reason_codes: string[] };
const writeText = vi.fn();

beforeEach(async () => {
	await page.viewport(1280, 900);
	projectStore.id = 'p1';
	goto.mockReset();
	writeText.mockReset().mockResolvedValue(undefined);
	Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
	answer = {
		prepared_at: '2026-12-21T10:00:00Z',
		sources: [POPULATION, SATELLITE, UPLOAD, UPLOAD, REFERENCE]
	};
	mapLayers = { status: 'current', reason_codes: [] };
	get.mockReset().mockImplementation(async (url: string) => {
		const response = new Response();
		if (url.endsWith('/sources')) {
			if (answer instanceof Error) throw answer;
			return { data: answer, response };
		}
		if (url.endsWith('/analysis/state')) return { data: { map_layers: mapLayers }, response };
		return { data: [], response }; // the snapshots, which have their own tests
	});
});

const show = () =>
	render(Harness, {
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

test('a source is one row: its name, what it is used for and its licence', async () => {
	const screen = await show();
	await expect.element(screen.getByText("The 5 sources behind this city's results.")).toBeVisible();
	const row = screen.getByRole('row', { name: /Sentinel-2/ });
	await expect
		.element(row.getByRole('cell').nth(1))
		.toMatchTextContent(/Access, green space, urban heat/);
	await expect.element(row.getByRole('cell').nth(2)).toMatchTextContent(/Copernicus terms/);
	// two of one name are two rows
	expect(screen.getByRole('button', { name: 'Buses' }).elements()).toHaveLength(2);
});

test('a row opens on how to cite it and the facts that are known', async () => {
	const screen = await show();
	const button = screen.getByRole('button', { name: 'Sentinel-2 L2A' });
	await expect.element(button).toHaveAttribute('aria-expanded', 'false');
	await button.click();
	await expect.element(button).toHaveAttribute('aria-expanded', 'true');
	const id = button.element().getAttribute('aria-controls')!;
	const text = document.getElementById(id)!.innerText;
	for (const known of [
		'Contains modified Copernicus Sentinel data',
		'ESA Copernicus',
		'Google Earth Engine',
		'2025',
		'May 1, 2026 – Aug 31, 2026 (hot season)',
		'10 m',
		'414 satellite scenes'
	])
		expect(text).toContain(known);
	// no file, no version and no coordinates were recorded: nothing is said of them
	for (const unknown of ['File', 'Version', 'Coordinates', '—', 'Cite\n'])
		expect(text).not.toContain(unknown);
	await expect
		.element(screen.getByRole('link', { name: 'Dataset page' }))
		.toHaveAttribute('href', 'https://example.org/s2');

	// another opens without closing it, so nothing above moves
	await screen.getByRole('button', { name: /WorldPop/ }).click();
	await expect.element(button).toHaveAttribute('aria-expanded', 'true');
	await expect.element(screen.getByText('2025 (projection)')).toBeVisible();
	await expect.element(screen.getByText('GeoTIFF, 2.0 KB')).toBeVisible();
	await expect.element(screen.getByText(`SHA-256 ${'ab'.repeat(32)}`)).toBeVisible();
});

test('the reference leads to its paper, and an upload has no buttons', async () => {
	const screen = await show();
	await screen.getByRole('button', { name: /25-city/ }).click();
	await expect.element(screen.getByRole('link', { name: 'Paper' })).toBeVisible();
	await screen.getByRole('button', { name: 'Buses' }).first().click();
	expect(screen.getByRole('button', { name: 'Copy citation' }).elements()).toHaveLength(1);
});

test('a citation is copied with its credit line, alone or with all the others', async () => {
	const screen = await show();
	await screen.getByRole('button', { name: /WorldPop/ }).click();
	await screen.getByRole('button', { name: 'Copy citation' }).click();
	expect(writeText).toHaveBeenLastCalledWith('Bondarenko M. (2025). Estimates.\n© WorldPop');
	await expect
		.element(screen.getByRole('status').filter({ hasText: 'Copied' }))
		.toBeInTheDocument();

	await screen.getByRole('button', { name: 'Copy all citations' }).click();
	expect(writeText).toHaveBeenLastCalledWith(
		[
			'Bondarenko M. (2025). Estimates.\n© WorldPop',
			'Contains modified Copernicus Sentinel data',
			'Boeing G. (2022). Indicators.'
		].join('\n\n')
	);
});

test('changed settings are said, a run in progress is not', async () => {
	mapLayers = { status: 'stale', reason_codes: ['settings_changed'] };
	const screen = await show();
	await expect.element(screen.getByText(/The settings have changed since\.$/)).toBeVisible();
	await screen.unmount();
	mapLayers = { status: 'running', reason_codes: [] };
	const running = await show();
	await expect.element(running.getByRole('table')).toBeVisible();
	expect(running.getByText(/settings have changed/).elements()).toHaveLength(0);
});

test('a failed read says so and is asked again', async () => {
	const good = answer;
	answer = new Error('down');
	const screen = await show();
	await expect.element(screen.getByText('The sources could not be loaded')).toBeVisible();
	answer = good;
	await screen.getByRole('button', { name: 'Try again' }).click();
	await expect.element(screen.getByRole('table')).toBeVisible();
	expect(goto).not.toHaveBeenCalled();
});

test('data prepared before sources were recorded say what to do', async () => {
	answer = { prepared_at: '2026-10-01T10:00:00Z', sources: null };
	mapLayers = { status: 'stale', reason_codes: ['settings_changed'] };
	const screen = await show();
	await expect.element(screen.getByText(/were not recorded/)).toBeVisible();
	expect(screen.getByText(/settings have changed/).elements()).toHaveLength(0);
	await expect.element(screen.getByText('Saved snapshots')).toBeVisible();
	expect(screen.getByRole('button', { name: 'Copy all citations' }).elements()).toHaveLength(0);
});

test('a project without data has no Data page: its address leads to the Overview', async () => {
	answer = { prepared_at: null, sources: null };
	await show();
	await expect.poll(() => goto.mock.calls).toEqual([['/projects/p1', { replaceState: true }]]);
});

test('what was read before the data were prepared sends nobody away', async () => {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	client.setQueryData(['project-sources', 'p1'], { prepared_at: null, sources: null });
	await client.invalidateQueries();
	const screen = await render(Harness, { client });
	await expect.element(screen.getByRole('table')).toBeVisible();
	expect(goto).not.toHaveBeenCalled();
});
