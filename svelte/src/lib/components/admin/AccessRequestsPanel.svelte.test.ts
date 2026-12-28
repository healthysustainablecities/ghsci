import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const PENDING = {
	id: 'r-1',
	email: 'ada@example.org',
	note: null as string | null,
	status: 'pending',
	created_at: '2026-08-01T09:00:00Z',
	handled_at: null as string | null
};

const mocks = vi.hoisted(() => ({
	items: [] as Record<string, unknown>[],
	get: vi.fn(),
	post: vi.fn(),
	patch: vi.fn(),
	del: vi.fn()
}));

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: mocks.get,
		POST: mocks.post,
		PATCH: mocks.patch,
		DELETE: mocks.del
	}
}));

import { issuedInvites } from '#lib/admin/issuedInvites.svelte.js';
import AccessRequestsPanel from './AccessRequestsPanel.svelte';

function ok(body: Record<string, unknown>) {
	return { data: body, error: undefined, response: new Response(null, { status: 200 }) };
}

/** Every clipboard write the panel attempts. The old code wrote a credential
 *  here without being asked; this is how that stays gone. */
let writes: string[] = [];

beforeEach(() => {
	issuedInvites.clear();
	writes = [];
	Object.defineProperty(navigator, 'clipboard', {
		configurable: true,
		value: {
			writeText: (text: string) => {
				writes.push(text);
				return Promise.resolve();
			}
		}
	});
	mocks.items = [{ ...PENDING }];
	mocks.get
		.mockReset()
		.mockImplementation(() => Promise.resolve(ok({ items: mocks.items, next_page_token: null })));
	mocks.post.mockReset().mockResolvedValue(
		ok({
			request_id: 'r-1',
			invite_id: 'i-9',
			invite_url: 'https://x/invite#token=fromqueue',
			delivery: 'manual',
			expires_at: '2126-09-01T09:00:00Z'
		})
	);
	mocks.patch.mockReset().mockResolvedValue(ok({}));
	mocks.del.mockReset().mockResolvedValue(ok({}));
});

