import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import baseline from '../../../../../../../tests/fixtures/project_config_schema_baseline.json';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: get,
		POST: vi.fn().mockResolvedValue({ data: undefined, error: undefined }),
		PUT: vi.fn().mockResolvedValue({ error: undefined })
	}
}));

import { problems } from '#lib/settings/draft.svelte.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import Harness from '../SettingsPageTestHarness.svelte';
import Page from './+page.svelte';

let countries: () => Promise<unknown>;
const open = () =>
	render(Harness, {
		page: Page,
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

beforeEach(() => {
	problems.clear();
	countries = () =>
		Promise.resolve({
			data: {
				countries: [
					{ code: 'IT', name: 'Italy' },
					{ code: 'ES', name: 'Spain' }
				]
			}
		});
	get.mockImplementation((path: string) =>
		path === '/api/v1/catalog/enums'
			? countries()
			: Promise.resolve({ data: path === '/api/v1/config/schema' ? baseline : undefined })
	);
	projectStore.id = 'p1';
	projectStore.config = {
		...defaultProjectDraft(),
		name: 'Turin',
		codename: 'it_turin_2026',
		target_year: 2026,
		country: { code: 'IT' }
	};
});

test('the project is described, and its codename is not shown', async () => {
	const screen = await open();
	const name = screen.getByRole('textbox', { name: 'Name' });
	await name.fill('Turin 2026');
	expect(projectStore.config.name).toBe('Turin 2026');
	await expect.element(screen.getByLabelText('Country')).toHaveTextContent('IT · Italy');
	await expect
		.element(screen.getByRole('link', { name: 'Open' }))
		.toHaveAttribute('href', '/projects/p1/settings/project/file');
	expect(screen.getByText('it_turin_2026').query()).toBeNull();
});

test('a project keeps its name when the field is emptied', async () => {
	const screen = await open();
	const name = screen.getByRole('textbox', { name: 'Name' });
	await name.fill('');
	await expect
		.element(name)
		.toHaveAccessibleDescription(/Enter a name\. Not saved: Turin is still used\./);
	expect(projectStore.config.name).toBe('Turin');
	await expect.element(screen.getByRole('link', { name: 'Name is not saved' })).toBeVisible();
});

test('the country is not called wrong while the list is on its way', async () => {
	countries = () => new Promise(() => {});
	const screen = await open();
	await screen.getByLabelText('Country').click();
	await expect.element(screen.getByText('Loading the countries…')).toBeVisible();
	expect(screen.getByRole('alert').query()).toBeNull();
});

test('a country list that could not be loaded can be asked for again', async () => {
	const list = countries;
	countries = () => Promise.reject(new TypeError('Failed to fetch'));
	const screen = await open();
	await expect.element(screen.getByText('Could not load the countries.').first()).toBeVisible();
	countries = list;
	await screen.getByRole('button', { name: 'Try again' }).click();
	await expect.element(screen.getByLabelText('Country')).toHaveTextContent('IT · Italy');
});
