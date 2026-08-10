import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const LIVE = {
	id: 'i-1',
	email: 'ada@example.org',
	role: 'member',
	purpose: 'invite',
	created_at: '2026-08-01T09:00:00Z',
	expires_at: '2026-09-01T09:00:00Z',
	accepted_at: null as string | null,
	revoked_at: null as string | null
};

const mocks = vi.hoisted(() => ({
	items: [] as Record<string, unknown>[],
	post: vi.fn(),
	del: vi.fn()
}));

vi.mock('$lib/api/client', () => ({
	api: {
		GET: () =>
			Promise.resolve({ data: { items: mocks.items, next_cursor: null }, error: undefined }),
		POST: mocks.post,
		DELETE: mocks.del
	}
}));

import InvitationsPanel from './InvitationsPanel.svelte';

beforeEach(() => {
	mocks.items = [{ ...LIVE }];
	mocks.post.mockReset().mockResolvedValue({
		data: { id: 'i-2', invite_url: 'https://x/invite#token=t', delivery: 'manual' },
		error: undefined
	});
	mocks.del.mockReset().mockResolvedValue({ data: undefined, error: undefined });
});

test('reissue revokes and then creates', async () => {
	const screen = render(InvitationsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Reissue' }).click();

	expect(mocks.del).toHaveBeenCalledTimes(1);
	expect(mocks.post.mock.calls[0][1].body).toMatchObject({
		email: 'ada@example.org',
		role: 'member'
	});
});

test('a failed revoke stops the reissue instead of creating anyway', async () => {
	// Carrying on was worse than useless: the create then 409s on the
	// pending-invite index, and the administrator is told the wrong thing about
	// the wrong step.
	mocks.del.mockResolvedValue({ error: { title: 'Nope' }, data: undefined });
	const screen = render(InvitationsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Reissue' }).click();

	expect(mocks.post).not.toHaveBeenCalled();
});

test('a failed create after a successful revoke says the address now has no invite', async () => {
	// The genuinely dangerous half-failure: the old link is already dead.
	mocks.post.mockResolvedValue({ error: { title: 'Domain not permitted' }, data: undefined });
	const screen = render(InvitationsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Reissue' }).click();

	expect(mocks.del).toHaveBeenCalledTimes(1);
	await expect.element(screen.getByText(/no working invitation/)).toBeInTheDocument();
});

test('one row per address, with the superseded ones behind a toggle', async () => {
	// Reissuing is revoke-and-create, so an address accumulates a row per
	// attempt — and a list where the same person appears four times hides the
	// one line that says what is true NOW.
	mocks.items = [
		{ ...LIVE, id: 'i-3', created_at: '2026-08-03T09:00:00Z' },
		{ ...LIVE, id: 'i-2', created_at: '2026-08-02T09:00:00Z', revoked_at: '2026-08-03T09:00:00Z' },
		{ ...LIVE, id: 'i-1', created_at: '2026-08-01T09:00:00Z', revoked_at: '2026-08-02T09:00:00Z' }
	];
	const screen = render(InvitationsPanel);

	await expect.element(screen.getByText(/Show 2 superseded/)).toBeInTheDocument();
	expect(screen.container.querySelectorAll('tbody tr')).toHaveLength(1);

	await screen.getByRole('checkbox').click();

	expect(screen.container.querySelectorAll('tbody tr')).toHaveLength(3);
});

test('the current row is the newest attempt when none is live', async () => {
	// Ranked by `created_at`, not `expires_at`: expiry is only a proxy for
	// recency while every invite shares a TTL.
	mocks.items = [
		{
			...LIVE,
			id: 'old-but-long-lived',
			created_at: '2026-08-01T09:00:00Z',
			expires_at: '2027-01-01T09:00:00Z',
			revoked_at: '2026-08-02T09:00:00Z'
		},
		{
			...LIVE,
			id: 'newest',
			created_at: '2026-08-05T09:00:00Z',
			expires_at: '2026-08-06T09:00:00Z',
			revoked_at: '2026-08-06T09:00:00Z'
		}
	];
	const screen = render(InvitationsPanel);

	await expect.element(screen.getByText(/Show 1 superseded/)).toBeInTheDocument();
	const rows = screen.container.querySelectorAll('tbody tr');
	expect(rows).toHaveLength(1);
	// The newest attempt expires 2026-08-06; the long-lived old one, 2027.
	expect(rows[0].textContent).not.toContain('2027');
});
