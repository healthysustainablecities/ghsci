import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import baseline from '../../../../../../../tests/fixtures/project_config_schema_baseline.json';

const METRICS = vi.hoisted(() => {
	const metric = (key: string, label: string, topic: string, more = {}) => ({
		key,
		label,
		short_label: label,
		group: null as string | null,
		group_label: null as string | null,
		topic,
		topic_label: topic,
		display: 'shown',
		default_display: 'shown',
		needs_timetables: false,
		summary: '',
		unit_label: '',
		grains: [],
		...more
	});
	return [
		metric('market', 'Access to a fresh food market', 'Access', {
			short_label: 'Food market',
			group: 'food_shops',
			group_label: 'Food shops'
		}),
		metric('shop', 'Access to a convenience store', 'Access', {
			short_label: 'Convenience store',
			group: 'food_shops',
			group_label: 'Food shops'
		}),
		metric('frequent', 'Frequent transport', 'Access', { needs_timetables: true }),
		metric('walkability', 'Walkability', 'Walking'),
		metric('z', 'Walkability relative to 25 cities', 'Walking', {
			display: 'hidden',
			default_display: 'hidden'
		})
	];
});
vi.mock('#lib/api/client.js', () => ({
	api: {
		POST: vi.fn().mockResolvedValue({ error: undefined }),
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		GET: vi.fn().mockImplementation((path: string) =>
			Promise.resolve({
				data:
					path === '/api/v1/config/schema'
						? baseline
						: path.endsWith('/metrics')
							? { items: METRICS }
							: undefined,
				error: undefined
			})
		)
	}
}));

import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import Harness from '../SettingsPageTestHarness.svelte';
import Page from './+page.svelte';

const open = () => render(Harness, { page: Page, client: new QueryClient() });
const display = () => projectStore.config.indicators?.display ?? {};

beforeEach(() => {
	projectStore.id = 'p1';
	projectStore.config = { ...defaultProjectDraft(), name: 'Turin' };
});

test('only a choice away from the default is stored', async () => {
	const screen = await open();
	const walkability = screen.getByRole('checkbox', { name: 'Walkability', exact: true });
	await walkability.click();
	expect(display()).toEqual({ walkability: 'hidden' });
	await walkability.click();
	expect(display()).toEqual({});
	await screen.getByRole('checkbox', { name: 'Walkability relative to 25 cities' }).click();
	expect(display()).toEqual({ z: 'shown' });
});

test('a topic says how many are shown, and shows or hides them together', async () => {
	const screen = await open();
	const walking = screen.getByRole('checkbox', { name: 'Walking' });
	await expect.element(walking).toHaveAttribute('aria-checked', 'mixed');
	await expect.element(screen.getByText('1 of 2')).toBeVisible();
	await walking.click();
	expect(display()).toEqual({ z: 'shown' });
	await expect.element(walking).toBeChecked();
	await walking.click();
	expect(display()).toEqual({ walkability: 'hidden' });
	await expect.element(screen.getByText('0 of 2')).toBeVisible();
});

test('a group is a heading over its ticks', async () => {
	const screen = await open();
	const shops = screen.getByRole('list', { name: 'Food shops' });
	await expect.element(shops.getByRole('checkbox', { name: 'Food market' })).toBeVisible();
	await expect.element(shops.getByRole('checkbox', { name: 'Convenience store' })).toBeVisible();
	expect(shops.getByRole('checkbox', { name: 'Frequent transport' }).query()).toBeNull();
});

test('the search reads the full names and the headings', async () => {
	const screen = await open();
	const search = screen.getByRole('searchbox');
	await search.fill('fresh food');
	await expect.element(screen.getByRole('checkbox')).toHaveAccessibleName('Food market');
	await search.fill('food shops');
	await expect.element(screen.getByRole('checkbox', { name: 'Convenience store' })).toBeVisible();
	expect(screen.getByRole('checkbox', { name: 'Walkability' }).query()).toBeNull();
});

test('a search leaves the topics as headings, and says when nothing matches', async () => {
	const screen = await open();
	const search = screen.getByRole('searchbox');
	await search.fill('market');
	await expect.element(screen.getByRole('checkbox')).toHaveAccessibleName('Food market');
	await search.fill('zzz');
	await expect.element(screen.getByText('No indicator found.')).toBeVisible();
});

test('what needs timetables says so while the project has none', async () => {
	const screen = await open();
	await expect
		.element(screen.getByRole('link', { name: 'Needs timetables' }))
		.toHaveAttribute('href', '/projects/p1/settings/data-sources#timetables');
	projectStore.config.sources.gtfs = [
		{ loader: 'gtfs_loader', preset: null, params: {}, metadata: {} } as never
	];
	await expect
		.element(screen.getByRole('link', { name: 'Needs timetables' }))
		.not.toBeInTheDocument();
});

test('Reset shows the indicators shown by default', async () => {
	projectStore.config.indicators = { overrides: {}, display: { walkability: 'hidden' } };
	const screen = await open();
	await screen.getByRole('button', { name: 'Reset Indicators shown' }).click();
	expect(display()).toEqual({});
});
