import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const { goto, guard, address } = vi.hoisted(() => ({
	goto: vi.fn(),
	guard: { ask: null as ((navigation: unknown) => void) | null },
	address: { url: new URL('http://localhost/projects/p1/settings/study-area') }
}));
vi.mock('$app/navigation', () => ({
	goto,
	beforeNavigate: (ask: (navigation: unknown) => void) => (guard.ask = ask)
}));
vi.mock('$app/state', () => ({ page: address }));
// The draft written below is saved a second later: never to the real API.
vi.mock('#lib/api/client.js', () => ({
	api: {
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ data: undefined, error: undefined }),
		GET: vi.fn().mockResolvedValue({ data: undefined, error: undefined, response: { status: 200 } })
	}
}));

import { problems } from '#lib/settings/draft.svelte.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import Stub from '#lib/test/MapPreviewStub.svelte';
import { currentRun } from '#lib/workflow/currentRun.svelte.js';
import Harness from './SettingsPageTestHarness.svelte';

const open = () => render(Harness, { page: Stub, client: new QueryClient() });
const REGION = {
	kind: 'place' as const,
	query: 'Turin, Italy',
	country_code: 'IT',
	osm_type: 'relation' as const,
	osm_id: 44880
};

beforeEach(() => {
	goto.mockReset();
	problems.clear();
	currentRun.current = null;
	projectStore.id = 'p1';
	projectStore.config = {
		...defaultProjectDraft(),
		name: 'Turin',
		country: { code: 'IT' },
		region: { kind: 'place' }
	};
});

test('seven pages, and the one with something to give says so', async () => {
	const screen = await open();
	const links = screen.getByRole('navigation', { name: 'Settings sections' }).getByRole('link');
	expect(links.elements().map((link) => link.getAttribute('href')?.split('/').pop())).toEqual([
		'project',
		'study-area',
		'data-sources',
		'pipeline',
		'indicators',
		'report',
		'reset'
	]);
	await expect.element(screen.getByRole('link', { name: 'Study area, Required' })).toBeVisible();
	await expect.element(screen.getByRole('link', { name: 'Project', exact: true })).toBeVisible();
});

test('the bottom line leads to what is needed, then says how the results stand', async () => {
	const act = vi.fn();
	currentRun.current = {
		status: {
			headline: 'Results need an update',
			ask: { kind: 'update', label: 'Update results' }
		},
		act
	} as never;
	const screen = await open();
	await expect
		.element(screen.getByRole('link', { name: 'Boundary is needed' }))
		.toHaveAttribute('href', '/projects/p1/settings/study-area#boundary');
	expect(screen.getByRole('button', { name: 'Update results' }).query()).toBeNull();

	projectStore.config.region = REGION;
	await expect.element(screen.getByText('Results need an update')).toBeVisible();
	await screen.getByRole('button', { name: 'Update results' }).click();
	expect(act).toHaveBeenCalledWith('update');
});

test('a value that was not saved comes first, and is asked about before it is lost', async () => {
	problems.set('sample-spacing', 'Enter a number above 0.');
	const screen = await open();
	await expect
		.element(screen.getByRole('link', { name: 'Sample point spacing is not saved' }))
		.toHaveAttribute('href', '/projects/p1/settings/pipeline#sample-spacing');

	const cancel = vi.fn();
	const to = new URL('http://localhost/projects/p1/analysis');
	const leave = () => guard.ask!({ from: { url: address.url }, to: { url: to }, cancel });
	leave();
	expect(cancel).toHaveBeenCalledOnce();
	const dialog = screen.getByRole('alertdialog');
	await dialog.getByRole('button', { name: 'Cancel' }).click();
	expect(problems.size).toBe(1);
	expect(goto).not.toHaveBeenCalled();

	leave();
	await dialog.getByRole('button', { name: 'Leave' }).click();
	expect(goto).toHaveBeenCalledWith(to);
	expect(problems.size).toBe(0);
	// Nothing left to lose: the next one goes through.
	cancel.mockClear();
	leave();
	expect(cancel).not.toHaveBeenCalled();
});
