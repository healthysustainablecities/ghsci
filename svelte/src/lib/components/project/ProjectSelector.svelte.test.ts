import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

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
	}
}));

// Feed the selector a static project list (no tanstack/network) so we can drive
// the delete-confirm flow deterministically.
vi.mock('$lib/api/queries', () => ({
	projectsQuery: () => ({
		data: mocks.projects,
		isLoading: false,
		isError: false
	}),
	catalogEnumsQuery: () => ({
		data: mocks.enums,
		isLoading: false,
		isError: false
	})
}));

import ProjectSelector from './ProjectSelector.svelte';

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

test('shows the example shortcut on the landing', async () => {
	mocks.projects = [
		{
			project_id: 'p1',
			codename: 'turin',
			name: 'Turin',
			created_at: '2026-06-06T00:00:00Z'
		}
	];
	const { screen } = mount();
	await expect
		.element(screen.getByRole('button', { name: 'Open the Las Palmas example' }))
		.toBeInTheDocument();
});

test('hides the example shortcut once the example is already listed', async () => {
	// The seeded example is a normal Switch row, so the hero CTA would just
	// duplicate it — hide the CTA when that row exists.
	mocks.projects = [
		{
			project_id: 'example',
			codename: 'las-palmas-example',
			name: 'Las Palmas (example)',
			created_at: '2026-06-06T00:00:00Z'
		}
	];
	const { screen } = mount();
	await expect
		.element(screen.getByRole('button', { name: 'Open the Las Palmas example' }))
		.not.toBeInTheDocument();
});

test('keeps the example invite in New-project mode even when it is listed', async () => {
	// The dedup only applies to Switch (where the example row shows). New project
	// has no list, so the first-run invite must stay visible there.
	mocks.projects = [
		{
			project_id: 'example',
			codename: 'las-palmas-example',
			name: 'Las Palmas (example)',
			created_at: '2026-06-06T00:00:00Z'
		}
	];
	const { screen } = mount();
	await screen.getByRole('radio', { name: 'New project' }).click();
	await expect
		.element(screen.getByRole('button', { name: 'Open the Las Palmas example' }))
		.toBeInTheDocument();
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

test('uses separate switch and create modes', async () => {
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
	await expect.element(screen.getByText(/codename/i)).not.toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: 'Review' })).not.toBeInTheDocument();
});

test('disables the example CTA while opening is in flight (one click only)', async () => {
	mocks.projects = [
		{
			project_id: 'p1',
			codename: 'turin',
			name: 'Turin',
			created_at: '2026-06-06T00:00:00Z'
		}
	];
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
	await screen.getByRole('button', { name: 'Open the Las Palmas example' }).click();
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
