import { queryKeys } from '#lib/api/queryKeys.js';
import { expectConsoleOutput } from '#lib/test/consoleGuard.js';
import { ApiProblemError } from '#lib/api/submit.js';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get, PUT: put, POST: vi.fn() } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
// Reactive address — the layout's only input. See pageMock.svelte.ts.
vi.mock('$app/state', async () => await import('./pageMock.svelte'));

import Harness from './ProjectLayoutTestHarness.svelte';
import { setUrl } from './pageMock.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

/** A draft response whose name identifies the project it belongs to. */
const draftFor = (id: string) => ({
	data: { name: id.toUpperCase(), codename: id },
	error: undefined,
	response: { status: 200 }
});

/** The projects the layout will accept as real. It confirms an id against this
 *  list before opening, because open() falls back to an upsert — so an id that is
 *  absent here must never reach it. Tests that care about a missing project
 *  shrink this. */
let projectRows: { project_id: string; name: string; codename: string }[] = [];

const listResponse = () => ({
	data: projectRows,
	error: undefined,
	response: { status: 200 }
});

/** Route a mocked GET by URL: the project list vs a per-project draft. */
const routeGet = (
	url: string,
	opts?: { params?: { path?: { project_id?: string } } }
): Promise<unknown> =>
	url === '/api/v1/projects'
		? Promise.resolve(listResponse())
		: url.endsWith('/workflow-runs') || url.endsWith('/snapshots')
			? Promise.resolve({ data: { items: [] }, error: undefined, response: { status: 200 } })
			: Promise.resolve(draftFor(opts!.params!.path!.project_id!));

beforeEach(() => {
	get.mockReset();
	put.mockReset();
	put.mockResolvedValue({ error: undefined, response: { status: 200 } });
	projectRows = ['p1', 'p2', 'p3'].map((id) => ({
		project_id: id,
		name: id.toUpperCase(),
		codename: id
	}));
	get.mockImplementation(routeGet);
	setUrl('/projects/p1');
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'P1', codename: 'p1' };
});

test('switching back to a project already visited still opens it', async () => {
	// The in-flight flag must be CLEARED on settle. Kept as "have I ever requested
	// this id" it wedges, which is how the old bidirectional sync went deaf.
	const screen = await render(Harness, { client: new QueryClient() });
	setUrl('/projects/p2');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p2');
	expect(projectStore.id).toBe('p2');
	setUrl('/projects/p1');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p1');
	setUrl('/projects/p2');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p2');
});

test('children remount on a switch so once-seeded page state re-seeds', async () => {
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('seeded-name')).toHaveTextContent('P1');
	setUrl('/projects/p2');
	await expect.element(screen.getByTestId('seeded-name')).toHaveTextContent('P2');
});

/** Hold every draft request open, keyed by project id, so responses can be landed
 *  in any order. One id can be requested more than once. */
function deferDrafts() {
	const pending = new Map<string, ((v: unknown) => void)[]>();
	get.mockImplementation((url: string, opts: { params: { path: { project_id: string } } }) =>
		// Only DRAFTS defer. The rest has to keep answering, or the layout never gets
		// far enough to request a draft to hold open.
		!url.endsWith('/draft')
			? routeGet(url, opts)
			: new Promise((resolve) => {
					const id = opts.params.path.project_id;
					pending.set(id, [...(pending.get(id) ?? []), resolve]);
				})
	);
	return {
		waitFor: (id: string) => vi.waitFor(() => expect(pending.get(id)?.length).toBe(1)),
		land: (id: string) => pending.get(id)![0](draftFor(id))
	};
}

test('a superseded draft response does not settle the UI', async () => {
	// p2 is abandoned mid-flight for p3. Its response must not clear the spinner or
	// report a stale failure — the newer open owns the screen.
	const drafts = deferDrafts();
	const screen = await render(Harness, { client: new QueryClient() });

	setUrl('/projects/p2');
	await drafts.waitFor('p2');
	setUrl('/projects/p3');
	await drafts.waitFor('p3');

	drafts.land('p2');
	await expect.element(screen.getByText('Opening project…')).toBeInTheDocument();
	expect(screen.getByTestId('project-body').query()).toBeNull();

	drafts.land('p3');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p3');
	expect(projectStore.id).toBe('p3');
});

test('an out-of-order draft response changes nothing', async () => {
	// p2's response lands AFTER p3 has already settled: its opening was given up, so
	// the store keeps p3 and p3's page stays.
	const drafts = deferDrafts();
	const screen = await render(Harness, { client: new QueryClient() });

	setUrl('/projects/p2');
	await drafts.waitFor('p2');
	setUrl('/projects/p3');
	await drafts.waitFor('p3');

	drafts.land('p3');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p3');

	drafts.land('p2'); // the straggler
	await new Promise((resolve) => setTimeout(resolve, 50));

	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p3');
	expect(projectStore.id).toBe('p3');
});

test('closing the project does not re-open it from the address', async () => {
	// "Close project" clears the store and THEN navigates to `/`. Between those two
	// the address still names the project, so a layout that re-opens on any
	// store/address mismatch undid the close — it rewrote the resume pointer, `/`
	// resumed from it, and the first click appeared to do nothing.
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p1');

	get.mockClear();
	projectStore.close();
	await vi.waitFor(() => expect(screen.getByTestId('project-body').query()).toBeNull());

	expect(projectStore.id).toBe('');
	expect(get).not.toHaveBeenCalled();
});

