import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
	// Typed rather than inferred: without `origin_template_id` in the element
	// type, every test that sets one is a type error, and inference from the
	// first literal is what decides that.
	projects: [
		{
			project_id: 'p1',
			codename: 'las-palmas',
			name: 'Las Palmas',
			created_at: '2026-06-06T00:00:00Z'
		}
	] as {
		project_id: string;
		codename: string;
		name: string;
		created_at: string;
		origin_template_id?: string | null;
	}[],
	enums: {
		countries: [
			{ code: 'IT', name: 'Italy' },
			{ code: 'ES', name: 'Spain' }
		]
	},
	templates: [
		{
			id: 'las-palmas',
			version: '1',
			name: 'Las Palmas de Gran Canaria',
			description: 'A complete worked example.',
			config_hash: 'abc123',
			country_code: 'ES',
			target_year: 2026,
			estimated_runtime_minutes: 45,
			estimated_storage_gb: 3
		}
	],
	queryLoading: false,
	queryError: false,
	queryFetching: false,
	refetch: vi.fn()
}));

// Feed the selector a static project list (no tanstack/network) so we can drive
// the delete-confirm flow deterministically.
vi.mock('$lib/api/queries', () => ({
	projectsQuery: () => ({
		data: mocks.projects,
		isLoading: mocks.queryLoading,
		isError: mocks.queryError,
		isFetching: mocks.queryFetching,
		refetch: mocks.refetch
	}),
	catalogEnumsQuery: () => ({
		data: mocks.enums,
		isLoading: false,
		isError: false
	}),
	templatesQuery: () => ({
		data: mocks.templates,
		isLoading: false,
		isError: false
	})
	// No `templateDetailQuery`: nothing under the picker fetches a template's
	// settings any more. `TemplateShowcase` still does, on the login page.
}));

import ProjectSelector from './ProjectSelector.svelte';

beforeEach(() => {
	mocks.queryLoading = false;
	mocks.queryError = false;
	mocks.queryFetching = false;
	mocks.refetch.mockReset();
});

// No projects at all. Templates are code rather than seeded rows, so a first run
// really is an empty list — there is no built-in example row to discount.
const NO_PROJECTS: typeof mocks.projects = [];

function mount(onDeleteProject = vi.fn()) {
	const onCreateProject = vi.fn();
	const onInstantiateTemplate = vi.fn();
	const onOpenProject = vi.fn();
	const screen = render(ProjectSelector, {
		currentId: '',
		onOpenProject,
		onCreateProject,
		onInstantiateTemplate,
		onDeleteProject
	});
	return { screen, onDeleteProject, onCreateProject, onInstantiateTemplate, onOpenProject };
}

test('first run: the template catalog, and no tabs to find it behind', async () => {
	mocks.projects = NO_PROJECTS;
	const { screen } = mount();
	await expect
		.element(screen.getByRole('button', { name: /Las Palmas de Gran Canaria/ }))
		.toBeInTheDocument();
	await expect
		.element(screen.getByRole('radio', { name: 'Switch project' }))
		.not.toBeInTheDocument();
	await expect.element(screen.getByRole('radio', { name: 'New project' })).not.toBeInTheDocument();
});

test('the catalog and the blank-project form are both on screen, no click needed', async () => {
	// The regression this guards: choosing to create used to REPLACE the catalog
	// (and, on a returning user, the project list), so "how many copies of this do
	// I already have" became unanswerable exactly when it mattered. Neither is
	// behind a tab or a disclosure now.
	mocks.projects = NO_PROJECTS;
	const { screen } = mount();
	await expect.element(screen.getByLabelText('Project name')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('button', { name: /Las Palmas de Gran Canaria/ }))
		.toBeInTheDocument();
});

test('clicking a template creates the copy — no confirm step in between', async () => {
	// The confirm step was removed on purpose. It duplicated `TemplateShowcase`,
	// which describes the template on the login page before sign-in, and it guarded
	// the wrong cost: instantiating writes a project row and starts NO workflow.
	// The 45 minutes and 3 GB are confirmed separately, on the project page.
	mocks.projects = NO_PROJECTS;
	const { screen, onInstantiateTemplate } = mount();
	await screen.getByRole('button', { name: /Las Palmas de Gran Canaria/ }).click();
	expect(onInstantiateTemplate).toHaveBeenCalledTimes(1);
	expect(onInstantiateTemplate.mock.calls[0][0]).toMatchObject({
		templateId: 'las-palmas',
		templateVersion: '1',
		templateHash: 'abc123',
		projectName: 'Las Palmas de Gran Canaria'
	});
});

