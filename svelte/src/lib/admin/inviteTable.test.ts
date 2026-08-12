import { describe, expect, test } from 'vitest';
import {
	deliveryHint,
	deliveryLabel,
	emailLabel,
	inviteState,
	isDeletedAccount,
	isLive,
	mailtoInvite,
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
		expect(inviteState(invite({ accepted_at: '2026-08-02T09:00:00Z' }))).toBe('Accepted');
		expect(inviteState(invite({ revoked_at: '2026-08-02T09:00:00Z' }))).toBe('Revoked');
		expect(inviteState(invite({ expires_at: '2000-01-01T00:00:00Z' }))).toBe('Expired');
		expect(inviteState(invite())).toBe('Pending');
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
		expect(deliveryLabel(invite({ delivery_state: 'unknown' }))).toBe('Not sent yet');
		expect(
			deliveryLabel(
				invite({ delivery_state: 'unknown', delivery_last_attempt_at: '2026-08-02T09:00:00Z' })
			)
		).toBe('Outcome unknown');
	});

	test('a refused recipient keeps its own label', () => {
		// The only bounce signal a deployment without bounce processing can get.
		expect(
			deliveryLabel(invite({ delivery_state: 'failed', delivery_error: 'recipient_refused' }))
		).toBe('Address rejected');
		expect(deliveryLabel(invite({ delivery_state: 'failed', delivery_error: 'timeout' }))).toBe(
			'Not delivered'
		);
	});

	test('sent does not promise the message arrived', () => {
		const hint = deliveryHint(invite({ delivery_state: 'sent' }));
		expect(hint).toContain('accepted');
		expect(hint).toMatch(/no delivery confirmation/i);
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

describe('mailto', () => {
	test('the token fragment is encoded, or the body stops at the # ', () => {
		// The whole point: a bare `#` inside a `mailto:` ends the URL there, so
		// the body would be cut one character before the only part that matters.
		const url = 'https://ghsci.example/invite#token=SECRET';
		const link = mailtoInvite(invite(), url);

		const body = link.slice(link.indexOf('&body=') + 6);
		expect(body).toContain('%23token%3DSECRET');
		expect(body).not.toContain('#');
	});

	test('the recipient and subject are encoded too', () => {
		const link = mailtoInvite(invite({ email: 'a+b@example.org' }), 'https://x/invite#token=t');
		expect(link.startsWith('mailto:a%2Bb%40example.org?')).toBe(true);
		expect(link).toContain('subject=Your%20GHSCI%20invitation');
	});
});
