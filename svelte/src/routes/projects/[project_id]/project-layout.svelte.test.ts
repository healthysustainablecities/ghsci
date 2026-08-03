import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('$lib/api/client', () => ({ api: { GET: get, PUT: put, POST: vi.fn() } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
// Reactive address — the layout's only input. See pageMock.svelte.ts.
vi.mock('$app/state', async () => await import('./pageMock.svelte'));

import Harness from './ProjectLayoutTestHarness.svelte';
import { setPathname } from './pageMock.svelte';
import { projectStore } from '$lib/stores/project.svelte';

/** A draft response whose name identifies the project it belongs to. */
const draftFor = (id: string) => ({
	data: { name: id.toUpperCase(), codename: id },
	error: undefined,
	response: { status: 200 }
});

beforeEach(() => {
	get.mockReset();
	put.mockReset();
	put.mockResolvedValue({ error: undefined, response: { status: 200 } });
	get.mockImplementation((_url: string, opts: { params: { path: { project_id: string } } }) =>
		Promise.resolve(draftFor(opts.params.path.project_id))
	);
	setPathname('/projects/p1');
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'P1', codename: 'p1' };
});

test('a change of the route project id opens that project', async () => {
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p1');
	setPathname('/projects/p2');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p2');
	expect(projectStore.id).toBe('p2');
});

test('switching back to a project already visited still opens it', async () => {
	// The in-flight flag must be CLEARED on settle. Kept as "have I ever requested
	// this id" it wedges, which is how the old bidirectional sync went deaf.
	const screen = render(Harness, { client: new QueryClient() });
	setPathname('/projects/p2');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p2');
	setPathname('/projects/p1');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p1');
	setPathname('/projects/p2');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p2');
});

test('children remount on a switch so once-seeded page state re-seeds', async () => {
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('seeded-name')).toHaveTextContent('P1');
	setPathname('/projects/p2');
	await expect.element(screen.getByTestId('seeded-name')).toHaveTextContent('P2');
});

/** Hold every draft request open, keyed by project id, so responses can be landed
 *  in any order. One id can be requested more than once. */
function deferDrafts() {
	const pending = new Map<string, ((v: unknown) => void)[]>();
	get.mockImplementation(
		(_url: string, opts: { params: { path: { project_id: string } } }) =>
			new Promise((resolve) => {
				const id = opts.params.path.project_id;
				pending.set(id, [...(pending.get(id) ?? []), resolve]);
			})
	);
	return {
		waitFor: (id: string, nth = 1) => vi.waitFor(() => expect(pending.get(id)?.length).toBe(nth)),
		land: (id: string, nth = 1) => pending.get(id)![nth - 1](draftFor(id))
	};
}

test('a superseded draft response does not settle the UI', async () => {
	// p2 is abandoned mid-flight for p3. Its response must not clear the spinner or
	// report a stale failure — the newer open owns the screen.
	const drafts = deferDrafts();
	const screen = render(Harness, { client: new QueryClient() });

	setPathname('/projects/p2');
	await drafts.waitFor('p2');
	setPathname('/projects/p3');
	await drafts.waitFor('p3');

	drafts.land('p2');
	await expect.element(screen.getByText('Opening project…')).toBeInTheDocument();
	expect(screen.getByTestId('project-body').query()).toBeNull();

	drafts.land('p3');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p3');
	expect(projectStore.id).toBe('p3');
});

test('an out-of-order draft response is re-opened, not left stranded', async () => {
	// p2's response lands AFTER p3 has already settled, so it clobbers the store.
	// The address is the source of truth, so the layout re-opens p3 — one extra GET
	// and a flash of the spinner, but it cannot come to rest on the wrong project.
	const drafts = deferDrafts();
	const screen = render(Harness, { client: new QueryClient() });

	setPathname('/projects/p2');
	await drafts.waitFor('p2');
	setPathname('/projects/p3');
	await drafts.waitFor('p3');

	drafts.land('p3');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p3');

	drafts.land('p2'); // the straggler
	await drafts.waitFor('p3', 2); // the self-heal
	drafts.land('p3', 2);

	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p3');
	expect(projectStore.id).toBe('p3');
});