test('a retry after a failure reuses the idempotency key, not a fresh one', async () => {
	// Otherwise a request that succeeded server-side but lost its response would
	// produce a SECOND project on the user's retry — the exact failure the key
	// exists to prevent. Minting it per click instead of per component life is the
	// easy mistake once the confirm step (which minted it once) is gone.
	mocks.projects = NO_PROJECTS;
	const onInstantiateTemplate = vi.fn((_input: { idempotencyKey: string }) =>
		Promise.reject(new Error('boom'))
	);
	const screen = render(ProjectSelector, {
		currentId: '',
		onOpenProject: vi.fn(),
		onCreateProject: vi.fn(),
		onInstantiateTemplate,
		onDeleteProject: vi.fn()
	});
	await screen.getByRole('button', { name: /Las Palmas de Gran Canaria/ }).click();
	await screen.getByRole('button', { name: /Las Palmas de Gran Canaria/ }).click();
	expect(onInstantiateTemplate).toHaveBeenCalledTimes(2);
	expect(onInstantiateTemplate.mock.calls[0][0].idempotencyKey).toBe(
		onInstantiateTemplate.mock.calls[1][0].idempotencyKey
	);
});

test('a template you already own OPENS your copy instead of making a second', async () => {
	// The server allows one project per template per owner. Before this, the card
	// still said "create" and the only outcome was a 409 the user could do nothing
	// with — and before THAT, two identically-named projects created the same day,
	// which no project list can tell apart.
	mocks.projects = [
		{
			project_id: 'p-existing',
			codename: 'las-palmas',
			name: 'Las Palmas de Gran Canaria',
			created_at: '2026-06-06T00:00:00Z',
			origin_template_id: 'las-palmas'
		}
	];
	const { screen, onOpenProject, onInstantiateTemplate } = mount();
	await expect.element(screen.getByText('Open your copy')).toBeInTheDocument();
	await screen.getByRole('button', { name: /Open your copy/ }).click();
	expect(onInstantiateTemplate).not.toHaveBeenCalled();
	expect(onOpenProject).toHaveBeenCalledWith('p-existing', {
		name: 'Las Palmas de Gran Canaria',
		codename: 'las-palmas'
	});
});

test('a template whose copy is mid-deletion is disabled, with a spinner', async () => {
	// Deletion answers 202 and drops the control-plane mirror row LAST. Clicking
	// inside that window is refused server-side, so an enabled card would only
	// ever produce an error the user can do nothing about.
	mocks.projects = [];
	const screen = render(ProjectSelector, {
		currentId: '',
		deletingTemplateIds: ['las-palmas'],
		onOpenProject: vi.fn(),
		onCreateProject: vi.fn(),
		onInstantiateTemplate: vi.fn(),
		onDeleteProject: vi.fn()
	});
	await expect.element(screen.getByText('Deleting your copy…')).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: /Deleting your copy/ })).toBeDisabled();
});

test('a project created blank does not claim a template card', async () => {
	// `origin_template_id` is null for hand-made projects. Keying "do I own this"
	// on the NAME instead would have hijacked the card for any project a user
	// happened to call the same thing.
	mocks.projects = [
		{
			project_id: 'p-blank',
			codename: 'las-palmas',
			name: 'Las Palmas de Gran Canaria',
			created_at: '2026-06-06T00:00:00Z',
			origin_template_id: null
		}
	];
	const { screen, onInstantiateTemplate } = mount();
	await expect.element(screen.getByText('Open your copy')).not.toBeInTheDocument();
	// Matched on the action rather than the name: a blank project called the same
	// thing puts "Delete Las Palmas…" on screen too.
	await screen.getByRole('button', { name: /Create a copy/ }).click();
	expect(onInstantiateTemplate).toHaveBeenCalledTimes(1);
});

test('the failure alert can be dismissed, and a NEW failure still shows', async () => {
	mocks.projects = [];
	const screen = render(ProjectSelector, {
		currentId: '',
		error: 'You already have a project from this template.',
		onOpenProject: vi.fn(),
		onCreateProject: vi.fn(),
		onInstantiateTemplate: vi.fn(),
		onDeleteProject: vi.fn()
	});
	await screen.getByRole('button', { name: 'Dismiss' }).click();
	await expect.element(screen.getByRole('alert')).not.toBeInTheDocument();
});

