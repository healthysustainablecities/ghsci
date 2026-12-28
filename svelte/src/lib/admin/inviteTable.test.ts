import { describe, expect, test } from 'vitest';
import {
	DELIVERY,
	deliveryState,
	emailLabel,
	inviteState,
	isDeletedAccount,
	isLive,
	mailtoInvite,
	rateLimitMessage,
	type Invite
} from './inviteTable';

function invite(overrides: Partial<Invite> = {}): Invite {
	return {
		id: 'i-1',
		email: 'ada@example.org',
		role: 'member',
		purpose: 'invite',
		created_at: '2026-08-01T09:00:00Z',
		expires_at: '2099-01-01T09:00:00Z',
		accepted_at: null,
		revoked_at: null,
		delivery_state: 'manual',
		delivery_last_attempt_at: null,
		delivery_error: null,
		...overrides
	} as Invite;
}

describe('state', () => {
	test('accepted and revoked win over the clock', () => {
		expect(inviteState(invite({ accepted_at: '2026-08-02T09:00:00Z' }))).toBe('accepted');
		expect(inviteState(invite({ revoked_at: '2026-08-02T09:00:00Z' }))).toBe('revoked');
		expect(inviteState(invite({ expires_at: '2000-01-01T00:00:00Z' }))).toBe('expired');
		expect(inviteState(invite())).toBe('pending');
	});

	test('an expired invitation is still LIVE, which is why the cap matters', () => {
		// `isLive` is about the row, not the clock — the server will happily
		// resend an expired invitation, up to the lifetime cap. Conflating the
		// two here is what would hide the dead-end the cap creates.
		expect(isLive(invite({ expires_at: '2000-01-01T00:00:00Z' }))).toBe(true);
		expect(isLive(invite({ revoked_at: '2026-08-02T09:00:00Z' }))).toBe(false);
	});
});

describe('delivery', () => {
	test('unknown splits on the last attempt, not on a counter', () => {
		// Rotation zeroes any per-token counter too, so a count could never tell
		// "nothing tried for this token" from "tried, outcome unrecorded".
		expect(deliveryState(invite({ delivery_state: 'unknown' }))).toBe('not_attempted');
		expect(
			deliveryState(
				invite({ delivery_state: 'unknown', delivery_last_attempt_at: '2026-08-02T09:00:00Z' })
			)
		).toBe('outcome_unknown');
	});

	test('a refused recipient keeps its own state', () => {
		// The only bounce signal a deployment without bounce processing can get.
		expect(
			deliveryState(invite({ delivery_state: 'relay_failed', delivery_error: 'recipient_refused' }))
		).toBe('address_rejected');
		expect(
			deliveryState(invite({ delivery_state: 'relay_failed', delivery_error: 'timeout' }))
		).toBe('relay_failed');
	});

	test('relay_sent does not promise the message arrived', () => {
		expect(DELIVERY.relay_sent.hint()).toContain('accepted');
		expect(DELIVERY.relay_sent.hint()).toMatch(/no delivery confirmation/i);
	});

	test('nothing claims delivery, and manual never claims an email was sent', () => {
		// The two overstatements this vocabulary exists to remove. `manual` sends
		// nothing at all, and no state anywhere may say "delivered".
		for (const { label, hint } of Object.values(DELIVERY)) {
			for (const text of [label(), hint()]) expect(text).not.toMatch(/delivered/i);
		}
		expect(DELIVERY.manual.label()).not.toMatch(/email(ed)?\b/i);
	});

	test('the panel sentence says what the mode actually did', () => {
		// The only positive assertions on these two sentences: the `relay_sent` one
		// is covered above, and the rest of this block only asserts negatives.
		expect(DELIVERY.manual.hint()).toMatch(/prepared in your mail application/i);
		expect(DELIVERY.relay_failed.hint()).toMatch(/still works/i);
	});
});

describe('rate limit', () => {
	const refused = (after?: string) =>
		rateLimitMessage(
			new Response(null, { status: 429, headers: after ? { 'Retry-After': after } : {} }),
			'Refused.'
		);

	test('says how long to wait only when the server did', () => {
		expect(refused()).toBe('Refused.');
		expect(refused('30')).toBe('Refused. Try again in a minute.');
		expect(refused('61')).toBe('Refused. Try again in 2 minutes.');
		expect(rateLimitMessage(new Response(null, { status: 409 }), 'Refused.')).toBeNull();
	});
});

describe('deleted accounts', () => {
	test('the sentinel is recognised and never shown raw', () => {
		const row = invite({ email: 'deleted:3f2a-1111' });
		expect(isDeletedAccount(row)).toBe(true);
		expect(emailLabel(row)).toBe('(deleted account)');
		expect(emailLabel(invite())).toBe('ada@example.org');
	});
});

/** What `mailtoInvite` actually needs — a row is no longer required, so the
 *  issued-link panel can address a message from its own entry. */
function recipient(email = 'ada@example.org') {
	return { email, expiresAt: '2099-01-01T09:00:00Z' };
}

describe('mailto', () => {
	test('the token fragment is encoded, or the body stops at the # ', () => {
		// The whole point: a bare `#` inside a `mailto:` ends the URL there, so
		// the body would be cut one character before the only part that matters.
		const url = 'https://ghsci.example/invite#token=SECRET';
		const link = mailtoInvite(recipient(), url);

		const body = link.slice(link.indexOf('&body=') + 6);
		expect(body).toContain('%23token%3DSECRET');
		expect(body).not.toContain('#');
	});

	test('the recipient and subject are encoded too', () => {
		const link = mailtoInvite(recipient('a+b@example.org'), 'https://x/invite#token=t');
		expect(link.startsWith('mailto:a%2Bb%40example.org?')).toBe(true);
		expect(link).toContain('subject=Your%20GHSCI%20invitation');
	});

	test('a recovery is not described as an invitation', () => {
		// The server branches on `purpose` and this did not, so a manually
		// prepared recovery told somebody they had been invited and offered to set
		// up the account they already have — under a subject calling it an
		// invitation.
		const link = mailtoInvite(
			{ ...recipient(), purpose: 'account_recovery' },
			'https://x/invite#token=t'
		);
		const decoded = decodeURIComponent(link);
		expect(decoded).toContain('Recover your GHSCI account');
		expect(decoded).toContain('set a new password');
		expect(decoded).not.toContain('You have been invited');
	});

	test('the body matches the server’s, including the closing reassurance', () => {
		// This claims to BE the server's message — it is the preview an
		// administrator reads before sending. It used to drop the last paragraph,
		// so `manual` deployments quietly sent a shorter mail than `smtp` ones.
		const decoded = decodeURIComponent(mailtoInvite(recipient(), 'https://x/invite#token=t'));
		expect(decoded).toContain('It can only be used once.');
		expect(decoded).toContain('nothing happens until the link is opened');
	});
});
