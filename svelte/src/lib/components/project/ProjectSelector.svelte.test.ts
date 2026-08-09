import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
	projects: [
		{
			project_id: 'p1',
			codename: 'las-palmas',
			name: 'Las Palmas',
			created_at: '2026-06-06T00:00:00Z'
		}
	],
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
	}),
	templateDetailQuery: () => ({
		data: { settings: { country: 'Spain', year: '2023' } },
		isLoading: false,
		isError: false
	})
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
	const screen = render(ProjectSelector, {
		currentId: '',
		onOpenProject: vi.fn(),
		onCreateProject,
		onInstantiateTemplate,
		onDeleteProject
	});
	return { screen, onDeleteProject, onCreateProject, onInstantiateTemplate };
}

test('first run: leads with the template catalog and no Switch/New tabs', async () => {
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

test('first run: "Create your own project" reveals the wizard, and Back returns', async () => {
	mocks.projects = NO_PROJECTS;
	const { screen } = mount();
	await screen.getByRole('button', { name: 'Create your own project' }).click();
	await expect.element(screen.getByLabelText('Project name')).toBeInTheDocument();
	await screen.getByRole('button', { name: 'Back' }).click();
	await expect
		.element(screen.getByRole('button', { name: /Las Palmas de Gran Canaria/ }))
		.toBeInTheDocument();
});

test('selecting a template shows its settings and creates NOTHING until confirmed', async () => {
	// Clone-on-open was rejected: deletion is durable and uncancellable, so a
	// stray click must not leave a project behind.
	mocks.projects = NO_PROJECTS;
	const { screen, onInstantiateTemplate } = mount();
	await screen.getByRole('button', { name: /Las Palmas de Gran Canaria/ }).click();
	await expect.element(screen.getByLabelText('Name your project')).toBeInTheDocument();
	expect(onInstantiateTemplate).not.toHaveBeenCalled();

	await screen.getByRole('button', { name: 'Create my copy' }).click();
	expect(onInstantiateTemplate).toHaveBeenCalledTimes(1);
	expect(onInstantiateTemplate.mock.calls[0][0]).toMatchObject({
		templateId: 'las-palmas',
		templateVersion: '1',
		templateHash: 'abc123',
		projectName: 'Las Palmas de Gran Canaria'
	});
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
	await screen.getByRole('button', { name: 'Create your own project' }).click();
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

test('returning (a user project): separate switch and create modes via the tabs', async () => {
	mocks.projects = [
		{
			project_id: 'p1',
			codename: 'turin',
			name: 'Turin',
			created_at: '2026-06-06T00:00:00Z'
		}
	];
	const { screen } = mount();
	await expect.element(screen.getByRole('radio', { name: 'Switch project' })).toBeInTheDocument();
	await expect.element(screen.getByRole('radio', { name: 'New project' })).toBeInTheDocument();
	await expect.element(screen.getByText('Turin')).toBeInTheDocument();

	await screen.getByRole('radio', { name: 'New project' }).click();
	await expect.element(screen.getByLabelText('Project name')).toBeInTheDocument();
	await expect.element(screen.getByText('Turin')).not.toBeInTheDocument();
});

test('does not expose internal codenames in the creation flow', async () => {
	mocks.projects = [];
	const { screen } = mount();
	await screen.getByRole('button', { name: 'Create your own project' }).click();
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
	await screen.getByRole('button', { name: 'Create my copy' }).click();
	await expect.element(screen.getByRole('button', { name: 'Creating…' })).toBeDisabled();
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
