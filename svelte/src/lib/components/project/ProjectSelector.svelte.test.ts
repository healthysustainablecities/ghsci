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
	})
}));

import ProjectSelector from './ProjectSelector.svelte';

beforeEach(() => {
	mocks.queryLoading = false;
	mocks.queryError = false;
	mocks.queryFetching = false;
	mocks.refetch.mockReset();
});

const EXAMPLE_ONLY = [
	{
		project_id: 'example',
		codename: 'las-palmas-example',
		name: 'Las Palmas (example)',
		created_at: '2026-06-06T00:00:00Z'
	}
];

function mount(onDeleteProject = vi.fn()) {
	const onCreateProject = vi.fn();
	const screen = render(ProjectSelector, {
		currentId: '',
		onOpenProject: vi.fn(),
		onCreateProject,
		onOpenExample: vi.fn(),
		onDeleteProject
	});
	return { screen, onDeleteProject, onCreateProject };
}

test('first run (only the example): leads with the hero and no Switch/New tabs', async () => {
	// A single built-in example needs no Switch/New segmented control — lead with the
	// example hero instead.
	mocks.projects = EXAMPLE_ONLY;
	const { screen } = mount();
	await expect.element(screen.getByRole('button', { name: 'Open example' })).toBeInTheDocument();
	await expect
		.element(screen.getByRole('radio', { name: 'Switch project' }))
		.not.toBeInTheDocument();
	await expect.element(screen.getByRole('radio', { name: 'New project' })).not.toBeInTheDocument();
});

test('first run: "Create your own project" reveals the wizard, and Back returns', async () => {
	mocks.projects = EXAMPLE_ONLY;
	const { screen } = mount();
	await screen.getByRole('button', { name: 'Create your own project' }).click();
	await expect.element(screen.getByLabelText('Project name')).toBeInTheDocument();
	await screen.getByRole('button', { name: 'Back' }).click();
	await expect.element(screen.getByRole('button', { name: 'Open example' })).toBeInTheDocument();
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
		onOpenExample: vi.fn(),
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

test('disables the example CTA while opening is in flight (one click only)', async () => {
	mocks.projects = EXAMPLE_ONLY;
	let release: () => void = () => {};
	const onOpenExample = vi.fn(
		(): Promise<void> =>
			new Promise((resolve) => {
				release = () => resolve();
			})
	);
	const screen = render(ProjectSelector, {
		currentId: '',
		onOpenProject: vi.fn(),
		onCreateProject: vi.fn(),
		onOpenExample,
		onDeleteProject: vi.fn()
	});
	await screen.getByRole('button', { name: 'Open example' }).click();
	// Pending: label flips + button disabled, so a double-click can't re-fire it.
	await expect.element(screen.getByRole('button', { name: 'Opening…' })).toBeDisabled();
	expect(onOpenExample).toHaveBeenCalledTimes(1);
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