test('an id that is not in the project list is refused, never recreated', async () => {
	// The regression this pins: open() falls back to PUT /draft, which is an
	// upsert. Opening an id that no longer exists therefore RESURRECTED it from
	// the blank default draft — a deleted project reappeared as "Untitled
	// project", which is what a stale resume pointer did after a database reset.
	// No PUT is the assertion that matters; the message is just what the user sees.
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p1');

	setUrl('/projects/gone');
	await expect
		.element(screen.getByText('This project no longer exists. It may have been deleted.'))
		.toBeInTheDocument();

	expect(put).not.toHaveBeenCalled();
	expect(screen.getByTestId('project-body').query()).toBeNull();
});

test('a project in the list still opens when its draft is missing', async () => {
	// The other half: absent draft + present row is a REAL project to adopt, and
	// the row's identity is what keeps it from being adopted as "Untitled project".
	// Refusing unknown ids must not start refusing this.
	get.mockImplementation((url: string, opts: { params: { path: { project_id: string } } }) => {
		if (url.endsWith('/draft') && opts.params.path.project_id === 'p2') {
			return Promise.resolve({ data: undefined, error: {}, response: { status: 404 } });
		}
		return routeGet(url, opts);
	});
	const screen = await render(Harness, { client: new QueryClient() });

	setUrl('/projects/p2');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p2');
	expect(projectStore.id).toBe('p2');
	expect(projectStore.config.name).not.toBe('Untitled project');
});

test.each([401, 403, 404])(
	'workspace %i closes the project even with cached data',
	async (status) => {
		const client = new QueryClient();
		const queryKey = queryKeys.projectWorkspace('p1');
		const credits = queryKeys.projectAttribution('p1', 'generation');
		client.setQueryData(queryKey, { project_id: 'p1' });
		client.setQueryData(credits, { credits: ['private'] });
		const screen = await render(Harness, { client });
		await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p1');
		await expect(
			client.fetchQuery({
				queryKey,
				staleTime: 0,
				retry: false,
				queryFn: async () => {
					throw new ApiProblemError(undefined, status);
				}
			})
		).rejects.toMatchObject({ status });
		await expect.poll(() => projectStore.id, { timeout: 800 }).toBe('');
		await expect.element(screen.getByTestId('project-body')).not.toBeInTheDocument();
		expect(client.getQueryData(credits)).toBeUndefined();
		expect(client.getQueryData(queryKey)).toBeUndefined();
	}
);

test('transient workspace errors and a different project’s denial leave this project open', async () => {
	const client = new QueryClient();
	const screen = await render(Harness, { client });
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p1');
	for (const [id, status] of [
		['p1', 503],
		['p2', 404]
	] as const) {
		await expect(
			client.fetchQuery({
				queryKey: queryKeys.projectWorkspace(id),
				retry: false,
				queryFn: async () => {
					throw new ApiProblemError(undefined, status);
				}
			})
		).rejects.toMatchObject({ status });
		await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p1');
	}
});

test('a project that could not be read can be tried again', async () => {
	const screen = await render(Harness, { client: new QueryClient() });
	get.mockImplementation((url: string, opts: { params: { path: { project_id: string } } }) =>
		url.endsWith('/draft')
			? Promise.resolve({ error: { detail: 'down' }, response: { status: 503 } })
			: routeGet(url, opts)
	);
	setUrl('/projects/p2');
	await expect.element(screen.getByText('down')).toBeInTheDocument();
	get.mockImplementation(routeGet);
	await screen.getByRole('button', { name: 'Try again' }).click();
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p2');
});

test('a project with settings the server refused is left only when the reader says so', async () => {
	expectConsoleOutput(/Failed to autosave draft/);
	const screen = await render(Harness, { client: new QueryClient() });
	setUrl('/projects/p2');
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p2');
	put.mockResolvedValue({ error: { detail: 'No name.' }, response: { status: 400 } });
	projectStore.config.name = '';
	await vi.waitFor(() => expect(projectStore.syncStatus).toBe('saving'));

	setUrl('/projects/p3');
	await expect.element(screen.getByText(/are not saved. No name/)).toBeInTheDocument();
	expect(projectStore.id).toBe('p2');
	await screen.getByRole('button', { name: 'Discard the changes' }).click();
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p3');
});

test('a resumed project shows no settings until the server’s are here, and says when they are not', async () => {
	projectStore.close();
	localStorage.setItem('ghsci_current_project_id', 'p1');
	localStorage.setItem('ghsci_current_project', JSON.stringify({ name: 'Old copy' }));
	let answer: (value: unknown) => void = () => {};
	get.mockImplementation((url: string, opts: { params: { path: { project_id: string } } }) =>
		url.endsWith('/draft') ? new Promise((resolve) => (answer = resolve)) : routeGet(url, opts)
	);
	projectStore.resumeIfAuthenticated();
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('Opening project…')).toBeInTheDocument();
	expect(screen.getByTestId('project-body').query()).toBeNull();

	get.mockImplementation((url: string, opts: { params: { path: { project_id: string } } }) =>
		url.endsWith('/draft')
			? Promise.resolve({ error: { detail: 'down' }, response: { status: 503 } })
			: routeGet(url, opts)
	);
	answer({ error: { detail: 'down' }, response: { status: 503 } });
	await expect.element(screen.getByText('down')).toBeInTheDocument();
	get.mockImplementation(routeGet);
	await screen.getByRole('button', { name: 'Try again' }).click();
	await expect.element(screen.getByTestId('project-body')).toHaveTextContent('p1');
	expect(put).not.toHaveBeenCalled();
});
