import { describe, expect, test } from 'vitest';
import {
	DELIVERY_VARIANTS,
	OUTCOME_HINT,
	OUTCOME_LABEL,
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
		expect(deliveryLabel(invite({ delivery_state: 'unknown' }))).toBe('Not attempted');
		expect(
			deliveryLabel(
				invite({ delivery_state: 'unknown', delivery_last_attempt_at: '2026-08-02T09:00:00Z' })
			)
		).toBe('Outcome unknown');
	});

	test('a refused recipient keeps its own label', () => {
		// The only bounce signal a deployment without bounce processing can get.
		expect(
			deliveryLabel(invite({ delivery_state: 'relay_failed', delivery_error: 'recipient_refused' }))
		).toBe('Address rejected');
		expect(
			deliveryLabel(invite({ delivery_state: 'relay_failed', delivery_error: 'timeout' }))
		).toBe('SMTP delivery failed');
	});

	test('relay_sent does not promise the message arrived', () => {
		const hint = deliveryHint(invite({ delivery_state: 'relay_sent' }));
		expect(hint).toContain('accepted');
		expect(hint).toMatch(/no delivery confirmation/i);
	});

	test('nothing claims delivery, and manual never claims an email was sent', () => {
		// The two overstatements this vocabulary exists to remove. `manual` sends
		// nothing at all, and no state anywhere may say "delivered".
		const states: Invite['delivery_state'][] = ['unknown', 'manual', 'relay_sent', 'relay_failed'];
		for (const state of states) {
			const row = invite({ delivery_state: state });
			for (const text of [deliveryLabel(row), deliveryHint(row)]) {
				expect(text).not.toMatch(/delivered/i);
			}
		}
		expect(deliveryLabel(invite({ delivery_state: 'manual' }))).not.toMatch(/email(ed)?\b/i);
	});

	test('every label has a badge variant, so none falls through to outline', () => {
		// A rename that misses `DELIVERY_VARIANTS` is silent: the badge just goes
		// grey, and the destructive states stop looking destructive.
		const rows = [
			invite({ delivery_state: 'unknown' }),
			invite({ delivery_state: 'unknown', delivery_last_attempt_at: '2026-08-02T09:00:00Z' }),
			invite({ delivery_state: 'manual' }),
			invite({ delivery_state: 'relay_sent' }),
			invite({ delivery_state: 'relay_failed' }),
			invite({ delivery_state: 'relay_failed', delivery_error: 'recipient_refused' })
		];
		for (const row of rows) {
			expect(DELIVERY_VARIANTS[deliveryLabel(row)]).toBeDefined();
		}
	});

	test('the panel copy IS the row copy, so the two cannot drift', () => {
		// The same six sentences are written out twice — once in the functions a
		// table row uses, once in the records the issued-link panel uses, which
		// holds a `DeliveryOutcome` rather than a row. Unifying them costs a
		// synthetic row and two casts to save nothing, so they stay separate and
		// this pins them together instead.
		for (const outcome of ['manual', 'relay_sent', 'relay_failed'] as const) {
			const row = invite({ delivery_state: outcome });
			expect(OUTCOME_LABEL[outcome]).toBe(deliveryLabel(row));
			expect(OUTCOME_HINT[outcome]).toBe(deliveryHint(row));
		}
	});

	test('the panel sentence says what the mode actually did', () => {
		// The only positive assertions on these two sentences: the `relay_sent` one
		// is covered above, and the rest of this block only asserts negatives.
		expect(OUTCOME_HINT.manual).toMatch(/prepared in your mail application/i);
		expect(OUTCOME_HINT.relay_failed).toMatch(/still works/i);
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
