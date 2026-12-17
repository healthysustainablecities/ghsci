import { describe, expect, test } from 'vitest';
import { oauthFailureMessage } from './oauthErrors';

describe('oauthFailureMessage', () => {
	test('no slug is no message', () => {
		expect(oauthFailureMessage(null)).toBeNull();
		expect(oauthFailureMessage(undefined)).toBeNull();
		expect(oauthFailureMessage('')).toBeNull();
	});

	test('every slug the server can emit has a message', () => {
		// The full set from `_oauth_failure` and the §4.7 refusals. A slug with no
		// entry would render the generic fallback, which is survivable — a slug
		// with no map at all rendered NOTHING, which is what this replaces.
		const slugs = [
			'cross_site_start',
			'unknown_provider',
			'invalid_state',
			'provider_mismatch',
			'binding_mismatch',
			'exchange_failed',
			'invalid_id_token',
			'no_verified_email',
			'domain_not_allowed',
			'invite_required',
			'invite_email_mismatch',
			'not_approved',
			'account_disabled'
		];
		for (const slug of slugs) {
			const message = oauthFailureMessage(slug);
			expect(message, slug).toBeTruthy();
			expect(message, slug).not.toBe('That sign-in could not be completed. Try again.');
		}
	});

	test('an unknown slug still says something', () => {
		// The set is closed today; a new `Refuse` code tomorrow must not render a
		// blank page.
		expect(oauthFailureMessage('some_future_code')).toBe(
			'That sign-in could not be completed. Try again.'
		);
	});

	test('invite_required points at the most recent email', () => {
		// This is the slug a resend produces when it catches somebody mid-flow,
		// and it is deliberately ONE message for "never invited" and "reissued
		// while you were signing in" — `/invites/probe` gives no oracle either.
		expect(oauthFailureMessage('invite_required')).toMatch(/most recent email/);
	});

	test('invalid_state does not promise that retrying always works', () => {
		// After a round trip to a third-party consent screen, "this expired, try
		// again" is a wrong explanation when an administrator reissued the
		// invitation — retrying then fails identically, forever.
		expect(oauthFailureMessage('invalid_state')).toMatch(/reissued/);
	});

	test('not_approved names the fix, with a GitHub addendum only for GitHub', () => {
		const base =
			"The account you chose isn't approved for this portal. Sign in again and pick the " +
			'account with the email address your invitation was sent to.';
		expect(oauthFailureMessage('not_approved')).toBe(base);
		expect(oauthFailureMessage('not_approved', 'google')).toBe(base);
		expect(oauthFailureMessage('not_approved', 'github')).toBe(
			base + ' On GitHub, that address must be your primary verified email.'
		);
	});
});
