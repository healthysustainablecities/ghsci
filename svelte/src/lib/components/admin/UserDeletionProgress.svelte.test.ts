import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
	deletion: {
		operation_id: 'op-1',
		status: 'frozen',
		error_category: null as string | null,
		detail: null as string | null,
		projects_total: 3,
		projects_deleted: 1,
		cancellable: false
	},
	post: vi.fn(),
	gets: [] as unknown[][]
}));

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: (...args: unknown[]) => {
			mocks.gets.push(args);
			return Promise.resolve({ data: mocks.deletion, error: undefined });
		},
		POST: mocks.post
	}
}));

import UserDeletionProgress from './UserDeletionProgress.svelte';

beforeEach(() => {
	mocks.gets = [];
	mocks.post.mockReset().mockResolvedValue({ data: {}, error: undefined });
	mocks.deletion = {
		operation_id: 'op-1',
		status: 'frozen',
		error_category: null,
		detail: null,
		projects_total: 3,
		projects_deleted: 1,
		cancellable: false
	};
});

test('shows progress and says plainly that it cannot be cancelled', async () => {
	// A half-deleted account cannot be un-deleted, so the UI must not imply
	// otherwise — and must not offer a control that would be a lie.
	const screen = await render(UserDeletionProgress, { operationId: 'op-1' });

	await expect.element(screen.getByText('Deleting projects')).toBeInTheDocument();
	await expect.element(screen.getByText('1 of 3 projects')).toBeInTheDocument();
	await expect.element(screen.getByText(/cannot be cancelled/)).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: /cancel/i })).not.toBeInTheDocument();
});

test('a blocked operation reads as WAITING, not as a failure', async () => {
	// It is parked on a running workflow and resumes on its own. Showing it as
	// an error would send an administrator hunting for a problem there isn't.
	mocks.deletion = {
		...mocks.deletion,
		error_category: 'blocked',
		detail: 'ProjectInUseError: held by PID 4711'
	};

	const screen = await render(UserDeletionProgress, { operationId: 'op-1' });

	await expect.element(screen.getByText(/Waiting for a workflow/)).toBeInTheDocument();
	await expect.element(screen.getByText(/nothing is stuck/)).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
});

test('only a terminal failure offers Retry, and it calls resume', async () => {
	mocks.deletion = {
		...mocks.deletion,
		status: 'failed',
		error_category: 'terminal',
		detail: 'PermissionError: Permission denied'
	};

	const screen = await render(UserDeletionProgress, { operationId: 'op-1' });

	await expect.element(screen.getByText(/Permission denied/)).toBeInTheDocument();
	await screen.getByRole('button', { name: 'Retry' }).click();

	expect(mocks.post).toHaveBeenCalledWith('/api/v1/admin/user-deletions/{operation_id}/resume', {
		params: { path: { operation_id: 'op-1' } }
	});
});

test('a completed deletion still renders — the record outlives the account', async () => {
	mocks.deletion = { ...mocks.deletion, status: 'done', projects_deleted: 3 };

	const screen = await render(UserDeletionProgress, { operationId: 'op-1' });

	await expect.element(screen.getByText('Deleted')).toBeInTheDocument();
	await expect.element(screen.getByText('3 of 3 projects')).toBeInTheDocument();
});

test('an account that closed itself sees where it stood, without polling', async () => {
	// Its sessions were revoked by the request that started the deletion, so
	// the admin endpoint is no use to it: it shows the 202 it was given.
	const screen = await render(UserDeletionProgress, {
		operationId: 'op-1',
		initial: { ...mocks.deletion, projects_deleted: 0 },
		follow: false
	});

	await expect.element(screen.getByText('Deleting projects')).toBeInTheDocument();
	await expect.element(screen.getByText('0 of 3 projects')).toBeInTheDocument();
	await expect.element(screen.getByText(/cannot be cancelled/)).toBeInTheDocument();
	expect(mocks.gets).toEqual([]);
});