test('converting a request never writes to the clipboard by itself', async () => {
	// The behaviour this replaces: a silent `navigator.clipboard.writeText` and a
	// toast announcing it. Invisible, unverifiable, and gone the moment the toast
	// faded — miss the paste and the only copy of the credential was lost.
	const screen = await render(AccessRequestsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Invite', exact: true }).click();

	await expect
		.element(screen.getByRole('button', { name: 'Copy invitation link' }))
		.toBeInTheDocument();
	expect(writes).toEqual([]);
});

test('the link lands in the shared panel, addressed to the person who asked', async () => {
	// The Invitations screen reads the same store, so both screens now agree
	// about what was just issued and to whom.
	const screen = await render(AccessRequestsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Invite', exact: true }).click();
	await expect.element(screen.getByText(/Manual delivery/)).toBeInTheDocument();

	expect(issuedInvites.list).toMatchObject([
		{
			id: 'i-9',
			email: 'ada@example.org',
			role: 'member',
			url: 'https://x/invite#token=fromqueue',
			delivery: 'manual',
			purpose: 'invite'
		}
	]);

	// In its own tab: a webmail handler would otherwise navigate this one, and
	// the list is memory-only, so every issued link on screen would be lost.
	await expect
		.element(screen.getByRole('link', { name: 'Open prepared email' }))
		.toHaveAttribute('target', '_blank');
});

test('a rejected relay does not report success', async () => {
	// The old toast said "copied — send it yourself" just as cheerfully for a
	// hard SMTP rejection as for a deployment that sends no mail at all.
	mocks.post.mockResolvedValue(
		ok({
			request_id: 'r-1',
			invite_id: 'i-9',
			invite_url: 'https://x/invite#token=fromqueue',
			delivery: 'relay_failed',
			expires_at: '2126-09-01T09:00:00Z'
		})
	);
	const screen = await render(AccessRequestsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Invite', exact: true }).click();

	await expect.element(screen.getByText(/use the prepared email/)).toBeInTheDocument();
	expect(writes).toEqual([]);
});

test('the token is masked until it is revealed', async () => {
	// This panel sits open on a screen that gets shared and screenshotted, and
	// the fragment IS the credential.
	const screen = await render(AccessRequestsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Invite', exact: true }).click();
	await expect
		.element(screen.getByRole('button', { name: 'Copy invitation link' }))
		.toBeInTheDocument();

	expect(screen.container.textContent).not.toContain('token=fromqueue');

	await screen.getByRole('button', { name: 'Reveal the token' }).click();
	await expect.element(screen.getByText(/token=fromqueue/)).toBeInTheDocument();
});

test('Copy works while the token is still masked', async () => {
	// Copy reads the store, not the DOM, so seeing the credential is never a
	// precondition for passing it on.
	const screen = await render(AccessRequestsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Invite', exact: true }).click();
	await screen.getByRole('button', { name: 'Copy invitation link' }).click();

	expect(writes).toEqual(['https://x/invite#token=fromqueue']);
});

test('Dismiss and revoke kills the invitation, not just the row', async () => {
	const screen = await render(AccessRequestsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Invite', exact: true }).click();
	await screen.getByRole('button', { name: 'Dismiss and revoke' }).click();
	expect(mocks.del).not.toHaveBeenCalled();
	await screen.getByRole('alertdialog').getByRole('button', { name: 'Revoke' }).click();

	await expect.poll(() => issuedInvites.list).toEqual([]);
	expect(mocks.del.mock.calls[0][0]).toBe('/api/v1/admin/invites/{invite_id}');
	expect(mocks.del.mock.calls[0][1].params.path).toEqual({ invite_id: 'i-9' });
});

test('Load more asks for the next page by its page_token', async () => {
	mocks.get
		.mockReset()
		.mockResolvedValueOnce(ok({ items: [{ ...PENDING }], next_page_token: 'v1.next' }))
		.mockResolvedValueOnce(
			ok({ items: [{ ...PENDING, id: 'r-2', email: 'grace@example.org' }], next_page_token: null })
		);
	const screen = await render(AccessRequestsPanel);
	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();

	await screen.getByRole('button', { name: 'Load more' }).click();

	await expect.element(screen.getByText('grace@example.org')).toBeInTheDocument();
	expect(mocks.get.mock.calls[1][1].params.query).toEqual({
		status: 'pending',
		page_token: 'v1.next'
	});
	await expect.element(screen.getByRole('button', { name: 'Load more' })).not.toBeInTheDocument();
});

test('the chosen filter is exposed, not only drawn', async () => {
	const screen = await render(AccessRequestsPanel);
	const invited = screen.getByRole('radio', { name: 'Invited' });
	await expect.element(screen.getByRole('radio', { name: 'Pending' })).toBeChecked();
	await invited.click();
	await expect.element(invited).toBeChecked();
});

test('a list on its way is not called empty, whichever filter asked for it', async () => {
	mocks.items = [];
	const screen = await render(AccessRequestsPanel);
	await expect.element(screen.getByText('Nothing pending.')).toBeInTheDocument();

	mocks.get.mockReturnValue(new Promise(() => {}));
	await screen.getByRole('radio', { name: 'Invited' }).click();

	await expect.element(screen.getByText('Loading access requests…')).toBeInTheDocument();
	expect(screen.getByText(/^Nothing/).elements()).toHaveLength(0);
});

test('a failed first load offers Try again', async () => {
	mocks.get.mockRejectedValueOnce(new TypeError('Failed to fetch'));
	const screen = await render(AccessRequestsPanel);

	await expect.element(screen.getByText('Could not load access requests.')).toBeInTheDocument();
	expect(screen.getByText(/^Nothing/).elements()).toHaveLength(0);
	await screen.getByRole('button', { name: 'Try again' }).click();

	await expect.element(screen.getByText('ada@example.org')).toBeInTheDocument();
});
