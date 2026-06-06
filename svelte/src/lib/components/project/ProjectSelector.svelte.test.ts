import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

// Feed the selector a static project list (no tanstack/network) so we can drive
// the delete-confirm flow deterministically.
vi.mock('$lib/api/queries', () => ({
	projectsQuery: () => ({
		data: [
			{
				project_id: 'p1',
				codename: 'las-palmas',
				name: 'Las Palmas',
				created_at: '2026-06-06T00:00:00Z'
			}
		],
		isLoading: false,
		isError: false
	})
}));

import ProjectSelector from './ProjectSelector.svelte';

function mount(ondelete = vi.fn()) {
	const screen = render(ProjectSelector, {
		currentId: '',
		onopen: vi.fn(),
		oncreate: vi.fn(),
		onexample: vi.fn(),
		ondelete
	});
	return { screen, ondelete };
}

test('trash → confirm fires ondelete with the project id + name', async () => {
	const { screen, ondelete } = mount();
	await screen.getByLabelText('Delete Las Palmas').click();
	// The confirm dialog's destructive action (exact, to not match the trash's
	// "Delete Las Palmas" aria-label).
	await screen.getByRole('button', { name: 'Delete', exact: true }).click();
	expect(ondelete).toHaveBeenCalledWith('p1', 'Las Palmas');
});

test('trash → cancel does NOT fire ondelete', async () => {
	const { screen, ondelete } = mount();
	await screen.getByLabelText('Delete Las Palmas').click();
	await screen.getByRole('button', { name: 'Cancel' }).click();
	expect(ondelete).not.toHaveBeenCalled();
});
