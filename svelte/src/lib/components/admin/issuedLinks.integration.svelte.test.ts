import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

// The two admin screens SHARING one store, which is the whole point of the
// change and the one thing neither panel's own suite can show: each mounts
// `IssuedInviteLinks` separately, and the claim is that a link minted on one
// screen is there on the other. Before this, the panels disagreed — one kept a
// one-shot box, the other wrote to the clipboard and forgot.
//
// Mounting both in one document is not how the app renders them (the admin
// layout shows one route at a time), and that is exactly what makes it a fair
// test of the STORE: if the panel were component-local state, the second mount
// would start empty.

const PENDING = {
	id: 'r-1',
	email: 'queue@example.org',
	note: null as string | null,
	status: 'pending',
	created_at: '2026-08-01T09:00:00Z',
	handled_at: null as string | null
};

const mocks = vi.hoisted(() => ({
	invites: [] as Record<string, unknown>[],
	requests: [] as Record<string, unknown>[],
	get: vi.fn(),
	post: vi.fn(),
	patch: vi.fn(),
	del: vi.fn()
}));

vi.mock('#lib/api/client.js', () => ({
	api: { GET: mocks.get, POST: mocks.post, PATCH: mocks.patch, DELETE: mocks.del }
}));

import { issuedInvites } from '#lib/admin/issuedInvites.svelte.js';
import AccessRequestsPanel from './AccessRequestsPanel.svelte';
import InvitationsPanel from './InvitationsPanel.svelte';

function ok(body: Record<string, unknown>) {
	return { data: body, error: undefined, response: new Response(null, { status: 200 }) };
}

beforeEach(() => {
	issuedInvites.clear();
	mocks.invites = [];
	mocks.requests = [{ ...PENDING }];
	mocks.get.mockReset().mockImplementation((path: string) =>
		Promise.resolve(
			ok({
				items: path.includes('access-requests') ? mocks.requests : mocks.invites,
				next_page_token: null
			})
		)
	);
	mocks.post.mockReset().mockResolvedValue(
		ok({
			request_id: 'r-1',
			invite_id: 'i-9',
			id: 'i-9',
			invite_url: 'https://x/invite#token=shared',
			delivery: 'manual',
			expires_at: '2126-09-01T09:00:00Z'
		})
	);
	mocks.patch.mockReset().mockResolvedValue(ok({}));
	mocks.del.mockReset().mockResolvedValue(ok({}));
});

test('a link minted in the queue is on the invitations screen too', async () => {
	// Screen one: work the access-request queue.
	const queue = await render(AccessRequestsPanel);
	await expect.element(queue.getByText('queue@example.org')).toBeInTheDocument();
	await queue.getByRole('button', { name: 'Invite', exact: true }).click();
	await expect
		.element(queue.getByRole('button', { name: 'Copy invitation link' }))
		.toBeInTheDocument();
	queue.unmount();

	// Screen two: the administrator switches tabs. The link is still there, still
	// addressed to the person who asked for it, still masked.
	const invitations = await render(InvitationsPanel);
	await expect.element(invitations.getByText('queue@example.org')).toBeInTheDocument();
	await expect
		.element(invitations.getByRole('button', { name: 'Copy invitation link' }))
		.toBeInTheDocument();
	expect(invitations.container.textContent).not.toContain('token=shared');
});

test('the invitations list prunes a link the queue minted, once the row is dead', async () => {
	// Cross-screen in the other direction: only the invitations list knows an
	// invitation has been accepted, and it must drop a link minted elsewhere.
	const queue = await render(AccessRequestsPanel);
	await expect.element(queue.getByText('queue@example.org')).toBeInTheDocument();
	await queue.getByRole('button', { name: 'Invite', exact: true }).click();
	expect(issuedInvites.list).toHaveLength(1);
	queue.unmount();

	mocks.invites = [
		{
			id: 'i-9',
			email: 'queue@example.org',
			role: 'member',
			purpose: 'invite',
			created_at: '2026-08-01T09:00:00Z',
			expires_at: '2126-09-01T09:00:00Z',
			accepted_at: '2026-08-02T09:00:00Z',
			revoked_at: null,
			delivery_state: 'manual',
			delivery_last_attempt_at: null,
			delivery_error: null
		}
	];

	const invitations = await render(InvitationsPanel);
	// Wait for the row to arrive, which is what proves `load()` — and so the
	// prune inside it — has actually run.
	await expect.element(invitations.getByText('Accepted')).toBeInTheDocument();

	expect(issuedInvites.list).toEqual([]);
	await expect
		.element(invitations.getByRole('button', { name: 'Copy invitation link' }))
		.not.toBeInTheDocument();
});
