import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const LIVE = {
	id: 'i-1',
	email: 'ada@example.org',
	role: 'member',
	purpose: 'invite',
	created_at: '2026-08-01T09:00:00Z',
	expires_at: '2126-09-01T09:00:00Z',
	accepted_at: null as string | null,
	revoked_at: null as string | null,
	delivery_state: 'manual',
	delivery_last_attempt_at: null as string | null,
	delivery_error: null as string | null
};

// `get` is a `vi.fn()` and every call returns the CURRENT `mocks.items`: the
// panel reloads after every mutation, and a hardcoded resolver would keep
// serving the pre-mutation list — so a test asserting on what a resend did
// would be reading the row it acted on, not the row that came back. It also
// returns `response`, without which every 429 assertion sees `undefined`.
const mocks = vi.hoisted(() => ({
	items: [] as Record<string, unknown>[],
	get: vi.fn(),
	post: vi.fn(),
	del: vi.fn()
}));

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: mocks.get,
		POST: mocks.post,
		DELETE: mocks.del
	}
}));

import { issuedInvites } from '#lib/admin/issuedInvites.svelte.js';
import InvitationsPanel from './InvitationsPanel.svelte';

function ok(body: Record<string, unknown>) {
	return {
		data: body,
		error: undefined,
		response: new Response(null, { status: 200 })
	};
}

beforeEach(() => {
	// The issued-link panel is MODULE state shared by both admin screens, so it
	// outlives a render. Without this, one test's links are in the next test's
	// DOM and the assertions start passing for the wrong reason.
	issuedInvites.clear();
	mocks.items = [{ ...LIVE }];
	mocks.get
		.mockReset()
		.mockImplementation(() => Promise.resolve(ok({ items: mocks.items, next_page_token: null })));
	mocks.post.mockReset().mockResolvedValue(
		ok({
			id: 'i-1',
			invite_url: 'https://x/invite#token=t',
			delivery: 'manual',
			expires_at: '2126-09-01T09:00:00Z'
		})
	);
	mocks.del.mockReset().mockResolvedValue(ok({}));
});

