import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock('#lib/api/client.js', () => ({ api: { POST: mocks.post } }));

import { recentMfa } from '#lib/admin/recentMfa.svelte.js';
import ApproveEmailsForm, { parseEmails } from './ApproveEmailsForm.svelte';

function ok(items: Record<string, unknown>[]) {
	return {
		data: { items },
		error: undefined,
		response: new Response(null, { status: 200 })
	};
}

const row = (email: string, outcome: string) => ({ email, outcome, expires_at: null });

beforeEach(() => {
	mocks.post.mockReset().mockResolvedValue(ok([]));
});

test('parseEmails splits on mixed separators, drops blanks, dedupes case-insensitively', () => {
	expect(parseEmails('a@x.it, b@x.it;\nA@x.it  c@x.it')).toEqual(['a@x.it', 'b@x.it', 'c@x.it']);
	expect(parseEmails(' \n ,; ')).toEqual([]);
});

test('days default to 30 with a 1..30 range', async () => {
	const screen = await render(ApproveEmailsForm);
	const days = screen.getByLabelText('Valid for (days)');
	await expect.element(days).toHaveValue(30);
	await expect.element(days).toHaveAttribute('min', '1');
	await expect.element(days).toHaveAttribute('max', '30');
});

test('submitting sends the parsed list and summarises each outcome', async () => {
	mocks.post.mockResolvedValue(
		ok([
			row('a@x.it', 'approved'),
			row('b@x.it', 'approved'),
			row('c@x.it', 'already_member'),
			row('not-an-email', 'invalid'),
			row('d@x.it', 'rate_limited')
		])
	);
	const onapproved = vi.fn();
	const screen = await render(ApproveEmailsForm, { onapproved });
	await screen.getByLabelText('Email addresses').fill('a@x.it, B@x.it\nc@x.it not-an-email d@x.it');
	await screen.getByRole('button', { name: 'Approve emails' }).click();

	expect(mocks.post).toHaveBeenCalledWith('/api/v1/admin/invites/approvals', {
		body: { emails: ['a@x.it', 'B@x.it', 'c@x.it', 'not-an-email', 'd@x.it'], expires_in_days: 30 }
	});
	await expect.element(screen.getByText(/2 approved · 1 already a member/)).toBeInTheDocument();
	await expect.element(screen.getByText('not-an-email')).toBeInTheDocument();
	await expect.element(screen.getByText('Try these again in an hour.')).toBeInTheDocument();
	expect(onapproved).toHaveBeenCalledTimes(1);
});

test('a recent-MFA refusal opens the challenge and retries once it resolves', async () => {
	mocks.post
		.mockResolvedValueOnce({
			data: undefined,
			error: { code: 'recent_mfa_required' },
			response: new Response(null, { status: 403 })
		})
		.mockResolvedValueOnce(ok([row('a@x.it', 'approved')]));
	const challenge = vi.spyOn(recentMfa, 'challenge').mockResolvedValue(true);
	const screen = await render(ApproveEmailsForm);
	await screen.getByLabelText('Email addresses').fill('a@x.it');
	await screen.getByRole('button', { name: 'Approve emails' }).click();

	await expect.element(screen.getByText(/1 approved/)).toBeInTheDocument();
	expect(challenge).toHaveBeenCalledTimes(1);
	expect(mocks.post).toHaveBeenCalledTimes(2);
	challenge.mockRestore();
});

test('the colleague message names this origin and Copy writes it to the clipboard', async () => {
	mocks.post.mockResolvedValue(ok([row('a@x.it', 'approved')]));
	const writeText = vi.fn().mockResolvedValue(undefined);
	Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
	const screen = await render(ApproveEmailsForm);
	await screen.getByLabelText('Email addresses').fill('a@x.it');
	await screen.getByRole('button', { name: 'Approve emails' }).click();

	const message = `Sign in at ${location.origin} with the email address this message was sent to — with Google, or by creating an account with that address.`;
	await expect.element(screen.getByText(message)).toBeInTheDocument();
	await screen.getByRole('button', { name: 'Copy' }).click();
	expect(writeText).toHaveBeenCalledWith(message);
});

test('the message and Copy are there before any submission', async () => {
	const screen = await render(ApproveEmailsForm);
	await expect
		.element(
			screen.getByText(
				`Sign in at ${location.origin} with the email address this message was sent to — with Google, or by creating an account with that address.`
			)
		)
		.toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: 'Copy' })).toBeInTheDocument();
});

test('more than 100 addresses disables Approve, says so, and sends nothing', async () => {
	const screen = await render(ApproveEmailsForm);
	const list = Array.from({ length: 101 }, (_, i) => `u${i}@x.it`).join(' ');
	await screen.getByLabelText('Email addresses').fill(list);
	await expect
		.element(screen.getByText(/At most 100 addresses at a time — you pasted 101/))
		.toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: 'Approve emails' })).toBeDisabled();
	expect(mocks.post).not.toHaveBeenCalled();
});
