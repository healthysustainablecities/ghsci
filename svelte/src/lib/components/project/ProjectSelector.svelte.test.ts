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
	]
}));

// Feed the selector a static project list (no tanstack/network) so we can drive
// the delete-confirm flow deterministically.
vi.mock('$lib/api/queries', () => ({
	projectsQuery: () => ({
		data: mocks.projects,
		isLoading: false,
		isError: false
	})
}));

import ProjectSelector from './ProjectSelector.svelte';

function mount(onDeleteProject = vi.fn()) {
	const screen = render(ProjectSelector, {
		currentId: '',
		onOpenProject: vi.fn(),
		onCreateProject: vi.fn(),
		onOpenExample: vi.fn(),
		onDeleteProject
	});
	return { screen, onDeleteProject };
}

test('shows the example shortcut when the bundled example does not exist yet', async () => {
	mocks.projects = [];
	const { screen } = mount();
	await expect.element(screen.getByRole('button', { name: 'Open example' })).toBeInTheDocument();
});

test('hides the example shortcut once the bundled example is already listed', async () => {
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
		.element(screen.getByRole('button', { name: 'Open example' }))
		.not.toBeInTheDocument();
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

test('disables the example CTA while opening is in flight (one click only)', async () => {
	mocks.projects = [];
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