test('issuing a new link rotates the invitation instead of revoking and recreating it', async () => {
	// The old client-side reissue minted a NEW row, quietly rewrote `purpose`,
	// and on half-failure left the address with nothing. One server call now
	// rotates the token on the row that is already there.
	const screen = await render(InvitationsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Issue new link' }).click();

	expect(mocks.del).not.toHaveBeenCalled();
	expect(mocks.post).toHaveBeenCalledTimes(1);
	expect(mocks.post.mock.calls[0][0]).toBe('/api/v1/admin/invites/{invite_id}/resend');
	expect(mocks.post.mock.calls[0][1].params.path).toEqual({ invite_id: 'i-1' });
});

test('a failed relay still yields the link, because the old one is already dead', async () => {
	// `delivery: relay_failed` is a 200: rotation happened, only the mail did not.
	// Withholding the URL here would leave the address with no way in at all.
	mocks.post.mockResolvedValue(
		ok({
			id: 'i-1',
			invite_url: 'https://x/invite#token=fresh',
			delivery: 'relay_failed',
			expires_at: '2126-09-01T09:00:00Z'
		})
	);
	const screen = await render(InvitationsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Issue new link' }).click();

	// Masked by default — the token is a credential and this panel gets
	// screenshotted — so the link is reachable by Copy, not by reading it off.
	await expect.element(screen.getByText(/invite#token=fres/)).toBeInTheDocument();
	await expect.element(screen.getByText(/use the prepared email/)).toBeInTheDocument();
	await expect
		.element(screen.getByRole('button', { name: 'Copy invitation link' }))
		.toBeInTheDocument();
});

test('a revoked row offers Invite again, carrying its own role and purpose', async () => {
	// The reissue this replaces posted `purpose: 'invite'` unconditionally, so
	// re-sending a password recovery silently turned it into an onboarding
	// invitation for an account that already existed.
	mocks.items = [
		{
			...LIVE,
			purpose: 'account_recovery',
			role: 'admin',
			revoked_at: '2026-08-02T09:00:00Z'
		}
	];
	const screen = await render(InvitationsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Invite again' }).click();

	expect(mocks.post.mock.calls[0][0]).toBe('/api/v1/admin/invites');
	expect(mocks.post.mock.calls[0][1].body).toMatchObject({
		email: 'ada@example.org',
		role: 'admin',
		purpose: 'account_recovery'
	});
});

test('a row past the lifetime cap swaps Issue new link for Invite again', async () => {
	// Otherwise the row dead-ends: `isLive` is true for an expired-unrevoked
	// invitation, so it keeps offering a rotation that 409s forever. The state
	// comes from `context`, not the sentence — the client cannot derive it,
	// because no endpoint exposes the lifetime settings.
	mocks.post.mockResolvedValue({
		data: undefined,
		error: {
			code: 'invite_not_live',
			detail: 'too old',
			context: { state: 'expired_beyond_extension' }
		},
		response: new Response(null, { status: 409 })
	});
	const screen = await render(InvitationsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Issue new link' }).click();

	await expect.element(screen.getByText('too old')).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: 'Invite again' })).toBeInTheDocument();
});

test('each refusal reads differently, so the closed state set is worth having', async () => {
	// A static problem detail would collapse four states into one sentence.
	for (const [state, detail] of [
		['accepted', 'That invitation has already been accepted.'],
		['revoked', 'That invitation was revoked. Invite the address again.'],
		['superseded', 'Someone else resent that invitation a moment ago.']
	] as const) {
		mocks.post.mockResolvedValue({
			data: undefined,
			error: { code: 'invite_not_live', detail, context: { state } },
			response: new Response(null, { status: 409 })
		});
		const screen = await render(InvitationsPanel);
		await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();
		await screen.getByRole('button', { name: 'Issue new link' }).click();
		await expect.element(screen.getByText(detail)).toBeInTheDocument();
		screen.unmount();
	}
});

test('a 429 says it is time rather than permission, and roughly how much', async () => {
	// The only other 429 handler in the app is the public access-request form,
	// and nothing anywhere reads `Retry-After` — without this the refusal falls
	// through `withRecentMfa` as a generic error with no way forward.
	mocks.post.mockResolvedValue({
		data: undefined,
		error: { code: 'rate_limited', title: 'Too many requests' },
		response: new Response(null, { status: 429, headers: { 'Retry-After': '300' } })
	});
	const screen = await render(InvitationsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Issue new link' }).click();

	await expect.element(screen.getByText(/Try again in 5 minutes/)).toBeInTheDocument();
});

test('delivery reads differently per state, and never overclaims', async () => {
	mocks.items = [
		{ ...LIVE, id: 'a', email: 'a@x.it', delivery_state: 'relay_sent' },
		{
			...LIVE,
			id: 'b',
			email: 'b@x.it',
			delivery_state: 'relay_failed',
			delivery_error: 'recipient_refused'
		},
		{
			...LIVE,
			id: 'c',
			email: 'c@x.it',
			delivery_state: 'relay_failed',
			delivery_error: 'timeout'
		},
		{ ...LIVE, id: 'd', email: 'd@x.it', delivery_state: 'unknown' },
		{
			...LIVE,
			id: 'e',
			email: 'e@x.it',
			delivery_state: 'unknown',
			delivery_last_attempt_at: '2026-08-02T09:00:00Z'
		}
	];
	const screen = await render(InvitationsPanel);

	await expect.element(screen.getByText('SMTP relay accepted')).toBeInTheDocument();
	// A hard rejection at RCPT TO is the ONLY bounce signal a deployment with no
	// bounce processing ever gets; folding it into a generic failure throws it
	// away.
	await expect.element(screen.getByText('Address rejected')).toBeInTheDocument();
	await expect.element(screen.getByText('SMTP delivery failed')).toBeInTheDocument();
	// `unknown` is two situations, and `delivery_last_attempt_at` is what tells
	// them apart — which is why that field is on the wire.
	await expect.element(screen.getByText('Not attempted')).toBeInTheDocument();
	await expect.element(screen.getByText('Outcome unknown')).toBeInTheDocument();
});

test('a deleted account leaves a sentinel row with no actions', async () => {
	// Account deletion rewrites `email_normalized` on the invitations addressed
	// to it. "Invite again" would post `deleted:{uuid}` to an `EmailStr` field
	// and come back as a message about email format — technically correct, and
	// no retype can fix it.
	mocks.items = [{ ...LIVE, email: 'deleted:3f2a-1111', accepted_at: '2026-08-02T09:00:00Z' }];
	const screen = await render(InvitationsPanel);

	await expect.element(screen.getByText('(deleted account)')).toBeInTheDocument();
	await expect.element(screen.getByText('No actions')).toBeInTheDocument();
	expect(screen.container.querySelectorAll('tbody button[disabled]')).toHaveLength(1);
});

test('an empty list says what to do rather than showing an empty table', async () => {
	mocks.items = [];
	const screen = await render(InvitationsPanel);

	await expect.element(screen.getByText(/No invitations yet/)).toBeInTheDocument();
	expect(screen.container.querySelector('table')).toBeNull();
});

test('one row per address, with the superseded ones behind a toggle', async () => {
	// An address still accumulates rows — a revoked invitation plus the one that
	// replaced it — and a list where the same person appears four times hides
	// the one line that says what is true NOW.
	mocks.items = [
		{ ...LIVE, id: 'i-3', created_at: '2026-08-03T09:00:00Z' },
		{ ...LIVE, id: 'i-2', created_at: '2026-08-02T09:00:00Z', revoked_at: '2026-08-03T09:00:00Z' },
		{ ...LIVE, id: 'i-1', created_at: '2026-08-01T09:00:00Z', revoked_at: '2026-08-02T09:00:00Z' }
	];
	const screen = await render(InvitationsPanel);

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
			expires_at: '2126-08-06T09:00:00Z',
			revoked_at: '2026-08-06T09:00:00Z'
		}
	];
	const screen = await render(InvitationsPanel);

	await expect.element(screen.getByText(/Show 1 superseded/)).toBeInTheDocument();
	const rows = screen.container.querySelectorAll('tbody tr');
	expect(rows).toHaveLength(1);
	// The newest attempt expires 2026-08-06; the long-lived old one, 2027.
	expect(rows[0].textContent).not.toContain('2027');
});

test('Load more asks for the next page by its page_token', async () => {
	mocks.get
		.mockReset()
		.mockResolvedValueOnce(ok({ items: [{ ...LIVE }], next_page_token: 'v1.next' }))
		.mockResolvedValueOnce(
			ok({ items: [{ ...LIVE, id: 'i-2', email: 'grace@example.org' }], next_page_token: null })
		);
	const screen = await render(InvitationsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Load more' }).click();

	await expect.element(screen.getByText('grace@example.org')).toBeInTheDocument();
	expect(mocks.get.mock.calls[1][1].params.query).toEqual({ page_token: 'v1.next' });
	await expect.element(screen.getByRole('button', { name: 'Load more' })).not.toBeInTheDocument();
});

test('the delivery icon says whether anybody has to act', async () => {
	mocks.items = [
		{ ...LIVE, id: 'sent', email: 'sent@example.org', delivery_state: 'relay_sent' },
		{ ...LIVE, id: 'failed', email: 'failed@example.org', delivery_state: 'relay_failed' }
	];
	const screen = await render(InvitationsPanel);

	const icon = (label: string) => screen.getByText(label).element().querySelector('svg');
	await expect.element(screen.getByText('SMTP relay accepted')).toBeInTheDocument();
	expect(icon('SMTP relay accepted')).toHaveClass('lucide-mail');
	expect(icon('SMTP delivery failed')).toHaveClass('lucide-mail-x');
});

test('a list on its way says so, and never that there are none', async () => {
	mocks.get.mockReset().mockReturnValue(new Promise(() => {}));
	const screen = await render(InvitationsPanel);

	await expect.element(screen.getByText('Loading invitations…')).toBeInTheDocument();
	expect(screen.getByText(/No invitations yet/).elements()).toHaveLength(0);
});

test('a failed first load offers Try again', async () => {
	mocks.get.mockRejectedValueOnce(new TypeError('Failed to fetch'));
	const screen = await render(InvitationsPanel);

	await expect.element(screen.getByText('Could not load invitations.')).toBeInTheDocument();
	expect(screen.getByText(/No invitations yet/).elements()).toHaveLength(0);
	await screen.getByRole('button', { name: 'Try again' }).click();

	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();
});

test('revoking asks first, and says what stops working', async () => {
	const screen = await render(InvitationsPanel);
	await screen.getByRole('button', { name: 'Revoke' }).click();

	const dialog = screen.getByRole('alertdialog');
	await expect
		.element(dialog.getByText('Revoke the invitation for ada@example.org?'))
		.toBeInTheDocument();
	await expect.element(dialog.getByText(/link stops working/)).toBeInTheDocument();
	expect(mocks.del).not.toHaveBeenCalled();

	await dialog.getByRole('button', { name: 'Revoke' }).click();
	await expect.poll(() => mocks.del.mock.calls.length).toBe(1);
	expect(mocks.del.mock.calls[0][1].params.path).toEqual({ invite_id: 'i-1' });
});
