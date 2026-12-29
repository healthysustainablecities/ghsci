import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { servedIn } from '#lib/test/topics.js';

const { GET, current } = vi.hoisted(() => ({
	GET: vi.fn(),
	current: { url: new URL('http://localhost/compare?projects=a,b') }
}));
vi.mock('#lib/api/client.js', () => ({ api: { GET } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$app/state', () => ({ page: current }));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import ComparePage from './+page.svelte';

const FAILED = { error: { status: 500 }, response: { status: 500 } };
const PROJECTS = {
	data: [
		{ project_id: 'a', name: 'Ada' },
		{ project_id: 'b', name: 'Bree' }
	]
};
const CATALOG = {
	data: {
		items: [
			{
				key: 'pop',
				label: 'City population',
				short_label: 'City population',
				...servedIn('city_profile'),
				default_display: 'shown',
				grains: [{ grain: 'region', slug: 'pop', unit_label: 'people' }]
			},
			...['Food market', 'Convenience store'].map((short_label) => ({
				key: short_label,
				label: `Access to: ${short_label}`,
				short_label,
				...servedIn('access', 'food_shops'),
				default_display: 'shown',
				grains: [{ grain: 'region', slug: short_label, unit_label: '% with access' }]
			}))
		]
	}
};
const figures = (...values: number[]) => ({
	data: { figures: values.map((value) => ({ slug: 'pop', value })) }
});

/** Answers by path; a city's summary by its project id. */
let answers: { projects: unknown; a: unknown; b: unknown };
beforeEach(() => {
	answers = { projects: PROJECTS, a: figures(1234), b: figures(5678) };
	GET.mockImplementation(async (path: string, options?: { params?: { path?: object } }) => {
		if (path === '/api/v1/projects') return answers.projects;
		if (path.endsWith('/city-summary')) {
			const { project_id } = options!.params!.path as { project_id: 'a' | 'b' };
			return answers[project_id];
		}
		return CATALOG;
	});
});

const open = () =>
	render(Harness, {
		editor: ComparePage,
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

test('names no city until the project list answers', async () => {
	let answer: (value: unknown) => void = () => {};
	answers.projects = new Promise((resolve) => (answer = resolve));
	const screen = await open();
	await expect.element(screen.getByText('Loading cities…')).toBeInTheDocument();
	expect(screen.getByText('Unknown project').elements()).toHaveLength(0);
	answer(PROJECTS);
	await expect.element(screen.getByRole('link', { name: 'Ada' })).toBeVisible();
	await expect.element(screen.getByText('1,234')).toBeVisible();
});

test('a group is a heading over its measures', async () => {
	answers.a = {
		data: {
			figures: [
				{ slug: 'Food market', value: 40 },
				{ slug: 'Convenience store', value: 60 }
			]
		}
	};
	const screen = await open();
	await expect.element(screen.getByText('Convenience store')).toBeVisible();
	const heads = [...document.querySelectorAll('tbody th')].map((th) => th.textContent?.trim());
	expect(heads.map((text) => text?.split(/\s{2,}|%/)[0].trim())).toEqual([
		'City profile',
		'City population people',
		'Access',
		'Food shops',
		'Food market',
		'Convenience store'
	]);
});

test('a project list that failed is not a missing project, and can be asked for again', async () => {
	answers.projects = FAILED;
	const screen = await open();
	await expect.element(screen.getByText('Could not load the cities.')).toBeVisible();
	expect(screen.getByText('Unknown project').elements()).toHaveLength(0);
	answers.projects = PROJECTS;
	await screen.getByRole('button', { name: 'Try again' }).click();
	await expect.element(screen.getByRole('link', { name: 'Bree' })).toBeVisible();
});

test('a city that cannot be read says so in its own column', async () => {
	answers.b = FAILED;
	const screen = await open();
	await expect
		.element(screen.getByRole('columnheader', { name: /Bree.*Could not be read/ }))
		.toBeVisible();
	expect(screen.getByText('Could not be read').elements()).toHaveLength(1);
	await expect.element(screen.getByText('1,234')).toBeVisible();
	answers.b = figures(5678);
	await screen.getByRole('button', { name: 'Try again' }).click();
	await expect.element(screen.getByText('5,678')).toBeVisible();
	await expect.element(screen.getByText('Could not be read')).not.toBeInTheDocument();
});

test('no results yet is said only when a city answered so', async () => {
	answers.a = answers.b = FAILED;
	const failed = await open();
	await expect.element(failed.getByText('Could not be read').first()).toBeVisible();
	expect(failed.getByText(/No whole-city results yet/).elements()).toHaveLength(0);
	await failed.unmount();

	answers.a = answers.b = figures();
	const empty = await open();
	await expect.element(empty.getByText(/No whole-city results yet/)).toBeVisible();
});