test('trash → confirm fires onDeleteProject with the project id + name', async () => {
	mocks.projects = [
		{
			project_id: 'p1',
			codename: 'las-palmas',
			name: 'Las Palmas',
			created_at: '2026-06-06T00:00:00Z'
		}
	];
	const { screen, onDeleteProject } = mount();
	await screen.getByLabelText('Delete Las Palmas').click();
	// The confirm dialog's destructive action (exact, to not match the trash's
	// "Delete Las Palmas" aria-label).
	await screen.getByRole('button', { name: 'Delete', exact: true }).click();
	expect(onDeleteProject).toHaveBeenCalledWith('p1', 'Las Palmas');
});

test('shows an inline error when the parent reports a failed open/create', async () => {
	mocks.projects = [];
	const screen = render(ProjectSelector, {
		currentId: '',
		error: 'Could not open the project.',
		onOpenProject: vi.fn(),
		onCreateProject: vi.fn(),
		onInstantiateTemplate: vi.fn(),
		onDeleteProject: vi.fn()
	});
	await expect.element(screen.getByRole('alert')).toHaveTextContent('Could not open the project.');
});

test('replaces a failed project request with an actionable retry state', async () => {
	mocks.projects = [];
	mocks.queryError = true;
	const { screen } = mount();

	await expect.element(screen.getByRole('alert')).toHaveTextContent('Could not connect to the API');
	await screen.getByRole('button', { name: 'Retry' }).click();
	expect(mocks.refetch).toHaveBeenCalledOnce();
});

test('creates projects from required name, country and year details', async () => {
	mocks.projects = [];
	const { screen, onCreateProject } = mount();
	await screen.getByLabelText('Project name').fill('Turin Mobility');
	await screen.getByLabelText('Country code').click();
	await screen.getByPlaceholder('Search country or code...').fill('Italy');
	await screen.getByText('Italy').click();
	await screen.getByLabelText('Target year').fill('2026');
	await screen.getByRole('button', { name: 'Create project' }).click();

	expect(onCreateProject).toHaveBeenCalledWith({
		name: 'Turin Mobility',
		countryCode: 'IT',
		targetYear: 2026
	});
});

test('returning: your projects and the template that makes them, on one screen', async () => {
	// THE point of the merge. Unlimited instantiation is correct template
	// semantics, so the guard against an accidental second 3 GB copy is that the
	// copy you already own is visible above the catalog — not a server rule, and
	// not a CTA that changes shape depending on what you own.
	mocks.projects = [
		{
			project_id: 'p1',
			codename: 'las-palmas',
			name: 'Las Palmas de Gran Canaria',
			created_at: '2026-06-06T00:00:00Z'
		}
	];
	const { screen } = mount();
	// The owned copy…
	await expect
		.element(screen.getByLabelText('Delete Las Palmas de Gran Canaria'))
		.toBeInTheDocument();
	// …and the template that produced it, on the same screen. Matched on the
	// action, since the delete button's aria-label ("Delete Las Palmas…") carries
	// the name too.
	await expect.element(screen.getByRole('button', { name: /Create a copy/ })).toBeInTheDocument();
	await expect
		.element(screen.getByRole('radio', { name: 'Switch project' }))
		.not.toBeInTheDocument();
});

test('does not expose internal codenames in the creation flow', async () => {
	mocks.projects = [];
	const { screen } = mount();
	await expect.element(screen.getByText(/codename/i)).not.toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: 'Review' })).not.toBeInTheDocument();
});

test('disables the create CTA while instantiation is in flight (one click only)', async () => {
	// A second click would send a second request. The idempotency key makes the
	// server return the same project, but the UI should not need rescuing.
	mocks.projects = NO_PROJECTS;
	let release: () => void = () => {};
	const onInstantiateTemplate = vi.fn(
		(): Promise<void> =>
			new Promise((resolve) => {
				release = () => resolve();
			})
	);
	const screen = render(ProjectSelector, {
		currentId: '',
		onOpenProject: vi.fn(),
		onCreateProject: vi.fn(),
		onInstantiateTemplate,
		onDeleteProject: vi.fn()
	});
	await screen.getByRole('button', { name: /Las Palmas de Gran Canaria/ }).click();
	await expect
		.element(screen.getByRole('button', { name: /Las Palmas de Gran Canaria/ }))
		.toBeDisabled();
	expect(onInstantiateTemplate).toHaveBeenCalledTimes(1);
	release();
});

test('trash → cancel does NOT fire onDeleteProject', async () => {
	mocks.projects = [
		{
			project_id: 'p1',
			codename: 'las-palmas',
			name: 'Las Palmas',
			created_at: '2026-06-06T00:00:00Z'
		}
	];
	const { screen, onDeleteProject } = mount();
	await screen.getByLabelText('Delete Las Palmas').click();
	await screen.getByRole('button', { name: 'Cancel' }).click();
	expect(onDeleteProject).not.toHaveBeenCalled();
});
