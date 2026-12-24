import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { GET, POST, DELETE } = vi.hoisted(() => ({ GET: vi.fn(), POST: vi.fn(), DELETE: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET, POST, DELETE } }));

import { TOPIC_KEYS } from '#lib/test/topics.js';
import Harness from './CitySnapshotsTestHarness.svelte';

const LIST = '/api/v1/projects/{project_id}/city-snapshots';
const PAIR = `${LIST}/{older_id}/compared-with/{newer_id}`;
const snapshot = (id: string, label: string, results_at: string) => ({
	id,
	label,
	results_at,
	saved_at: results_at,
	size_bytes: 1024
});
// As the server lists them, the latest first.
const SNAPSHOTS = [
	snapshot('s2', 'City in 2036', '2036-12-20T10:00:00Z'),
	snapshot('s1', 'City in 2026', '2026-12-20T10:00:00Z')
];
const metric = (label: string, slug: string, unit_label: string) => ({
	key: slug,
	label,
	topic: TOPIC_KEYS['City profile'],
	topic_label: 'City profile',
	default_display: 'shown',
	grains: [{ grain: 'region', slug, unit_label }]
});
const figure = (slug: string, over: object) => ({
	area: null,
	slug,
	older_published: 40,
	older: 42,
	newer: 50,
	newer_published: 50,
	revision: 2,
	change: 8,
	within_revision: false,
	broken: null,
	...over
});
const done = {
	status: 'succeeded',
	started_at: '2036-12-21T10:00:00Z',
	finished_at: '2036-12-21T10:05:00Z',
	error: null,
	code_versions: ['abc1234'],
	terms: {
		population: 'break',
		population_years: ['2025', '2035'],
		population_projected: true,
		shared_area_pct: 91.25,
		settings: ['street_network'],
		broken: ['population'],
		newer_recomputed: true
	},
	figures: [
		figure('food', {}),
		figure('parks', { older: 45, revision: 5, newer: 44, change: -1, within_revision: true }),
		figure('pop', { older: null, revision: null, change: null, broken: 'population' })
	]
};
const path = { project_id: 'p1', older_id: 's1', newer_id: 's2' };

let compared: object | null;
let list: object[];

beforeEach(() => {
	for (const call of [GET, POST, DELETE]) call.mockReset();
	compared = null;
	list = SNAPSHOTS;
	GET.mockImplementation(async (route: string) => ({
		data:
			route === LIST
				? list
				: route === PAIR
					? compared
					: {
							items: [
								metric('Food market', 'food', '% with access'),
								metric('Large parks', 'parks', '% with access'),
								metric('City population', 'pop', 'people')
							]
						},
		error: undefined
	}));
});

const open = () => render(Harness, { client: new QueryClient() });

test('is offered only once there are two snapshots', async () => {
	list = SNAPSHOTS.slice(1);
	const screen = await open();
	await expect.element(screen.getByText('City in 2026', { exact: true })).toBeVisible();
	await expect.element(screen.getByText('Compare snapshots')).not.toBeInTheDocument();
});

test('compares the earliest with the latest, and can be stopped', async () => {
	const screen = await open();
	await expect.element(screen.getByLabelText('From')).toHaveValue('s1');
	await expect.element(screen.getByLabelText('To')).toHaveValue('s2');
	POST.mockImplementation(async () => {
		compared = { status: 'running', started_at: '2036-12-21T10:00:00Z' };
		return { error: undefined, response: { status: 202 } };
	});
	await screen.getByRole('button', { name: 'Compare', exact: true }).click();
	await expect.element(screen.getByText(/^Comparing since/)).toBeVisible();
	expect(POST).toHaveBeenCalledExactlyOnceWith(PAIR, { params: { path } });

	DELETE.mockImplementation(async () => {
		compared = null;
		return { error: undefined, response: { status: 204 } };
	});
	await screen.getByRole('button', { name: 'Stop' }).click();
	await expect.element(screen.getByRole('button', { name: 'Compare', exact: true })).toBeVisible();
	expect(DELETE).toHaveBeenCalledExactlyOnceWith(PAIR, { params: { path } });
});

test('tells revision from change, and says what the figures rest on', async () => {
	compared = done;
	const screen = await open();
	const row = (name: string) => screen.getByRole('row', { name });
	await expect
		.element(row('Food market'))
		.toMatchTextContent(/40\.0%\s*42\.0%\s*50\.0%\s*\+2\.0 pts\s*\+8\.0 pts/);
	await expect
		.element(row('Large parks'))
		.toMatchTextContent(/−1\.0 pts\s*Smaller than the revision/);
	await expect
		.element(row('City population'))
		.toMatchTextContent(/40\s*—\s*50\s*—\s*Break in series/);
	for (const note of [
		/^No change is shown for figures that use population/,
		/^Some population figures are projections/,
		/91\.3% of the earlier study area/,
		/^Both follow the settings of “City in 2036”\. Those that differed: street network/,
		/^“City in 2036” was computed again too/,
		/newly mapped in OpenStreetMap/
	])
		await expect.element(screen.getByText(note)).toBeVisible();
	await expect.element(screen.getByLabelText('Area')).not.toBeInTheDocument();
});

test('says why a comparison failed or could not start', async () => {
	compared = { status: 'failed', started_at: '2036-12-21T10:00:00Z', error: 'no such release' };
	const screen = await open();
	await expect.element(screen.getByText('no such release')).toBeVisible();
	POST.mockResolvedValue({
		error: { status: 409, code: 'snapshot_unusable', detail: 'they do not overlap' },
		response: { status: 409 }
	});
	await screen.getByRole('button', { name: 'Compare', exact: true }).click();
	await expect.element(screen.getByText(/they do not overlap/)).toBeVisible();
	// Nothing to compare a snapshot with but another.
	await screen.getByLabelText('To').selectOptions('s1');
	await expect.element(screen.getByRole('button', { name: 'Compare', exact: true })).toBeDisabled();
});
