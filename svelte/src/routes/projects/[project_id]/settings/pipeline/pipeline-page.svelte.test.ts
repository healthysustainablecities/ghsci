import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import baseline from '../../../../../../../tests/fixtures/project_config_schema_baseline.json';

vi.mock('#lib/api/client.js', () => ({
	api: {
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ data: undefined, error: undefined }),
		GET: vi.fn().mockResolvedValue({ data: baseline, response: { ok: true, status: 200 } })
	}
}));

import { applyGrid, defaultProjectDraft } from '#lib/stores/project/defaults.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { problems } from '#lib/settings/draft.svelte.js';
import Harness from '../SettingsPageTestHarness.svelte';
import Page from './+page.svelte';

const open = () => render(Harness, { page: Page, client: new QueryClient() });

beforeEach(() => {
	problems.clear();
	const config = defaultProjectDraft();
	applyGrid(config, 'legacy_grid');
	projectStore.id = 'p1';
	projectStore.config = config;
});

test('a value away from the default says what that means and goes back', async () => {
	const screen = await open();
	const field = screen.getByRole('spinbutton', { name: 'Greenness threshold (NDVI)' });
	await field.fill('0.3');
	expect(projectStore.config.green_space?.ndvi_threshold).toBe(0.3);
	await expect
		.element(
			screen.getByText('Green space results are not comparable with cities that use the default.')
		)
		.toBeVisible();
	await screen.getByRole('button', { name: 'Reset Greenness threshold (NDVI)' }).click();
	await expect.element(field).toHaveValue(0.2);
	await expect.element(screen.getByText(/not comparable/)).not.toBeInTheDocument();
});

test('a value the server refuses is not saved, and says what is used', async () => {
	const screen = await open();
	const field = screen.getByRole('spinbutton', { name: 'Greenness threshold (NDVI)' });
	await field.fill('7');
	await expect
		.element(field)
		.toHaveAccessibleDescription(/from -1 to 1\. Not saved: 0\.2 is still used/);
	expect(projectStore.config.green_space?.ndvi_threshold ?? 0.2).toBe(0.2);
});

test('an empty year is automatic', async () => {
	const screen = await open();
	const field = screen.getByRole('spinbutton', { name: 'Image year' });
	await field.fill('2021');
	expect(projectStore.config.green_space?.year).toBe(2021);
	await field.fill('');
	expect(projectStore.config.green_space?.year).toBeNull();
});

test('opening the page changes nothing', async () => {
	const before = JSON.stringify(projectStore.config);
	const screen = await open();
	await expect.element(screen.getByRole('heading', { name: 'Urban heat' })).toBeVisible();
	expect(JSON.stringify(projectStore.config)).toBe(before);
});

test('a setting only the project file changed shows, with the way back', async () => {
	projectStore.config.street_network!.simplify = false;
	const screen = await open();
	await expect.element(screen.getByText('Simplify the street network')).toBeVisible();
	await screen.getByRole('button', { name: 'Reset Simplify the street network' }).click();
	expect(projectStore.config.street_network!.simplify).toBe(true);
	await expect.element(screen.getByText('Simplify the street network')).not.toBeInTheDocument();
});
