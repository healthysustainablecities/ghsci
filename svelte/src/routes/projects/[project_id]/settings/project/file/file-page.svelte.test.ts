import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { put, pageState } = vi.hoisted(() => ({
	put: vi.fn(),
	pageState: { url: new URL('http://localhost/projects/p1/settings/project/file') }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), beforeNavigate: vi.fn() }));
vi.mock('$app/state', () => ({ page: pageState }));
vi.mock('#lib/api/client.js', () => ({
	api: {
		PUT: put,
		// No annotated YAML and no schema: the editor keeps the plain dump.
		POST: vi.fn().mockResolvedValue({ data: undefined, error: { title: 'offline' } }),
		GET: vi.fn().mockResolvedValue({ data: undefined, error: undefined, response: { status: 200 } })
	}
}));

import { api } from '#lib/api/client.js';
import Harness from '../../SettingsPageTestHarness.svelte';
import FilePage from './+page.svelte';
import { needs } from '#lib/settings/readiness.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';

beforeEach(() => {
	put.mockReset();
	put.mockResolvedValue({ error: undefined });
	projectStore.id = 'p1';
	projectStore.config = { ...defaultProjectDraft(), name: 'Turin', codename: 'it_turin_2026' };
});

type Screen = Awaited<ReturnType<typeof render>>;
async function replaceWith(screen: Screen, yaml: string): Promise<void> {
	await choose(yaml);
	await screen
		.getByRole('alertdialog')
		.getByRole('button', { name: 'Replace', exact: true })
		.click();
}

async function choose(yaml: string, name = 'project.yaml'): Promise<void> {
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const files = new DataTransfer();
	files.items.add(new File([yaml], name, { type: 'application/yaml' }));
	input.files = files.files;
	input.dispatchEvent(new Event('change', { bubbles: true }));
}

test('a YAML file with an emptied section does not replace the draft', async () => {
	const screen = await render(Harness, { page: FilePage, client: new QueryClient() });
	await expect.element(screen.getByRole('textbox', { name: /yaml/i })).toBeInTheDocument();

	// `sources:` with nothing under it is YAML for null.
	await replaceWith(
		screen,
		'name: Turin\ncodename: it_turin_2026\nregion:\n  kind: place\nsources:\n'
	);
	await new Promise((resolve) => setTimeout(resolve, 600)); // the page's 300 ms debounce

	expect(projectStore.config.sources, 'the draft lost its sources section').toBeTruthy();
	expect(() => needs(projectStore.config)).not.toThrow();
	await expect.element(screen.getByText(/“sources” has no settings under it/)).toBeVisible();
	// Nor is it sent to the server, which stores a draft as it is given.
	await new Promise((resolve) => setTimeout(resolve, 1200)); // the store's 1 s autosave
	const sent = put.mock.calls.map(([, init]) => (init as { body: { sources: unknown } }).body);
	expect(sent.filter((body) => body.sources === null)).toEqual([]);
});

test('a complete YAML file replaces the draft, and a section left out is its default', async () => {
	const screen = await render(Harness, { page: FilePage, client: new QueryClient() });
	await expect.element(screen.getByRole('textbox', { name: /yaml/i })).toBeInTheDocument();

	await replaceWith(screen, 'name: Milan\ncodename: it_turin_2026\nregion:\n  kind: bounds\n');
	await vi.waitFor(() => expect(projectStore.config.name).toBe('Milan'));

	expect(projectStore.config.region).toEqual({ kind: 'bounds' });
	expect(projectStore.config.sources).toEqual(defaultProjectDraft().sources);
	expect(screen.getByRole('alert').query()).toBeNull();
});

test('a YAML file that is a list does not replace the draft', async () => {
	const screen = await render(Harness, { page: FilePage, client: new QueryClient() });
	await expect.element(screen.getByRole('textbox', { name: /yaml/i })).toBeInTheDocument();

	await replaceWith(screen, '- one\n- two\n');
	await new Promise((resolve) => setTimeout(resolve, 600));

	expect(Array.isArray(projectStore.config), 'the draft became a list').toBe(false);
	await expect.element(screen.getByRole('alert')).toBeVisible();
});

test('a file of the wrong type is refused with one message', async () => {
	const screen = await render(Harness, { page: FilePage, client: new QueryClient() });
	await expect.element(screen.getByText('Load settings from a file')).toBeVisible();
	await choose('name: Turin', 'project.txt');
	await expect.element(screen.getByRole('alert').first()).toBeVisible();
	expect(
		screen
			.getByRole('alert')
			.elements()
			.map((e) => e.textContent)
	).toHaveLength(1);
});

test('a file is loaded only after a yes, and never sent as an upload', async () => {
	const screen = await render(Harness, { page: FilePage, client: new QueryClient() });
	await expect.element(screen.getByRole('textbox', { name: /yaml/i })).toBeInTheDocument();
	await choose('name: Milan\ncodename: it_turin_2026\nregion:\n  kind: bounds\n');
	await screen.getByRole('alertdialog').getByRole('button', { name: 'Cancel' }).click();
	await new Promise((resolve) => setTimeout(resolve, 600));
	expect(projectStore.config.name).toBe('Turin');
	expect(api.POST).not.toHaveBeenCalledWith('/api/v1/uploads', expect.anything());
});
